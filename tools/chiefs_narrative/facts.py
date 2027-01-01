"""Deterministic ESPN fact-check for generated edition copy.

The writer is allowed to interpret the tape. It is not allowed to invent a
final score, a player stat line, a TD/FG yardage, or a team FG/TD count
that disagrees with the ESPN box / scoring plays we already handed it.
Checks are regex-vs-box so the same wrong sentence fails every time.
Every generated section is scanned — not just lastGameReview.
"""
from __future__ import annotations

import copy
import os
import re
import subprocess
from datetime import datetime, timezone

from . import (
    collect,
    config,
    diagrams,
    event_match,
    known_errors,
    phase as phase_mod,
)

# Completions and similar "X-of-Y" / "X/Y" lines must not be read as scores.
_OF_LINE = re.compile(r"\d+\s*[-–]?\s*of\s*[-–]?\s*\d+", re.IGNORECASE)
_SLASH_LINE = re.compile(r"\d+\s*/\s*\d+")

# Game-score contexts only. Bare "3-0" / "6-11" (records) stay out.
# Bare "lost 18-19" is first-down volume, not a final — require game/final/it/KC.
# "N-M game" is handled separately: official score-afters still count,
# but a 3-0 / 2-0 record is not a score-after.
_SCORE_PATTERNS = (
    re.compile(r"\bKC\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\b", re.IGNORECASE),
    re.compile(
        r"\bfinal(?:\s+score)?\s+(?:KC\s+)?"
        r"(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:won|lost)\s+it\s+(?:KC\s+)?"
        r"(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:won|lost)\s+KC\s+"
        r"(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:up|ahead|leading|lead)\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    # Bare leading "31-27, 189 on the ground…" is a box-score final.
    re.compile(
        r"(?:^|(?<=[.!?]\s))(\d{1,2})\s*[–-]\s*(\d{1,2})\s*,"
        r"(?=\s+\d{2,3}\s+on the ground|\s+\d{2,3}\s+(?:team\s+)?rush|"
        r"\s+\d{1,2}:\d{2})",
        re.IGNORECASE | re.MULTILINE,
    ),
)

# Bare "won 24-10" / "lost 18-19" — check only when the pair is a known score
# (either order). An unknown pair is first downs or other volume, not a final.
_LOOSE_WON_LOST = re.compile(
    r"\b(?:won|lost)\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
    re.IGNORECASE,
)
# "14-10 game" can be a real score-after. "3-0 game" is the slate record.
_GAME_AS_SCORE = re.compile(
    r"\b(\d{1,2})\s*[–-]\s*(\d{1,2})\s+game\b",
    re.IGNORECASE,
)

# Scoring-play yardage only when the claim is a TD/FG. An "88-yard run"
# or "11-yard catch" is not a scoring claim.
_TD_YARDS = re.compile(
    r"(?:from the (\d+)\b|"
    r"(\d+)[-\s]yard(?:s)?\s+(?:TD|touchdown)\b|"
    r"scored on a (\d+)[-\s]yard(?:s)?\s+run\b)",
    re.IGNORECASE,
)
_CLAUSE_BREAK = re.compile(
    r"[.;:!?]|—|,|\n|\b(?:then|after|before|but|and)\b",
    re.IGNORECASE,
)
# Stat claims stay with their list. Split on sentence/comparison pivots, not
# every comma or "and" ("nine drives, 18 first downs, 3-of-7"). A newline
# or markdown heading is a clause boundary so a label on the previous line
# cannot own the next stat.
_STAT_CLAUSE_BREAK = re.compile(
    r"[.;:!?]|—|\n#{0,6}\s*|"
    r"\b(?:against|versus|compared to|whereas|while|but(?!\s+only))\b|"
    r"\bvs\.?\b",
    re.IGNORECASE,
)
_LOCATION_TEAM = re.compile(
    r"\b(?:in|at|into|from|leaves?|leaving|vs\.?|versus|against)\s+(?:the\s+)?"
    r"[A-Za-z][A-Za-z '’-]{1,24}",
    re.IGNORECASE,
)
_OBJECT_TEAM = re.compile(
    r"\b(?:bludgeoned|punished|torched|buried|pounded|gashed|beat)\s+"
    r"(?:the\s+)?[A-Za-z][A-Za-z '’-]{1,24}",
    re.IGNORECASE,
)
_RUSH_ATTEMPT_NEAR = re.compile(
    r"\b(?:rush(?:es|ing|ed)?|carr(?:y|ies|ied)|on the ground)\b",
    re.IGNORECASE,
)

# Completions only: "20/24" or "20-of-24". A bare "24-10" is a score, not a line.
_PASS_LINE = re.compile(
    r"(\d{1,2})\s*(?:/|-of-)\s*(\d{1,2})(?:\s*,\s*(\d{2,3})\s*(?:YDS|yards))?",
    re.IGNORECASE,
)

# Team rates, not a passer line. Checked around the N-of-M token.
_DOWN_CTX = re.compile(
    r"(?:third\s+down|fourth\s+down|on\s+third|red\s+zone|conversions?)",
    re.IGNORECASE,
)

# Bind the line to the player in the same clause. Prefer a miss over a
# false positive: no 96-character "vicinity" windows.
_BIND_VERBS = r"(?:went|was|finished|threw|completed|at)"

_TD_TYPES = frozenset(
    {
        "td",
        "touchdown",
        "passing touchdown",
        "rushing touchdown",
        "receiving touchdown",
        "interception touchdown",
        "fumble recovery touchdown",
        "punt return touchdown",
        "kickoff return touchdown",
    }
)

_FG_TYPES = frozenset({"fg", "field goal", "field-goal"})

_DAYTIME = frozenset({"morning", "midday", "afternoon"})

_WORD_COUNTS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

_EDITION_KEYS = (
    "headline",
    "dek",
    "videoHook",
    "theEdge",
    "storyline",
    "lastGameReview",
    "pressConferences",
    "lockerRoom",
    "currentState",
    "gamePlan",
    "nextGame",
    "matchups",
    "xsandos",
    "strategies",
    "spotlight",
    "coaching",
    "debates",
    "runOfShow",
    "injuries",
    "personnel",
)

_FG_YARD = re.compile(r"(\d{1,2})[-\s]yard(?:s)?\s+field goal", re.IGNORECASE)
_FG_LIST = re.compile(r"field goals?\s*\(([^)]+)\)", re.IGNORECASE)
_FG_COUNT = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d+)[ \t]+"
    r"([A-Za-z][A-Za-z ]{1,24}?)?[ \t]*field goals?\b",
    re.IGNORECASE,
)
# `(?<!:)` keeps "8:10 Las Vegas touchdown" as a clock, not 10 TDs.
_TD_COUNT = re.compile(
    r"(?<!:)\b(one|two|three|four|five|six|seven|eight|nine|ten|\d+)[ \t]+"
    r"([A-Za-z][A-Za-z ]{1,24}?)?[ \t]*touchdowns?\b",
    re.IGNORECASE,
)
_YARD_NIGHT = re.compile(
    r"\d+(?:\.\d+)?[-\s]yard(?:s)?\s+night\b",
    re.IGNORECASE,
)
_FINISHED_NIGHT = re.compile(r"\bfinished the night\b", re.IGNORECASE)
_QB_NIGHT = re.compile(r"\bquarterback night\b", re.IGNORECASE)
_NIGHT_WORD = re.compile(r"\bnights?\b", re.IGNORECASE)
_ECHO_INSTRUCTION = re.compile(
    r"\bdo not (?:call|write|invent|include|swap|substitute)\b"
    r"|this was not a night game"
    r"|never state a kickoff"
    r"|FACT CHECK RETRY"
    r"|SENTENCE REPAIR"
    r"|\[PRIVATE",
    re.IGNORECASE,
)
# Process / fact-checker asides that must not ship in published copy.
# Grandfathering is only for untouched archive editions stamped strictly
# before the 2026-10-29-1754 leak. A changed edition is always re-checked,
# whatever its stamp. Unit tests omit generatedAt and are always scanned.
# Compare parsed datetimes, not strings, so Z and offsets are the same instant.
_FACT_CHECKER_NOTE_BEFORE = datetime(2026, 10, 29, 17, 54, 31, tzinfo=timezone.utc)
# Unknown-scorer credit: skip unchanged archive editions stamped at or
# before the current develop edition. Compare datetimes, not strings.
_UNKNOWN_SCORER_BEFORE = datetime(2026, 12, 30, 9, 52, 24, tzinfo=timezone.utc)
_EDITION_DIFF_PATHS = (
    "data/narrative.json",
    "data/narrative_editions",
)
# Known process-vs-tape leaks from published editions (ce7eeebc coverage).
# Keep those alts, then add a tight referent+hedge union. Do not use a
# bare "not a label/description/verdict" or a lone "the wire"/"supplied".
_FACT_CHECKER_NOTE = re.compile(
    r"\bunlisted by name\b"
    r"|\bnone is listed here\b"
    r"|\bnot listed here\b"
    r"|\bsupplied wire\b"
    r"|\bsupplied data\b"
    r"|\bsource packet\b"
    r"|\bper the supplied\b"
    r"|\bthis wire(?!-to-wire)\b"
    r"|\bin this file\b"
    r"|\bnot stated in the\b"
    r"|\b(?:not|isn['’]t) credit for\b"
    r"|\bnot a claim that\b"
    r"|\bdo(?: not|n['’]t) tell that story\b"
    r"|\bdo(?: not|n['’]t) sell it as\b"
    r"|\bnothing here says\b"
    r"|\bnothing in the source packet\b"
    r"|\bthat(?:['’]s| is) a recovered snap\b"
    r"|\bnot a lost fumble\b"
    r"|\bwithout inventing a (?:sack |snap )?total\b"
    r"|\bnot a story about how\b"
    r"|\bnot a story about\b[^.\n]{0,80}"
    r"\b(?:takeaway|takeaways|interception|throw|throws|pick)\b"
    r"|\b(?:install|call)\b[^.\n]{0,80}"
    r"\b(?:not|isn['’]t) a(?:n)?\b[^.\n]{0,48}"
    r"\b(?:description|label|story)\b[^.\n]{0,80}"
    r"\b(?:throw|throws|interception|takeaway|takeaways|pick)\b",
    re.IGNORECASE,
)
# Meta-specific referents only. Lone "the wire" / "the packet" / "supplied"
# / "listed here" are ordinary football.
_META_REFERENT = re.compile(
    r"\bin this file\b"
    r"|\bin this wire\b"
    r"|\bthis wire(?!-to-wire)\b"
    r"|\bin the wire\b"
    r"|\bfrom the wire\b"
    r"|\bsupplied (?:data|wire)\b"
    r"|\bper the supplied\b"
    r"|\bsource packet\b"
    r"|\bthe source packet\b"
    r"|\bstated in the\b"
    r"|\bnot listed here\b"
    r"|\bnone is listed here\b"
    r"|\bunlisted by name\b",
    re.IGNORECASE,
)
_META_HEDGE = re.compile(
    r"\b(?:not|no|none|nothing|nobody|never|neither|without|unlisted|omitted|silent|untested)\b"
    r"|n['’]t\b"
    r"|\bdo(?: not|n['’]t)\b"
    r"|\bno other\b",
    re.IGNORECASE,
)
_GARBLED_RECORD = re.compile(
    r"\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\b"
    r"[^.!?]{0,48}\bgames?\s+of\s+\d{1,2}-\d{1,2}\b",
    re.IGNORECASE,
)
# Same-line team + yards only. Do not let \s+ eat a newline or heading.
_TEAM_GROUND = re.compile(
    r"\b((?:the\s+)?[A-Za-z][A-Za-z'’-]{1,20}"
    r"(?:\s+[A-Za-z][A-Za-z'’-]{1,20}){0,2})(?:['’]s)?"
    r"[ \t]+(?:was[ \t]+)?"
    r"(\d{2,3})[ \t]+"
    r"(?:on the ground|rush(?:ing)? yards)\b",
    re.IGNORECASE,
)
_GROUND_COPULA = frozenset({"is", "are", "was", "were", "be", "been", "am"})
_TEAM_RUSH_YARDS = re.compile(
    r"\b(\d{2,3})\s+(?:(?:team\s+)?rush(?:ing)?\s+yards|"
    r"yards on the ground|on the ground|"
    r"rushing(?!\s+attempts?))\b",
    re.IGNORECASE,
)
_RAN_FOR_YARDS = re.compile(
    r"\b(?:ran|rushed) for (\d{2,3})(?:\s+yards)?\b",
    re.IGNORECASE,
)
_RUSH_SUBJECT_LEAD = re.compile(
    r"^(?:the\s+)?([A-Za-z][A-Za-z .’-]+?)(?:,\s+which)?\s+"
    r"(?:had|finished with|ran for|rushed for|managed|"
    r"was(?=\s+\d)|were(?=\s+\d))\b",
    re.IGNORECASE,
)
_PLAYER_ALONE = re.compile(
    r"\bfrom\s+([A-Za-z][A-Za-z .’-]+?)(?:\s+alone)?\b",
    re.IGNORECASE,
)
_SCOPED_STAT_REWRITE = re.compile(
    r"\b(?:"
    r"on (?:its|their|the|a|his|her)\s+\w+\s+(?:drive|possession)|"
    r"on the opening (?:drive|possession)|"
    r"(?:before|after)\s+(?:halftime|the break)|"
    r"in the (?:first|second) half|"
    r"in the \w+\s+quarter|"
    r"(?:first|second|third|fourth)\s+quarter"
    r")\b",
    re.IGNORECASE,
)
_TEAM_PASS_YARDS = re.compile(
    r"\b(\d{2,3})\s+(?:net\s+)?passing yards\b",
    re.IGNORECASE,
)
_ABSOLUTE_CLAIM = re.compile(
    r"\b(?:the\s+)?(?:only|lone)\s+"
    r"(?:time|play|shot|miss|completion|incompletion|throw|target|"
    r"deep[- ]middle|vertical)\b"
    r"|\bthe only\b[^.!?]{0,80}"
    r"(?:deep|vertical|miss|shot|drive|interception|incompletion)",
    re.IGNORECASE,
)
_FIRST_PLAY_CLAIM = re.compile(
    r"\bthe first\b(?!\s*-?\s*(?:down|half|quarter|and|open|clean|window|"
    r"read|look|lb|linebacker|snap|safety|level|man|wave|hat|lead|night|"
    r"completion))"
    r"[^.!?—]{0,60}"
    r"(?:\bTD\b|touchdown|field goal|interception|\bINT\b|fumble|"
    r"deep[- ]|vertical|completion)",
    re.IGNORECASE,
)
_FIRST_ORDINAL = re.compile(
    r"\b(?:the\s+)?first\s+(?:lb|linebacker|snap|down|quarter|half|and|"
    r"lead|night)\b"
    r"|\bin the first\b"
    r"|\b1st-and-\d+",
    re.IGNORECASE,
)
_NIGHT_IDIOM = re.compile(
    r"\b\d+(?:\.\d+)?[-\s]?(?:point|tackle|yard)s?\s+nights?\b"
    r"|\bnightmare\b"
    r"|\bquarterback night\b"
    r"|\bfinished the night\b"
    r"|\b\d+-of-\d+\s+nights?\b"
    r"|\bpossession night\b"
    r"|\bon a night\b"
    r"|\bthe entire\b[^.!?]{0,24}\bnights?\b"
    r"|\bdo not call it a night game\b",
    re.IGNORECASE,
)
_NIGHT_THIS_GAME = re.compile(
    r"\bnight game\b"
    r"|\bprime-time\s+nights?\b"
    r"|\b(?:sunday|monday|thursday|friday|saturday)\s+night\b",
    re.IGNORECASE,
)
_ENTIRE_SCORES = re.compile(
    r"\bthose\s+(?P<count>one|two|three|four|\d+)\s+scores?\s+"
    r"were\s+(?:the\s+entire|all of)\b"
    r"(?:[^0-9]{0,32}?(?P<points>\d{1,2}))?",
    re.IGNORECASE,
)
_FINAL_SCORE_CLAIMS = (
    re.compile(
        r"\bbeat(?:\s+the)?\s+(?:[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,2})\s+"
        r"(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:edged|held off|outscored|topped|dispatched|got past)"
        r"(?:\s+the)?\s+"
        r"(?:[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,2})\s+"
        r"(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
    ),
    re.compile(
        r"\bfell\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwon the opener\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwon\s+(\d{1,2})\s*[–-]\s*(\d{1,2})"
        r"(?=\s+(?:in|against)\b|\s*[.]|\s*$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwon\s+in\s+[A-Za-z]+(?:\s+[A-Za-z]+){0,2},\s+"
        r"(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bended(?:\s+(?:up|it))?\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bthe final(?:\s+in\s+[A-Za-z]+(?:\s+[A-Za-z]+){0,2})?\s+was\s+"
        r"(\d{1,2})\s*[–-]\s*(\d{1,2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:a|the)\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\s+win\b",
        re.IGNORECASE,
    ),
)
_IN_GAME_MARKED_SCORES = (
    re.compile(r"\bmade it\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\b", re.IGNORECASE),
)
_IN_GAME_SCORE_WORDS = re.compile(
    r"\b(?:led|lead(?:ing)?|ahead|up|at halftime|tied|"
    r"after the (?:first|second|third)|"
    r"in the (?:first|second|third|fourth)(?:\s+quarter)?|"
    r"made it)\b",
    re.IGNORECASE,
)
_TD_RUN_VERB = re.compile(
    r"\b(?:scored|touchdown|\bTD\b|punched(?:\s+it)?\s+in|"
    r"plunged(?:\s+it)?\s+in|ran it in|went in|walked(?:\s+it)?\s+in|"
    r"took it in|found the end zone|crossed the goal line|"
    r"capped the drive|"
    r"bulled(?:\s+it)?\s+in|dove(?:\s+in)?|scampered(?:\s+in)?|"
    r"powered(?:\s+it)?\s+in|rumbled(?:\s+in)?)\b",
    re.IGNORECASE,
)
_KICKER_FROM = re.compile(
    r"\b(?:butker|myers|the kicker)\b[^.!?]{0,32}\bfrom\s+(\d{1,2})\b",
    re.IGNORECASE,
)
_FG_MAKE_CLAIM = re.compile(
    r"\b(?:hit|made|nailed|drilled|converted|stand|stood|good|"
    r"answered|connected|knocked)\b",
    re.IGNORECASE,
)
_FG_MISS_CLAIM = re.compile(
    r"\b(?:miss(?:ed)?|no good|wide|blocked|short)\b",
    re.IGNORECASE,
)
_TOTAL_YARDS_CLAIM = re.compile(
    r"\b(\d{2,3})\s+total yards\b",
    re.IGNORECASE,
)
_FIRST_LEAD = re.compile(
    r"\b((?:the\s+)?[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,2})\s+"
    r"took the first lead\b",
    re.IGNORECASE,
)
_DOMINATED_CLOCK = re.compile(
    r"\bdominat\w+\s+possession,\s+(\d{1,2}:\d{2})\s+to\s+(\d{1,2}:\d{2})\b",
    re.IGNORECASE,
)
_HALF_CLOCK = re.compile(
    r"\b(\d{1,2}:\d{2})\b(?:(?!\s*(?:AM|PM)|\d{1,2}:\d{2}).){0,40}"
    r"\b(?:in|of)\s+the\s+(?:first|second)\s+half\b"
    r"|\b(?:in|of)\s+the\s+(?:first|second)\s+half\b"
    r"(?:(?!\s*(?:AM|PM)|\d{1,2}:\d{2}).){0,40}\b(\d{1,2}:\d{2})\b",
    re.IGNORECASE,
)
_QUARTER_CLOCK = re.compile(
    r"\b(\d{1,2}:\d{2})\b(?:(?!\s*(?:AM|PM)|\d{1,2}:\d{2}).){0,40}"
    r"\bin\s+the\s+\w+\s+quarter\b"
    r"|\bin\s+the\s+\w+\s+quarter\b"
    r"(?:(?!\s*(?:AM|PM)|\d{1,2}:\d{2}).){0,40}\b(\d{1,2}:\d{2})\b",
    re.IGNORECASE,
)
_PLAYER_RUSH_YARDS = re.compile(
    r"\b([A-Za-z][A-Za-z .’-]+?)\s+(?:ran|rushed)\s+for\s+(\d{2,3})\s+yards\b"
    r"|\b([A-Za-z][A-Za-z .’-]+?)\s+had\s+(\d{2,3})\s+rushing yards\b"
    r"|\b([A-Za-z][A-Za-z .’-]+?)\s+had\s+(\d{2,3})\s+yards\b",
    re.IGNORECASE,
)
_PLAYER_CARRY_LINE = re.compile(
    r"\b(?P<name>[A-Za-z][A-Za-z .’-]+?)\s+"
    r"(?:"
    r"carried\s+(?P<c1>\d{1,2})\s+times\s+for\s+(?P<y1>\d{2,3})\s+yards"
    r"|"
    r"finished with\s+(?P<y2>\d{2,3})\s+yards\s+on\s+(?P<c2>\d{1,2})\s+carries"
    r"|"
    r"had\s+(?P<c3>\d{1,2})\s+carries\s+for\s+(?P<y3>\d{2,3})\s+yards"
    r"|"
    r"ran\s+(?P<c4>\d{1,2})\s+times\s+for\s+(?P<y4>\d{2,3})\s+yards"
    r")\b",
    re.IGNORECASE,
)
_WIN_MARGIN = re.compile(
    r"\b(?:won|beat(?:\s+the)?(?:\s+[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,2})?)"
    r"\s+by\s+(\d{1,2})\b",
    re.IGNORECASE,
)
_HALFTIME_SCORE_CLAIMS = (
    re.compile(
        r"\bled\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\s+at\s+(?:the\s+)?half(?:time)?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\btook\s+a\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\s+lead\s+into\s+halftime\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwent\s+up\s+(\d{1,2})\s*[–-]\s*(\d{1,2})\s+before\s+the\s+break\b",
        re.IGNORECASE,
    ),
)
_SCORE_COUNT_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
}
_PROSE_KEYS = (
    "dek",
    "videoHook",
    "theEdge",
    "storyline",
    "lastGameReview",
    "currentState",
    "gamePlan",
    "nextGame",
    "matchups",
    "debates",
    "coaching",
    "strategies",
    "runOfShow",
    "spotlight",
)
_AFTER_NON_PLAY = re.compile(
    r"\b(?:a|the|this|that|their)\s+"
    r"(?:win|loss|game|kickoff|season|start|week|result)\b",
    re.IGNORECASE,
)
_SEQUENCE_GAIN = re.compile(
    r"\b(\d{1,3})[-\s]yard(?:s)?\b|\b(\d{1,3})\s+yards\b",
    re.IGNORECASE,
)
_POSSESSION_CLOCK = re.compile(
    r"\b(\d{1,2}:\d{2})\b(?!\s*(?:AM|PM))(?:\s+(?:of\s+)?(?:possession|clock))?",
    re.IGNORECASE,
)
_FIRST_DOWNS = re.compile(r"\b(\d{1,2})\s+first downs?\b", re.IGNORECASE)
_FIRST_DOWN_VOLUME = re.compile(
    r"first-down volume\s*\((\d{1,2})\)",
    re.IGNORECASE,
)
_OWN_FIRST_DOWNS = re.compile(
    r"\b(?:posting|posted|had|has|putting up|put up)\s+"
    r"(\d{1,2})\s+of (?:its|their|our) own\b",
    re.IGNORECASE,
)
_POSSESSION_HELD = re.compile(
    r"\b(?:held the ball|held it|sat on|had the ball for|"
    r"had the ball\s+\d{1,2}:\d{2}|had it for|"
    r"kept the ball for|kept it for|"
    r"won the clock|lost the clock|time of possession|"
    r"on the field for|possessed it for)\b|"
    r"\bhad\s+\d{1,2}:\d{2}\b|"
    r"\bwas\s+\d{3},\s+\d{1,2},\s+\d{1,2}:\d{2}\b|"
    r"\bstays?\s+on\b",
    re.I,
)
_NFL_ABBR = frozenset(
    {
        "ARI",
        "ATL",
        "BAL",
        "BUF",
        "CAR",
        "CHI",
        "CIN",
        "CLE",
        "DAL",
        "DEN",
        "DET",
        "GB",
        "HOU",
        "IND",
        "JAX",
        "KC",
        "LAC",
        "LAR",
        "LV",
        "MIA",
        "MIN",
        "NE",
        "NO",
        "NYG",
        "NYJ",
        "PHI",
        "PIT",
        "SEA",
        "SF",
        "TB",
        "TEN",
        "WSH",
    }
)
_POSSESSION_OBJECT = re.compile(
    r"\bsat on\s+(?:the\s+)?(?!ball\b|football\b)[A-Za-z][A-Za-z '’-]+|"
    r"\bkeep(?:s|t|ing)?\s+(?:the\s+)?[A-Za-z][A-Za-z '’-]+?['’]s\s+offense|"
    r"\bout-?gained\s+(?:the\s+)?[A-Za-z][A-Za-z '’-]+|"
    r"\bagainst\s+(?:the\s+)?[A-Za-z][A-Za-z '’-]+|"
    r"\bpunched\s+(?:the\s+)?[A-Za-z][A-Za-z '’-]+|"
    r"\b(?:the\s+)?[A-Za-z][A-Za-z '’-]+?\s+(?:game|finale|tape|film|box)\b",
    re.IGNORECASE,
)
# Score-clause object slot: "to|against|beat|at|vs <Team>".
_SCORE_OBJECT_AFTER = re.compile(
    r"\b(to|against|at|vs\.?|versus)\s+(?:the\s+)?"
    r"([A-Za-z][A-Za-z '’-]+)",
    re.IGNORECASE,
)
_SCORE_OBJECT_BEAT = re.compile(
    r"\b(?:beat|fell)\s+(?:the\s+)?"
    r"([A-Za-z][A-Za-z '’-]+?)\s*$",
    re.IGNORECASE,
)
# claim_at is the start of 'beat' on _FINAL_SCORE_CLAIMS.
_SCORE_OBJECT_BEAT_SPAN = re.compile(
    r"\b(?:beat|fell)\s+(?:the\s+)?"
    r"([A-Za-z][A-Za-z '’-]+?)\s+\d",
    re.IGNORECASE,
)
_AFTER_SCORE_SKIP = re.compile(
    r"^(?:(?:won|lost|beat|fell)\s+)?"
    r"(?:(?:the\s+)?[A-Za-z][A-Za-z '’-]{1,40}\s+)?"
    r"\d{1,2}\s*[–-]\s*\d{1,2}",
    re.IGNORECASE,
)
_KC_VOICED_TOP = re.compile(
    r"(?:^|\n)\s*time of possession\s*\(\d{1,2}:\d{2}\)",
    re.IGNORECASE,
)
_SAT_ON_BALL = re.compile(
    r"\bsat on the (?:ball|football)\b",
    re.IGNORECASE,
)
_SEGMENT_CLOCK_RANGE = re.compile(
    r"\d{1,2}:\d{2}\s*[-–]\s*\d{1,2}:\d{2}"
)
_GAME_CLOCK_AFTER = re.compile(
    r"\s*(?:"
    r"into\s+the\s+(?:game|first|second|third|fourth|"
    r"opening|quarter|half|period)\b|"
    r"left\b|remaining\b|to\s+go\b|"
    r"(?:in|of)\s+the\s+(?:first|second|third|fourth|"
    r"opening|quarter|half|period)\b|"
    r"in\b(?!\s+(?:the\s+)?[A-Z])|"
    r"mark\b"
    r")",
    re.IGNORECASE,
)
_HAD_ON_GAMEDAY = re.compile(
    r"\b(?:had|only)\s+(\d{1,2})\s+on\s+"
    r"(?:Sunday|Monday|Thursday|Friday|Saturday|gameday)\b",
    re.IGNORECASE,
)
_FIRST_DOWNS_AND_CLOCK = re.compile(
    r"first downs?\s+and\s*$",
    re.IGNORECASE,
)
_RATE_OR_OTHER_GAME = re.compile(
    r"per[-\s]?game|"
    r"(?:first downs?|averaged?)\s+a game|"
    r"\baveraged?\b|"
    r"through\s+\w+\s+weeks?|"
    r"coming in\b",
    re.IGNORECASE,
)
_COMPARISON_TAIL = re.compile(
    r"\b(?:the\s+)?([A-Za-z][A-Za-z .’-]+?)['’]s?\s+"
    r"(\d{1,2})\s+and\s+(\d{1,2}:\d{2})\b"
)
_AGAINST_OTHER_TEAM = re.compile(
    r"\bagainst\s+(?:the\s+)?[A-Z][A-Za-z][A-Za-z'’.-]*"
    r"(?:\s+[A-Z][A-Za-z'’.-]*){0,2}"
)
_GAME_LABEL_TEAM = re.compile(
    r"\b(?:the\s+)?[A-Za-z][A-Za-z '’-]{1,24}?\s+"
    r"(?:tape|film|box|finale|game|night|win|loss|victory)\b",
    re.IGNORECASE,
)
# Proper-noun score labels only ("Indianapolis 33-30"). Do not strip
# verbs like "lost 24-10" — that used to hide Miami and bind KC.
_GAME_SCORE_LABEL = re.compile(
    r"\b(?:the\s+)?[A-Z][A-Za-z'’-]+(?:\s+[A-Z][A-Za-z'’-]*){0,2}"
    r"\s+\d{1,2}[-–]\d{1,2}\b"
)
_SCRIPT_OPENER = re.compile(
    r"^(?:Open|First-and|Second-and|Third-and|Fourth-and|If)\b",
    re.IGNORECASE,
)
_CARD_HEADING_KEYS = ("title", "topic", "unit", "segment")
_GAME_YARDS = re.compile(r"\b(\d{3})[-\s]yard(?:s)?\b", re.IGNORECASE)
_NEVER_PLAY_CLAIM = re.compile(
    r"\bnever\s+(?:threw|completed|ran|scored|allowed|asked|hit|found|"
    r"targeted|connected)\b",
    re.IGNORECASE,
)
_ONES_WORDS = (
    "one|two|three|four|five|six|seven|eight|nine"
)
_TEEN_WORDS = (
    "ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
    "eighteen|nineteen"
)
_TENS_WORDS = "twenty|thirty|forty"
_HYPHEN_NUM = rf"(?:{_TENS_WORDS})-(?:{_ONES_WORDS})"
# Longest match first so "twenty-two touches" is 22, not "two touches".
_NUM_TOKEN = (
    rf"{_HYPHEN_NUM}|\d{{1,3}}|{_TEEN_WORDS}|{_TENS_WORDS}|zero|{_ONES_WORDS}"
)
# One decimal guard for every count regex: a lookbehind so `2.5 sacks`
# is not an integer `5 sacks`. Do not also skip on `text[start-1] == '.'`.
_COUNT_NUM = rf"(?<![\d.])(?:{_NUM_TOKEN})"
_NUMBER_WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
}
_TOTAL_DRIVES = re.compile(
    rf"\b({_COUNT_NUM})\s+(?:total\s+)?drives\b",
    re.IGNORECASE,
)
_TOUCH_COUNT = re.compile(
    rf"\b({_COUNT_NUM})\s+touches\b|"
    rf"\btouched the ball\s+({_COUNT_NUM})\s+times\b|"
    rf"\bhandled the ball\s+({_COUNT_NUM})\s+times\b",
    re.IGNORECASE,
)
# Game-total touches only. Red-zone / drive / quarter windows are not
# on the ESPN usage row, so they must not be compared to 20.
_TOUCH_WINDOW = re.compile(
    r"\b(?:"
    r"red[- ]zone|goal[- ]line|"
    r"on (?:this|the|that) drive|(?:this|that|the) drive|"
    r"per quarter|each quarter|by quarter|"
    r"opening (?:drive|script)|two-minute|"
    r"inside the \d+"
    r")\b",
    re.IGNORECASE,
)
# "40-dropback" / "40 dropbacks" are attempt claims. Bare "40-drop vacuum"
# is metaphor and is not Mahomes' pass-attempt total.
_DROP_ATTEMPT = re.compile(
    rf"\b({_COUNT_NUM})-dropbacks?\b|"
    rf"\b({_COUNT_NUM})\s+dropbacks?\b|"
    rf"\bthrew\s+({_COUNT_NUM})\s+passes\b|"
    rf"\battempted\s+({_COUNT_NUM})\s+passes\b|"
    rf"\b({_COUNT_NUM})[-\s]attempts?\b",
    re.IGNORECASE,
)
_OWNER_ADVERB = r"(?:(?:\w+ly|already|now|also|still|just|currently)\s+)*"
# "Kansas City has to help after 5 hits" is not a recorded-stat claim.
_OWNER_VERBS = (
    rf"{_OWNER_ADVERB}(?:posted|recorded|notched|did\s+record|"
    rf"(?:had|has)(?!\s+to\b))"
)
_TEAM_UNIT = r"(?:\s+(?:defense|defence|front))?"
_PROPER_NAME = r"(?-i:[A-Z][A-Za-z''-]+(?:\s+[A-Z][A-Za-z''-]+)?)"
_NAME_SUFFIX = r"(?:\s+(?:Jr|Sr|II|III|IV)\.?)?"
_SACK_WEEKDAY_CAP = (
    r"Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday"
)
_SACK_FUNC_CAP = (
    r"The|A|An|If|When|Whenever|Though|Although|Because|While|After|Before|"
    r"With|Without|As|For|So|And|But|Or|Yet|Nor|Once|Unless|Until|"
    r"Whether|Should|Had|Were|Did|Does|Can|Could|May|Might|"
    r"Through|During|Since|Despite|Unlike|Beyond|Given|Assuming|"
    r"Provided|Suppose|Supposing"
)
_SACK_PERSON = (
    rf"(?!(?:{_SACK_WEEKDAY_CAP}|{_SACK_FUNC_CAP})\b){_PROPER_NAME}"
)
_DEFENDER_PERSON = rf"({_SACK_PERSON}{_NAME_SUFFIX})"
_RUSH_REMAINDER = re.compile(
    rf"\bthe\s+(?:other|remaining)\s+({_COUNT_NUM})\s+attempts\b",
    re.IGNORECASE,
)
_REMAINDER_ITEM = re.compile(
    rf"\s*(?:and\s+)?"
    rf"(?:"
    rf"(?P<n1>{_PROPER_NAME})\s*\(\s*(?P<c1>{_COUNT_NUM})\s*\)|"
    rf"(?P<n2>{_PROPER_NAME})\s+with\s+(?P<c2>{_COUNT_NUM})|"
    rf"(?P<c3>{_COUNT_NUM})\s+by\s+(?P<n3>{_PROPER_NAME})|"
    rf"(?P<n4>{_PROPER_NAME})\s+(?P<c4>{_COUNT_NUM})"
    rf")"
    rf"\s*(?:,|/|;|and\b|—|–|-)?",
)
# Halves are sack-only. `(?<![\d.])` still stops `2.5 sacks` from becoming `5`.
_SACK_NUM = rf"(?:\d+\.\d+|{_COUNT_NUM})"
_SACK_COUNT = re.compile(
    rf"\bsacked\s+(?P<sack_qb>{_PROPER_NAME})\s+(once|twice|{_SACK_NUM})(?:\s+times)?\b|"
    rf"\b(?:was\s+)?(?:repeatedly\s+)?sacked[,;]?\s+"
    rf"(once|twice|{_SACK_NUM})\s+times(?:\s+in all)?\b|"
    rf"\bsacked\s+(once|twice|{_SACK_NUM})(?:\s+times)?\b|"
    rf"\bwent down\s+(once|twice|{_SACK_NUM})(?:\s+times)?\s+for sacks\b|"
    rf"\b(?:was\s+)?taken down\s+(once|twice|{_SACK_NUM})(?:\s+times)?\b|"
    rf"\b(?:The\s+)?(?P<sack_owner>{_SACK_PERSON})"
    rf"{_TEAM_UNIT}\s+{_OWNER_VERBS}\s+"
    rf"(?:(?:a\s+)?(?:team|game|club|season)[- ]high\s+)?"
    rf"(?P<sack_n>(?<!half\s)(?:a|an)|once|twice|{_SACK_NUM})\s+sacks?\b|"
    # Bare totals stay integers. `(?<![\d.])` on `_COUNT_NUM` so `2.5 sacks`
    # is not a `5 sacks` team total (run 45149121946 leftover). Named
    # defenders still match halves through `_SACK_NUM` on owner-verbs.
    rf"\b({_COUNT_NUM})\s+sacks\b",
    re.IGNORECASE,
)
_QB_HIT_COUNT = re.compile(
    rf"\bhit\s+(?P<hit_qb>Mahomes|Willis)\s+(?:\w+\s+){{0,2}}({_COUNT_NUM})\s+times\b|"
    rf"\bhit\s+(?:\w+\s+){{0,2}}({_COUNT_NUM})\s+times\b|"
    rf"\b(?:The\s+)?(?P<hit_owner>{_PROPER_NAME})"
    rf"{_TEAM_UNIT}\s+{_OWNER_VERBS}\s+"
    rf"({_COUNT_NUM})\s+(?:quarterback\s+|QB\s+)?hits\b|"
    rf"\b({_COUNT_NUM})\s+(?:quarterback\s+|QB\s+)?hits\b",
    re.IGNORECASE,
)
_SEASON_SPAN = re.compile(
    r"\b(?:this year|last year|this season|last season|"
    r"a year ago|on the year|for the season|"
    r"on the season(?!-)|"
    rf"through\s+(?:{_NUM_TOKEN})\s+games?|"
    r"so far|in\s+20\d{2})\b",
    re.IGNORECASE,
)
_PERCENT_SACK_RATE = re.compile(
    r"\d+(?:\.\d+)?\s+percent(?:age)?\s+sack(?:s|\s+rate)\b",
    re.IGNORECASE,
)
_PRESSURE_OWNER = re.compile(
    rf"\b(?:The\s+)?({_PROPER_NAME}){_TEAM_UNIT}\s+{_OWNER_VERBS}\s+",
)
# "Miami's 5 QB hits" binds; "Kansas City's plan after 5 hits" does not.
_POSSESSIVE_PRESSURE = re.compile(
    rf"\b({_PROPER_NAME})['’]s\s+(?:(?:{_COUNT_NUM})\s+)?(?:QB\s+)?"
    rf"(?:hits?|sacks?)\b",
    re.IGNORECASE,
)
_QB_ALIASES = {
    "mahomes": "kc_qb",
    "patrick": "kc_qb",
    "willis": "opp_qb",
    "malik": "opp_qb",
}
_TEAM_SIDES = {
    "miami": "kc_qb",
    "dolphins": "kc_qb",
    "mia": "kc_qb",
    "kansas": "opp_qb",
    "chiefs": "opp_qb",
    "kc": "opp_qb",
}
_PRESSURE_WINDOW = re.compile(
    r"\b(?:first|second|third|fourth|q[1-4])\s+quarter\b|"
    r"\b(?:first|second)\s+half\b|"
    r"\b(?:denver|broncos)\s+opener\b|"
    r"\bin the opener\b|"
    r"\bof\s+(?:bo\s+)?nix\b",
    re.IGNORECASE,
)
_ILLEGAL_USE = re.compile(
    r"\billegal[-\s]use\b|\billegal use of hands\b",
    re.IGNORECASE,
)
_SAME_LOOK = re.compile(
    r"\bsame (?:jumbo )?look\b|"
    r"\bboth snaps\b|"
    r"\bboth of the\s+(?:\w+\s+){0,2}snaps\b|"
    r"\bboth\s+goal-line\s+snaps\b|"
    r"\bboth\s+(?:\w+\s+){0,2}snaps\b|"
    r"\bboth\s+(?:\w+\s+){0,2}runs\b|"
    r"\beach\s+(?:\w+\s+){0,2}snaps?\b",
    re.IGNORECASE,
)
_FIRST_MINUTES = re.compile(
    rf"\b(?:first|within|inside(?:\s+of)?)\s+({_NUM_TOKEN})\s+minutes?\b|"
    rf"\b(?:first|within|inside(?:\s+of)?)\s+({_NUM_TOKEN})\s+seconds?\b|"
    rf"\bwithin the opening\s+({_NUM_TOKEN})\s+minutes?\b|"
    rf"\b(?:in under|under|less than|fewer than)\s+({_NUM_TOKEN})\s+minutes?\b|"
    rf"\b(?:in under|under|less than|fewer than)\s+({_NUM_TOKEN})\s+seconds?\b|"
    rf"\bbarely\s+({_NUM_TOKEN})\s+seconds?\s+in\b|"
    rf"\b(?:two|three|{_NUM_TOKEN})[-\s]minute opening\b",
    re.IGNORECASE,
)
_SCORE_CLAIM = re.compile(
    r"\b(?:scored|score|strike|touchdown|opening|td|end zone)\b",
    re.IGNORECASE,
)
_OPENING_DRIVE = re.compile(
    rf"\bopening drive\s+took\s+(\d{{1,2}}:\d{{2}}|{_NUM_TOKEN}\s+minutes?)\b",
    re.IGNORECASE,
)
_INT_AT_CLOCK = re.compile(
    r"\b([A-Z][A-Za-z''.-]+)\s+intercept(?:ed|s|ion)\b"
    r"[^.!?\n]{0,72}?\bQ([1-4])\s+(\d{1,2}:\d{2})\b",
    re.IGNORECASE,
)
_PASS_TD_COUNT = re.compile(
    rf"\bthrew\s+({_COUNT_NUM})\s+touchdown\s+passes\b|"
    rf"\b({_COUNT_NUM})\s+touchdown\s+passes\b|"
    rf"\b\d{{1,2}}-of-\d{{1,2}}\s+with\s+({_COUNT_NUM})\s+touchdowns?\b|"
    rf"\b(?:with|and)\s+({_COUNT_NUM})\s+touchdowns?\b",
    re.IGNORECASE,
)
# Name tokens stay case-sensitive so IGNORECASE cannot turn "was"/"one"/"an"
# into a player. Only the verb is case-insensitive.
_FUMBLE_PAREN = re.compile(
    r"(?i:fumble)[^.!?]{0,40}\(([A-Z][A-Za-z''-]+)\)",
)
_FUMBLE_FORCED = re.compile(
    r"\b([A-Z][A-Za-z''’-]+(?:['’]\s*s?)?)\s+"
    r"(?i:forced|recovered|caused|blew up)\b[^.!?]{0,48}(?i:fumble)\b"
    r"|(?i:fumble)[^.!?]{0,48}\b(?i:forced|recovered|caused)\s+by\s+"
    r"([A-Z][A-Za-z''’-]+(?:['’]\s*s?)?)",
)
# Possessive / curly / spaced-typo tails are captured so _reject can
# normalize them locally. Do not fold those forms in _last_name_token.
_INT_CREDIT = re.compile(
    r"\b([A-Z][A-Za-z-]+(?:['’]\s*s?)?)\s+(?i:intercept(?:ed|ion)|INT)\b"
    r"|\b(?i:intercept(?:ed|ion)|INT)\s+by\s+([A-Z][A-Za-z''’-]+)",
)
_VENUE_CREDIT_TOKENS = frozenset(
    {
        "allegiant",
        "arrowhead",
        "geha",
        "sofi",
        "lambeau",
        "empower",
        "highmark",
        "hard",
        "rock",
        "stadium",
        "field",
        "coliseum",
        "dome",
    }
)
_INTERCEPTED_BY_TEXT = re.compile(
    r"intercepted by\s+([A-Z]\.?[A-Za-z''-]+)",
    re.IGNORECASE,
)
_SEASON_TD_LEDGER = re.compile(
    r"\bon the season(?!-)\b|\bseason ledger\b|\bcareer\b|\bthis year\b",
    re.IGNORECASE,
)
_NOT_PLAYER_TOKENS = frozenset(
    {
        "then",
        "that",
        "this",
        "those",
        "these",
        "they",
        "them",
        "their",
        "there",
        "one",
        "was",
        "were",
        "and",
        "the",
        "late",
        "deep",
        "middle",
        "an",
        "a",
        "his",
        "her",
        "he",
        "she",
        "it",
        "who",
        "when",
        "after",
        "before",
        "arrowhead",
    }
)
_GARBLED_INITIAL = re.compile(r"\b([A-Z])['’]([A-Z][a-z]{3,})\b")
_BETWEEN_TACKLES = re.compile(r"\bbetween the tackles\b", re.IGNORECASE)
_ZONE_BLITZ_INT = re.compile(
    r"\bzone[- ]blitz\b[^.!?]{0,160}\b(?:int|intercept(?:ion)?)\b",
    re.IGNORECASE,
)
# Repair notes / retry echoes must not re-veto after the claim is gone.
_SCHEME_NOTE = re.compile(
    r"\bdo not (?:call|write|invent|include)\b"
    r"|\bdoes not back\b"
    r"|\bmay not write\b"
    r"|\bSCHEME LIMITS\b"
    r"|\bFACT CHECK RETRY\b"
    r"|\bSENTENCE REPAIR\b",
    re.IGNORECASE,
)
_SCHEME_SNIPPETS = (
    "between the tackles",
    "zone blitz",
    "zone-blitz",
)
_SNAP_LATER = re.compile(
    r"\b(?:\d+|one|two|three|four|five|six)\s+snaps?\b[^.!?]{0,48}\blater\b"
    r"|\blater\b[^.!?]{0,48}\b(?:\d+|one|two|three|four|five|six)\s+snaps?\b",
    re.IGNORECASE,
)
_ORPHAN_OPENER = re.compile(
    r"^(?:He|She|They|It|This|That|Those|These|His|Her|Their|the same)\b",
    re.IGNORECASE,
)
_DANGLING_NAME = re.compile(
    r"^[A-Z][a-z]+(?:\s+at\b|\s+took\b).{0,48}$",
)
_ORPHAN_VERB = re.compile(
    r"\b(?:is|was|were|are|won|lost|had|has|scored|made|hit)\b",
    re.IGNORECASE,
)
# Finite-verb classes for _has_finite_verb (V2/V8). Distinct so each class
# can be removed independently. Past participle "broken" is not simple past.
# VERB_CLASS:irregular_past
_FINITE_IRREGULAR_PAST = re.compile(
    r"^(?:threw|ran|caught|took|beat|led|held|kept|fell|"
    r"went|came|gave|got|left|found|broke|drove|built|"
    r"won|lost|made|had|hit|did|was|were)$"
)
# VERB_CLASS:regular_ed
# Stem of 4+ letters so "speed" / "need" do not count as past tense.
_FINITE_REGULAR_ED = re.compile(r"^[a-z]{4,}ed$")
# VERB_CLASS:present_s
# Closed list: a generic [a-z]{3,}s match treats "pass"/"snaps" as verbs.
_FINITE_PRESENT_S = re.compile(
    r"^(?:throws|hits|runs|stops|drives|looks)$"
)
# VERB_CLASS:auxiliary
_FINITE_AUX = re.compile(
    r"^(?:is|was|were|are|has|had|did|does|"
    r"will|would|can|could|should|must|may|might)$"
)
# VERB_CLASS:negated_contraction
_FINITE_NEGATED = re.compile(
    r"^(?:didn|wasn|weren|isn|aren|hasn|haven|hadn|"
    r"can|couldn|won|wouldn|shouldn|doesn|don)['\u2019]t$"
)
_QUANTIFIER_MODIFIERS = frozenset(
    {
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "one",
        "big",
        "late",
        "key",
        "early",
        "quick",
        "short",
        "long",
        "deep",
        "heavy",
        "third-down",
        "fourth-down",
        "red-zone",
        "blitz",
        "more",
        "many",
        "few",
        "several",
        "no",
        "zero",
        "all",
        "some",
        "any",
    }
)
_SUBJECT_PRONOUNS = frozenset(
    {"he", "she", "they", "it", "we", "i", "who", "that", "both"}
)
_WH_OPENERS = frozenset(
    {"what", "who", "why", "when", "where", "how", "which"}
)
_LEFT_COMPLEMENT = frozenset(
    {
        "the",
        "a",
        "an",
        "his",
        "her",
        "their",
        "its",
        "our",
        "with",
        "after",
        "before",
        "early",
        "late",
        "for",
        "on",
        "in",
        "to",
        "from",
        "at",
        "by",
        "practice",
        "camp",
        "game",
        "field",
        "pocket",
    }
)
_DETERMINERS = frozenset({"the", "a", "an", "this", "that", "these", "those"})
_ADVERBS = frozenset(
    {
        "very",
        "too",
        "so",
        "just",
        "still",
        "already",
        "almost",
        "nearly",
        "well",
        "once",
        "never",
        "always",
        "also",
        "even",
    }
)
_ED_PREDECESSOR_BLOCK = frozenset(
    {
        "a",
        "an",
        "the",
        "as",
        "plus",
        "or",
        "and",
        "then",
        "with",
        "vs",
        "versus",
        "of",
        "for",
        "to",
        "from",
        "by",
        "on",
        "in",
        "at",
        "into",
        "onto",
        "over",
        "under",
        "after",
        "before",
        "than",
        "but",
        "if",
        "when",
        "while",
        "via",
        "per",
        "like",
        "unlike",
        "including",
        "this",
        "that",
        "these",
        "those",
        "its",
        "his",
        "her",
        "their",
        "our",
    }
)
_INTRANSITIVE_ED = frozenset(
    {
        "started",
        "exploded",
        "returned",
        "arrived",
        "recovered",
        "stayed",
        "finished",
        "sounded",
        "downplayed",
        "traveled",
        "travelled",
        "cashed",
        "worked",
        "played",
        "rushed",
        "scored",
        "cleared",
    }
)
_ADJECTIVE_ED = frozenset(
    {
        "unfinished",
        "unrestricted",
        "uncovered",
        "injured",
        "limited",
        "expected",
        "improved",
        "contained",
        "managed",
        "scripted",
        "simulated",
        "designated",
        "battered",
        "loaded",
        "thinned",
        "implied",
        "featured",
        "extended",
        "monitored",
        "collected",
        "allowed",
        "missed",
        "changed",
        "signed",
        "dropped",
        "closed",
        "identified",
        "cleared",
        "contained",
    }
)


def _finite_tokens(sentence: str) -> list[tuple[str, bool]]:
    """Whitespace tokens with wrapping punctuation stripped.

    Second item is True when the raw token was parenthetical — those are
    adjectives/asides, not finite verbs ("Patrick Mahomes (cleared)").
    """
    out: list[tuple[str, bool]] = []
    for raw in (sentence or "").split():
        parenthetical = raw.startswith("(") or raw.endswith(")")
        tok = raw.strip(".,;:!?\"“”()[]")
        if tok:
            out.append((tok, parenthetical))
    return out


def _is_quantifier_modifier(token: str) -> bool:
    low = (token or "").lower()
    if not low:
        return False
    if low in _QUANTIFIER_MODIFIERS:
        return True
    if low.isdigit():
        return True
    return False


def _is_title_case_token(token: str) -> bool:
    if not token or not token[0].isalpha():
        return False
    return token[0].isupper() and token != token.upper()


def _is_possessive_token(token: str) -> bool:
    low = (token or "").lower()
    return low.endswith("'s") or low.endswith("\u2019s")


def _quantifier_blocks_verb(tokens: list[str], idx: int) -> bool:
    """Rule B: reject a verb inside a quantifier/modifier-headed noun phrase."""
    if idx < 1:
        return True
    if _is_quantifier_modifier(tokens[idx - 1]):
        return True
    # "Ten minutes left." / "Two timeouts left.": number + noun + terminal participle.
    if (
        idx == len(tokens) - 1
        and len(tokens) >= 3
        and _is_quantifier_modifier(tokens[0])
    ):
        return True
    return False


def _is_unpunctuated_wh(sentence: str) -> bool:
    """True for wh-headed leftovers that lack terminal . / ? / !."""
    text = (sentence or "").strip()
    if not text or text[-1] in ".?!":
        return False
    first = text.split()[0].lower().strip("\"'“”‘’")
    return first in _WH_OPENERS


def _is_adverb_token(token: str) -> bool:
    low = (token or "").lower()
    if not low:
        return False
    if low in _ADVERBS:
        return True
    return len(low) > 3 and low.endswith("ly")


def _adverb_ed_is_attributive(tokens: list[str], idx: int, prev: str) -> bool:
    """True for leftover NPs like 'The newly drafted rookie.' / 'A heavily blitzed quarterback.'

    Determiner/quantifier + adverb + -ed is attributive. A Title-Case or pronoun
    subject before the adverb keeps a real finite verb ('Mahomes quickly adjusted coverage.').
    """
    if not _is_adverb_token(prev):
        return False
    if idx < 2:
        return True
    opener = tokens[idx - 2]
    if opener.lower() in _DETERMINERS or _is_quantifier_modifier(opener):
        return True
    if _is_title_case_token(opener) or opener.lower() in _SUBJECT_PRONOUNS:
        return False
    return True


def _left_is_finite(tokens: list[str], idx: int) -> bool:
    """'left' is a verb only with a verbal complement, not 'left tackle'."""
    # TERMINAL_LEFT: never a finite verb
    if idx >= len(tokens) - 1:
        return False
    nxt = tokens[idx + 1]
    if _is_title_case_token(nxt):
        return True
    return nxt.lower() in _LEFT_COMPLEMENT


def _regular_ed_is_finite(tokens: list[str], idx: int, tok: str) -> bool:
    """Drop adjective participles: det/prep + -ed, possessive-N + -ed, 2-word heading -ed."""
    if tok in _ADJECTIVE_ED:
        # Still a verb with a verbal complement ("Sneed forced a fumble." uses
        # forced, not this list; "Takeaways covered it." is covered.)
        nxt = tokens[idx + 1] if idx < len(tokens) - 1 else ""
        nxt_low = nxt.lower()
        verbal_follow = nxt_low in {
            "the",
            "a",
            "an",
            "it",
            "them",
            "him",
            "her",
            "his",
            "their",
            "for",
            "with",
            "from",
            "on",
            "in",
            "at",
            "by",
            "after",
            "before",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "one",
        }
        if not verbal_follow:
            return False
    prev = tokens[idx - 1]
    if _is_possessive_token(prev):
        return False
    if not prev[0].isalpha():
        return False
    if prev.lower().strip(",") in _ED_PREDECESSOR_BLOCK:
        return False
    if _adverb_ed_is_attributive(tokens, idx, prev):
        return False
    if idx == len(tokens) - 1:
        if len(tokens) <= 2 and tok not in _INTRANSITIVE_ED:
            return False
        if not _is_title_case_token(prev) and tok not in _INTRANSITIVE_ED:
            return False
    return True


def _present_s_has_subject(tokens: list[str], idx: int) -> bool:
    """Rule C extra: present -s needs a Title-Case or pronoun subject, not 'rhythm throws'."""
    prev = tokens[idx - 1]
    if prev.lower() in _SUBJECT_PRONOUNS:
        return True
    return _is_title_case_token(prev)


def _has_finite_verb(sentence: str) -> bool:
    """True when a lowercase finite verb sits at token index >= 1.

    Rule A: candidate is all-lowercase and not sentence-initial (a subject
    token precedes it). Title-Case names and heading leftovers fail this.
    Rule B: a quantifier/modifier before the candidate (or a number-headed
    noun phrase with a terminal participle) is an adjective/NP, not a verb.
    Rule C: present -s homographs also need a following complement and a
    real subject (Title-Case or pronoun), not a lowercase noun.
    Unpunctuated wh-headings (what/who/why/when/where/how/which with no
    terminal .?!) are not finite sentences; the historical `_ORPHAN_VERB`
    fallback still applies so this helper cannot add flags vs base (V7).
    Historical `_ORPHAN_VERB` hits still count so this helper cannot add
    flags relative to the pre-#499 IGNORECASE list (V7).
    """
    if _is_unpunctuated_wh(sentence):
        return bool(_ORPHAN_VERB.search(sentence))
    tagged = _finite_tokens(sentence)
    tokens = [tok for tok, _paren in tagged]
    paren = [paren for _tok, paren in tagged]
    for idx, tok in enumerate(tokens):
        if idx < 1:
            continue
        if paren[idx]:
            continue
        if not tok or tok != tok.lower():
            continue
        if not tok[0].isalpha():
            continue
        is_aux = bool(_FINITE_AUX.fullmatch(tok))
        is_neg = bool(_FINITE_NEGATED.fullmatch(tok))
        # QUANTIFIER_GUARD: all classes including aux/neg
        if _quantifier_blocks_verb(tokens, idx):
            continue
        if tok == "left":
            if _left_is_finite(tokens, idx):
                return True
            continue
        if tok == "took" and idx == len(tokens) - 1:
            continue
        if _FINITE_IRREGULAR_PAST.fullmatch(tok):
            return True
        if _FINITE_REGULAR_ED.fullmatch(tok) and _regular_ed_is_finite(
            tokens, idx, tok
        ):
            return True
        if is_aux or is_neg:
            return True
        # Rule C: present -s must be non-final with a real subject.
        nxt_low = tokens[idx + 1].lower() if idx < len(tokens) - 1 else ""
        if nxt_low in {"and", "or", "but"}:
            continue
        if (
            idx < len(tokens) - 1
            and _FINITE_PRESENT_S.fullmatch(tok)
            and _present_s_has_subject(tokens, idx)
        ):
            return True
    return bool(_ORPHAN_VERB.search(sentence))


_CLOCK_SNIPPET = re.compile(r"^\d{1,2}:\d{2}$")
# Historical salvage cap. Drop-pass publish is gated by leftover errors
# and OFFLINE_WORD_FLOOR, not by how many sentences were removed.
MAX_REPAIR_DROPS = 2
_MAX_REPAIR_DROPS = MAX_REPAIR_DROPS
# Hold automerge (label, no merge, no deploy) when salvage is this noisy
# or the edition is shorter than the in-season desk norm.
# A8/A10: ceiling 8. Nine drops is the N+1 hold. Body drops at or under
# the ceiling ship when the remainder is clean (K3 relaxed).
HOLD_REPAIR_DROPS = 8
PUBLISH_WORD_FLOOR = config.PUBLISH_WORD_FLOOR
# Desk sections Retry 2/2 (run 49954160523) dropped. L3/L4 presence + expansion.
REQUIRED_DESK_SECTIONS = (
    "matchups",
    "spotlight",
    "strategies",
    "debates",
    "coaching",
    "personnel",
    "sources",
    "injuries",
)
# L2 retry restatement also names gamePlan and xsandos.
RETRY_DESK_SECTIONS = REQUIRED_DESK_SECTIONS[:-1] + ("gamePlan", "xsandos")
# A12: 85% of 3900. Applies only to drop-reduced editions whose
# dangling-reference check and C1-C4 leftovers are clean.
DROP_REDUCED_WORD_FLOOR = 3315
DROPS_ISSUE_LABEL = config.DROPS_ISSUE_LABEL
DROPS_ISSUE_TITLE_PREFIX = config.DROPS_ISSUE_TITLE_PREFIX
# J1: hold-only sentinels are flagged by code, not by matching their text.
HOLD_ONLY_SALVAGE_NOISY = "SALVAGE_NOISY"
HOLD_ONLY_SALVAGE_WOULD_DROP = "SALVAGE_WOULD_DROP"
HOLD_ONLY_SALVAGE_EMPTIED = "SALVAGE_EMPTIED"
HOLD_ONLY_SENTINEL_TEXT = {
    HOLD_ONLY_SALVAGE_NOISY: "salvage dropped enough to hold automerge",
    HOLD_ONLY_SALVAGE_WOULD_DROP: (
        "salvage would have dropped too much; holding for human QA"
    ),
    HOLD_ONLY_SALVAGE_EMPTIED: (
        "salvage emptied required copy; holding for human QA"
    ),
}
# Safety net: a Review edition never automerges. Flip to False after a
# human has cleared Monday post-game QA and the checker is trusted again.
REVIEW_REQUIRES_HUMAN = True

# Qualified counts are not whole-game totals. Compare against the window
# when quarter data can compute it; otherwise skip.
_WINDOW_FOLD_ZWSP = "\u200b"
_WINDOW_FOLD_EM_DASH = "\u2014"
_WINDOW_FOLD_MINUS = "\u2212"
_WINDOW_FOLD_SOFT_HYPHEN = "\u00ad"


def _fold_window_text(text: str) -> str:
    """Map copy-paste dashes and ZWSP onto ASCII so window phrases still bind."""
    if not text:
        return text
    text = text.replace(_WINDOW_FOLD_ZWSP, "")
    text = text.replace(_WINDOW_FOLD_SOFT_HYPHEN, "")
    text = text.replace(_WINDOW_FOLD_EM_DASH, "-")
    text = text.replace(_WINDOW_FOLD_MINUS, "-")
    return text


_COUNT_SCOPE = re.compile(
    r"\b("
    r"early|opening|late|"
    r"first[- ]half|"
    r"(?<!non-)(?<!un-)second[- ]half|"
    r"after\s+halftime|"
    r"after\s+the\s+half|"
    r"after\s+the\s+break|"
    r"after\s+a\s+\d{1,2}\s*[–-]\s*\d{1,2}\s+halftime|"
    r"since\s+halftime|"
    r"since\s+the\s+half|"
    r"since\s+the\s+break|"
    r"following\s+halftime|"
    r"following\s+the\s+half|"
    r"following\s+the\s+break|"
    r"following\s+a\s+\d{1,2}\s*[–-]\s*\d{1,2}\s+halftime|"
    r"turned\s+a\s+\d{1,2}\s*[–-]\s*\d{1,2}\s+halftime|"
    r"flipped\s+a\s+game\s+that\s+was\s+\d{1,2}\s*[–-]\s*\d{1,2}|"
    r"(?:in\s+the\s+)?(?:first|second|third|(?<!non-)(?<!un-)fourth|opening|final)\s+quarter|"
    r"q\s*[1-4](?!\s+\d{1,2}:\d{2})|"
    r"in\s+the\s+game|all\s+game|on\s+the\s+day|overall|\btotal\b"
    r")\b",
    re.IGNORECASE,
)
_WHOLE_GAME_SCOPES = frozenset(
    {"in the game", "all game", "on the day", "overall", "total"}
)
_SCOPE_QUARTERS = {
    "early": frozenset({1, 2}),
    "opening": frozenset({1, 2}),
    "late": frozenset({3, 4}),
    "first-half": frozenset({1, 2}),
    "first half": frozenset({1, 2}),
    "second-half": frozenset({3, 4}),
    "second half": frozenset({3, 4}),
    "after halftime": frozenset({3, 4}),
    "after the half": frozenset({3, 4}),
    "after the break": frozenset({3, 4}),
    "since halftime": frozenset({3, 4}),
    "since the half": frozenset({3, 4}),
    "since the break": frozenset({3, 4}),
    "first quarter": frozenset({1}),
    "opening quarter": frozenset({1}),
    "second quarter": frozenset({2}),
    "third quarter": frozenset({3}),
    "fourth quarter": frozenset({4}),
    "final quarter": frozenset({4}),
    "q1": frozenset({1}),
    "q2": frozenset({2}),
    "q3": frozenset({3}),
    "q4": frozenset({4}),
}

_AFTER_FOLLOWING = re.compile(
    r"\b(?P<rel>after|following)\s+(?:the\s+)?",
    re.IGNORECASE,
)
# "24-13 lead after the Q3 1:38 touchdown" is a score-after, not play A after B.
# Right-span grammar the play-order skip exempts; validator uses the same class.
_CLOCKED_SCORE_AFTER = re.compile(
    r"^(?:the\s+)?Q(\d)\s+(\d{1,2}:\d{2})\s+"
    r"(?:touchdown|field goal|\bTD\b)",
    re.IGNORECASE,
)
_SPAN_SCORE = re.compile(
    r"\b(?P<a>\d{1,2})\s*[–-]\s*(?P<b>\d{1,2})\b",
)
_SCORE_BECAME = re.compile(
    r"\bbecame\s+(?P<c>\d{1,2})\s*[–-]\s*(?P<d>\d{1,2})\b",
    re.IGNORECASE,
)
_SEQUENCE_SCORE = re.compile(
    r"(?:from the (\d+)\b|(\d+)[-\s]yard(?:s)?\s+(?:TD|touchdown|field goal)\b"
    r"|(\d{1,2})\s*[–-]\s*(\d{1,2}))",
    re.IGNORECASE,
)
_SEQUENCE_TURNOVER = re.compile(
    r"\b(interception|int|fumble|missed(?:\s+\d+[-\s]yard(?:er)?)?|"
    r"turnover on downs)\b",
    re.IGNORECASE,
)
_SEQUENCE_NAME = re.compile(r"[A-Za-z][A-Za-z''-]{3,}")
_SEQUENCE_STOP = frozenset(
    {
        "after",
        "following",
        "that",
        "this",
        "with",
        "from",
        "made",
        "make",
        "then",
        "when",
        "into",
        "touchdown",
        "field",
        "goal",
        "interception",
        "fumble",
        "missed",
        "yard",
        "yards",
        "score",
        "scoring",
        "play",
        "game",
        "quarter",
        "half",
        "first",
        "second",
        "third",
        "fourth",
        "kansas",
        "city",
        "miami",
        "dolphins",
        "chiefs",
        "football",
        "the",
        "and",
        "for",
    }
)

_REQUIRED_COPY_KEYS = ("headline", "dek", "theEdge")
_PROTECTED_KEYS = frozenset(
    {
        "score",
        "result",
        "opponent",
        "label",
        "id",
        "at",
        "tv",
        "generatedAt",
        "updatedAt",
        "slug",
        "generator",
        "edition",
        "record",
        "title",
        "topic",
        "unit",
        "segment",
    }
)


class FactCheckError(RuntimeError):
    """Raised when the review still disagrees with ESPN after one retry."""


def review_text(narrative: dict | None) -> str:
    """Flatten lastGameReview prose for regex checks."""
    review = (narrative or {}).get("lastGameReview") or {}
    if not isinstance(review, dict):
        return ""
    parts: list[str] = []
    for key in ("lede", "score", "label", "opponent"):
        val = review.get(key)
        if val:
            parts.append(str(val))
    for para in review.get("analysis") or []:
        if isinstance(para, dict):
            parts.append(str(para.get("body") or ""))
        elif para:
            parts.append(str(para))
    for take in review.get("takeaways") or []:
        if isinstance(take, dict):
            parts.append(str(take.get("title") or ""))
            parts.append(str(take.get("body") or ""))
        elif take:
            parts.append(str(take))
    for key in ("whatWorked", "whatDidnt"):
        for item in review.get(key) or []:
            if item:
                parts.append(str(item))
    return "\n".join(p for p in parts if p)


def _walk_prose(value, parts: list[str]) -> None:
    if value is None or isinstance(value, (int, float, bool)):
        return
    if isinstance(value, str):
        if value.strip():
            parts.append(value)
        return
    if isinstance(value, dict):
        for item in value.values():
            _walk_prose(item, parts)
        return
    if isinstance(value, list):
        for item in value:
            _walk_prose(item, parts)


def _edition_fields(narrative: dict | None) -> list[str]:
    """Each walked prose string, unjoined.

    ``edition_text`` joins these with newlines for archive quotes. Down-
    and-distance must run per field so a Cover-2 situation does not bind
    a previous card's player or the next why, while a newline *inside*
    one lede still stays one claim.
    """
    parts: list[str] = []
    payload = narrative or {}
    for key in _EDITION_KEYS:
        _walk_prose(payload.get(key), parts)
    return [p for p in parts if p]


def edition_text(narrative: dict | None) -> str:
    """Flatten every generated section the writer can put a score into."""
    return "\n".join(_edition_fields(narrative))


def prose_text(narrative: dict | None) -> str:
    """Review and narrative prose only — not X's & O's card fields."""
    payload = narrative or {}
    parts: list[str] = []
    for key in _PROSE_KEYS:
        _walk_prose(payload.get(key), parts)
    return "\n".join(p for p in parts if p)


def _play_team(play: dict) -> str:
    return (play.get("team") or "").strip().upper()


def _play_kind(play: dict) -> str:
    typ = (play.get("type") or "").strip().lower()
    if typ in _FG_TYPES or typ == "fg":
        return "fg"
    if typ in _TD_TYPES or "touchdown" in typ or typ == "td":
        return "td"
    return ""


def _play_yards(play: dict):
    value = play.get("yards")
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


_WEAK_ALIAS_TOKENS = frozenset(
    {
        "bay",
        "new",
        "los",
        "las",
        "angeles",
        "york",
        "green",
        "tampa",
        "kansas",
        "city",
        "saint",
        "st",
        "the",
        "at",
    }
)
# Shared cities stay empty unless the recap opponent is one of the two clubs.
_AMBIGUOUS_CITY_SHORT = {
    "la": ("LAC", "LAR"),
    "ny": ("NYJ", "NYG"),
}
_UNIQUE_SHORT_ALIASES = {
    "tampa": "TB",
    "bucs": "TB",
    "fins": "MIA",
    "indy": "IND",
}


def _put_alias(
    aliases: dict[str, str],
    key: str,
    team: str,
    *,
    protected: set[str],
    mode: str,
) -> None:
    token = " ".join((key or "").lower().split())
    if not token or token in _WEAK_ALIAS_TOKENS:
        return
    if len(token) < 3 and token.upper() not in _NFL_ABBR:
        return
    if mode == "trusted":
        aliases[token] = team
        protected.add(token)
        return
    if token in protected:
        return
    prev = aliases.get(token)
    if prev is None:
        aliases[token] = team
        return
    if prev != team:
        aliases[token] = ""


def _add_opponent_aliases(
    aliases: dict[str, str],
    name: str,
    abbr: str,
    *,
    protected: set[str] | None = None,
    mode: str = "trusted",
) -> None:
    tokens = [
        token
        for token in re.findall(r"[A-Za-z]+", name or "")
        if token.lower() not in {"the", "at"}
    ]
    team = abbr or (tokens[-1][:3].upper() if tokens else "")
    if not team:
        return
    hold = protected if protected is not None else set()
    if abbr:
        _put_alias(aliases, abbr, team, protected=hold, mode=mode)
    if tokens:
        _put_alias(aliases, tokens[-1], team, protected=hold, mode=mode)
    if name and len(tokens) >= 2:
        _put_alias(aliases, name, team, protected=hold, mode=mode)
        _put_alias(aliases, " ".join(tokens[:-1]), team, protected=hold, mode=mode)
    if tokens and tokens[0].lower() not in _WEAK_ALIAS_TOKENS:
        if len(tokens) <= 2:
            _put_alias(aliases, tokens[0], team, protected=hold, mode=mode)
    if team == "LV":
        _put_alias(aliases, "vegas", team, protected=hold, mode=mode)
        _put_alias(aliases, "raiders", team, protected=hold, mode=mode)
        _put_alias(aliases, "las vegas", team, protected=hold, mode=mode)
    if team == "TB":
        aliases["bucs"] = team
        aliases["tampa"] = team
        hold.add("bucs")
        hold.add("tampa")
    if team == "MIA":
        aliases["fins"] = team
        hold.add("fins")
    if team == "SF":
        _put_alias(aliases, "49ers", team, protected=hold, mode=mode)
        _put_alias(aliases, "niners", team, protected=hold, mode=mode)
        _put_alias(aliases, "san francisco", team, protected=hold, mode=mode)
        _put_alias(aliases, "francisco", team, protected=hold, mode=mode)


def _team_aliases(
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> dict[str, str]:
    aliases = {
        "kc": "KC",
        "chiefs": "KC",
        "kansas city": "KC",
    }
    protected = set(aliases)
    opp = ((recap or {}).get("oppAbbr") or "").strip().upper()
    if opp:
        _put_alias(aliases, opp, opp, protected=protected, mode="trusted")
    _add_opponent_aliases(
        aliases,
        ((last_game or {}).get("opponent") or "").strip(),
        opp,
        protected=protected,
        mode="trusted",
    )
    short = ((last_game or {}).get("opponentShort") or "").strip()
    if short and opp:
        _put_alias(aliases, short, opp, protected=protected, mode="trusted")
    prior = (recap or {}).get("prior") or {}
    prior_abbr = (prior.get("oppAbbr") or "").strip().upper()
    _add_opponent_aliases(
        aliases,
        (prior.get("opponent") or "").strip(),
        prior_abbr,
        protected=protected,
        mode="trusted",
    )
    for game in schedule or []:
        if not isinstance(game, dict):
            continue
        abbr = (game.get("opponentAbbr") or "").strip().upper()
        if not abbr or abbr == "KC":
            continue
        _add_opponent_aliases(
            aliases,
            game.get("opponent") or "",
            abbr,
            protected=protected,
            mode="schedule",
        )
        nick = (game.get("opponentShort") or "").strip()
        if nick:
            _put_alias(aliases, nick, abbr, protected=protected, mode="schedule")
    _add_short_aliases(aliases, last_game, recap)
    return aliases


def _add_short_aliases(
    aliases: dict[str, str],
    last_game: dict | None,
    recap: dict | None,
) -> None:
    """LA/NY are recap-only; Tampa/Bucs/Fins are unique nicknames."""
    recap_teams = _recap_box_teams(last_game, recap)
    for key, options in _AMBIGUOUS_CITY_SHORT.items():
        hits = [abbr for abbr in options if abbr in recap_teams]
        aliases[key] = hits[0] if len(hits) == 1 else ""
    for key, team in _UNIQUE_SHORT_ALIASES.items():
        if aliases.get(key) in {"", None}:
            aliases[key] = team


def _city_and_nick_labels(name: str, abbr: str = "", short: str = "") -> set[str]:
    """Full city ('los angeles') and nickname, never bay/york/angeles alone."""
    labels = set()
    token = (abbr or "").strip().lower()
    if token:
        labels.add(token)
    nick = (short or "").strip().lower()
    if nick and nick not in _WEAK_ALIAS_TOKENS:
        labels.add(nick)
    words = [
        part
        for part in re.findall(r"[A-Za-z]+", name or "")
        if part.lower() not in {"the", "at"}
    ]
    if len(words) >= 2:
        city = " ".join(words[:-1]).lower()
        if city not in _WEAK_ALIAS_TOKENS:
            labels.add(city)
    for word in words:
        low = word.lower()
        if low not in _WEAK_ALIAS_TOKENS and len(low) >= 3:
            labels.add(low)
    if (abbr or "").strip().upper() == "LV" or "vegas" in " ".join(words).lower():
        labels.add("vegas")
    token = (abbr or "").strip().upper()
    if token in {"LAC", "LAR"}:
        labels.add("la")
    if token in {"NYJ", "NYG"}:
        labels.add("ny")
    if token == "TB":
        labels.add("tampa")
        labels.add("bucs")
    if token == "MIA":
        labels.add("fins")
    if token == "IND":
        labels.add("indy")
    return labels


def _prior_game_labels(recap: dict | None) -> set[str]:
    prior = (recap or {}).get("prior") or {}
    return _city_and_nick_labels(
        prior.get("opponent") or "",
        prior.get("oppAbbr") or "",
    )


def _older_game_labels(recap: dict | None) -> set[str]:
    older = (recap or {}).get("older") or {}
    return _city_and_nick_labels(
        older.get("opponent") or "",
        older.get("oppAbbr") or "",
    )


def _last_game_labels(last_game: dict | None, recap: dict | None) -> set[str]:
    return _city_and_nick_labels(
        (last_game or {}).get("opponent") or "",
        ((recap or {}).get("oppAbbr") or (last_game or {}).get("opponentAbbr") or ""),
        (last_game or {}).get("opponentShort") or "",
    )


_KC_SCOPE = frozenset({"kc", "chiefs", "kansas"})
# City names that are not in _FOREIGN_TEAMS nicknames. Used when the
# schedule is not attached so a Denver-week claim is not the Miami box.
_OTHER_CITY_LABELS = frozenset({"denver"})


def _scope_label_map(
    recap: dict | None, last_game: dict | None, schedule=None
) -> list[tuple[str, str]]:
    """Longest-first (label, last|prior|other) opponent names on the slate."""
    assigned: dict[str, str] = {}
    for lab in _last_game_labels(last_game, recap):
        assigned[lab] = "last"
    for lab in _prior_game_labels(recap):
        assigned.setdefault(lab, "prior")
    for lab in _older_game_labels(recap):
        assigned.setdefault(lab, "older")
    for lab in ("prior-week", "prior week", "prior game"):
        assigned.setdefault(lab, "prior")
    known = set(assigned) | _KC_SCOPE

    def _add(label: str, scope: str) -> None:
        token = " ".join((label or "").lower().split())
        if len(token) < 3 or token in _WEAK_ALIAS_TOKENS:
            return
        prev = assigned.get(token)
        if prev in {"last", "prior", "older"}:
            return
        if prev and scope == "other":
            return
        assigned[token] = scope
        known.add(token)

    last_week = (last_game or {}).get("week")
    if last_week not in (None, ""):
        assigned[f"week {last_week}"] = "last"
        known.add(f"week {last_week}")
    prior_week = ((recap or {}).get("prior") or {}).get("week")
    if prior_week not in (None, ""):
        assigned.setdefault(f"week {prior_week}", "prior")
        known.add(f"week {prior_week}")
    older_week = ((recap or {}).get("older") or {}).get("week")
    if older_week not in (None, ""):
        assigned.setdefault(f"week {older_week}", "older")
        known.add(f"week {older_week}")
    last_id = str((last_game or {}).get("id") or (recap or {}).get("eventId") or "")
    prior_id = str(((recap or {}).get("prior") or {}).get("eventId") or "")
    older_id = str(((recap or {}).get("older") or {}).get("eventId") or "")
    for game in schedule or []:
        if not isinstance(game, dict):
            continue
        gid = str(game.get("id") or "")
        if gid and gid == last_id:
            scope = "last"
        elif gid and gid == prior_id:
            scope = "prior"
        elif gid and gid == older_id:
            scope = "older"
        else:
            scope = "other"
        for lab in _city_and_nick_labels(
            game.get("opponent") or "",
            game.get("opponentAbbr") or "",
            game.get("opponentShort") or "",
        ):
            _add(lab, scope)
        week = game.get("week")
        if week not in (None, ""):
            _add(f"week {week}", scope)
    last_abbr = (
        (
            (recap or {}).get("oppAbbr")
            or (last_game or {}).get("opponentAbbr")
            or ""
        )
        .strip()
        .upper()
    )
    prior_abbr = (
        ((recap or {}).get("prior") or {}).get("oppAbbr") or ""
    ).strip().upper()
    older_abbr = (
        ((recap or {}).get("older") or {}).get("oppAbbr") or ""
    ).strip().upper()
    if last_abbr == "DEN" or str(last_week) == "1":
        assigned["opener"] = "last"
    elif prior_abbr == "DEN" or str(prior_week) == "1":
        assigned["opener"] = "prior"
    elif older_abbr == "DEN" or str(older_week) == "1":
        assigned["opener"] = "older"
    else:
        assigned["opener"] = "other"
    for lab in _OTHER_CITY_LABELS:
        _add(lab, "other")
    for lab in _FOREIGN_TEAMS:
        _add(lab, "other")
    return sorted(assigned.items(), key=lambda item: len(item[0]), reverse=True)


def _claim_game_scope(
    text: str,
    claim_at: int,
    recap: dict | None,
    last_game: dict | None,
    schedule=None,
) -> str:
    """Which box owns this claim: last, prior, other, or '' (default last).

    Nearest opponent / week label to the left wins so a Chiefs subject
    after 'Against Indianapolis' still uses the Indianapolis box, and a
    Denver-week number is never checked against last week's Miami box.
    Labels after the claim still count so '33:00 against Indianapolis'
    binds to the prior game.
    """
    sent_start, sent_end = _sentence_span(text, claim_at)
    sentence = text[sent_start:sent_end]
    against = re.search(
        r"\blast week against\s+"
        r"((?:the\s+)?[A-Za-z][A-Za-z .’-]+)"
        r"|\bagainst\s+((?:the\s+)?[A-Za-z][A-Za-z .’-]+)\s+last week\b",
        sentence,
        re.I,
    )
    if against:
        named = " ".join((against.group(1) or against.group(2) or "").lower().split())
        for lab, scope in _scope_label_map(recap, last_game, schedule):
            if named == lab or named.endswith(lab) or lab.endswith(named):
                return scope if scope in {"last", "prior"} else "other"
            if re.search(_alias_pattern(lab), named, re.I):
                return scope if scope in {"last", "prior"} else "other"
    left_origin = sent_start
    left = text[left_origin:claim_at]
    after = text[claim_at : min(sent_end, claim_at + 56)]
    stop = re.search(r"[.;\n]|,\s+[A-Z]", after)
    if stop:
        after = after[: stop.start()]
    right = after
    hits: list[tuple[int, int, int, str, int]] = []
    for lab, scope in _scope_label_map(recap, last_game, schedule):
        for hit in re.finditer(_alias_pattern(lab), left, re.IGNORECASE):
            abs_start = left_origin + hit.start()
            hits.append(
                (
                    abs_start,
                    left_origin + hit.end(),
                    claim_at - abs_start,
                    scope,
                    len(lab),
                )
            )
        for hit in re.finditer(_alias_pattern(lab), right, re.IGNORECASE):
            if hit.start() == 0:
                continue
            abs_start = claim_at + hit.start()
            hits.append(
                (
                    abs_start,
                    claim_at + hit.end(),
                    hit.start(),
                    scope,
                    len(lab),
                )
            )
    kept: list[tuple[int, int, int, str, int]] = []
    for item in sorted(hits, key=lambda row: row[4], reverse=True):
        start, end, _dist, _scope, _length = item
        if any(k_start <= start and end <= k_end for k_start, k_end, *_ in kept):
            continue
        kept.append(item)
    if not kept:
        return ""
    left_hits = []
    for row in kept:
        if row[0] >= claim_at:
            continue
        snippet = text[row[0] : row[1]]
        if re.search(r"week\s+\d+|opener", snippet, re.I) and (
            claim_at - row[1]
        ) > 56:
            continue
        left_hits.append(row)
    right_hits = [row for row in kept if row[0] >= claim_at]
    tail = text[claim_at : min(len(text), claim_at + 56)]
    right_ok = bool(
        re.search(
            r"(?:against|versus|over the|\bin\s+week\s+\d+|\bopener\b|"
            r"\bin the\s+\w+\s+game\b)\b",
            tail,
            re.I,
        )
    )
    if left_hits and right_hits and right_ok:
        pool = left_hits + right_hits
    elif left_hits:
        pool = left_hits
    elif right_ok and right_hits:
        pool = right_hits
    else:
        return ""
    return min(pool, key=lambda row: row[2])[3]


def _bound_claim_scope(
    text: str,
    claim_at: int,
    recap: dict | None,
    last_game: dict | None,
    schedule=None,
) -> str:
    """Scope from an opponent/week label. Weak tokens like 'opener' do not bind.

    'won by 14 in Miami' puts the opponent after the verb, so the nearest-
    left rule returns ''. The Miami/Colts/Week-N token still owns the claim.
    'was the opener' is the opening score of this tape, not Week 1.
    """
    weak = {"opener", "prior-week", "prior week", "prior game"}
    sent_start, _sent_end = _sentence_span(text, claim_at)
    sentence = _sentence_at(text, claim_at)
    line_start = text.rfind("\n", 0, claim_at) + 1
    line_end = text.find("\n", claim_at)
    if line_end < 0:
        line_end = len(text)
    line = text[line_start:line_end]
    # List cards concatenate without periods; keep labels on this line.
    if len(sentence) <= 240:
        window, origin = sentence, sent_start
    else:
        window, origin = line, line_start
    rel = max(0, min(len(window), claim_at - origin))
    scope = _claim_game_scope(window, rel, recap, last_game, schedule)
    hits: list[tuple[int, str]] = []
    for lab, named in _scope_label_map(recap, last_game, schedule):
        if lab in weak or len(lab) < 3:
            continue
        if re.search(_alias_pattern(lab), window, re.I):
            hits.append((len(lab), named))
    if hits:
        labeled = max(hits, key=lambda row: row[0])[1]
        if scope in {"", "other"}:
            return labeled
        return scope
    if scope == "other":
        return ""
    return scope


def _nearest_team_code(
    span: str, aliases: dict[str, str], *, from_right: bool = True
) -> str:
    """Nearest team mention in span. KC wins over an opponent when both sit."""
    hits = _alias_hits(span, aliases)
    if not hits:
        return ""
    pick = max(hits, key=lambda row: row[1]) if from_right else min(hits, key=lambda row: row[0])
    return pick[2]


def _other_club_contest(
    text: str,
    match: re.Match,
    recap: dict | None,
    last_game: dict | None,
    schedule=None,
) -> bool:
    """True when beat/won/got-past names two non-KC clubs.

    'The Raiders beat Denver by 7' and 'Las Vegas got past the Broncos
    20-13' are other-team results, even when one club is this week's
    opponent. 'Kansas City won by 14 in Miami' is a Chiefs game.
    """
    sentence = _sentence_at(text, match.start())
    aliases = _team_aliases(last_game, recap, schedule)
    snippet = match.group(0)
    object_team = _nearest_team_code(snippet, aliases, from_right=False)
    before = sentence[: max(0, match.start() - _sentence_span(text, match.start())[0])]
    if snippet in sentence:
        before = sentence[: sentence.find(snippet)]
    subject_team = _nearest_team_code(before, aliases, from_right=True)
    if subject_team and object_team and subject_team != "KC" and object_team != "KC":
        return True
    if object_team and object_team != "KC" and subject_team != "KC":
        # 'which beat the Broncos' — subject is a relative pointing at a club.
        if re.search(r"\b(?:which|who|they|that)\b\s*$", before, re.I):
            return True
    return False


def _scoped_recap(recap: dict | None, scope: str) -> dict | None:
    if scope == "prior":
        return ((recap or {}).get("prior") or None)
    if scope == "older":
        return ((recap or {}).get("older") or None)
    if scope == "other":
        return None
    return recap


def _known_recap_weeks(
    recap: dict | None, last_game: dict | None, schedule=None
) -> set[str]:
    weeks: set[str] = set()
    for raw in (
        (last_game or {}).get("week"),
        ((recap or {}).get("prior") or {}).get("week"),
        ((recap or {}).get("older") or {}).get("week"),
    ):
        if raw not in (None, ""):
            weeks.add(str(raw))
    last_id = str(
        (last_game or {}).get("id") or (recap or {}).get("eventId") or ""
    )
    prior_id = str(((recap or {}).get("prior") or {}).get("eventId") or "")
    older_id = str(((recap or {}).get("older") or {}).get("eventId") or "")
    for game in schedule or []:
        gid = str(game.get("id") or "")
        week = game.get("week")
        if week in (None, "") or not gid:
            continue
        if gid in {last_id, prior_id, older_id}:
            weeks.add(str(week))
    return weeks


def _unbound_week_or_venue(
    text: str,
    claim_at: int,
    recap: dict | None,
    last_game: dict | None,
    schedule=None,
) -> bool:
    """True when the sentence names a week or venue we have no box for."""
    start, end = _stat_clause_span(text, claim_at)
    sent_start, sent_end = _sentence_span(text, claim_at)
    clause = text[max(sent_start, start) : min(end, sent_end)]
    known = _known_recap_weeks(recap, last_game, schedule)
    for hit in re.finditer(r"\bweek\s+(\d+)\b", clause, re.I):
        if hit.group(1) not in known:
            return True
    last_labels = _last_game_labels(last_game, recap)
    if re.search(r"\ballegiant\b", clause, re.I) and not (
        {"vegas", "raiders"} & last_labels
    ):
        return True
    return False


def _ground_subject(raw: str, aliases: dict[str, str]) -> str:
    """Team token for a same-line 'Name 88 on the ground' match.

    Heading leftovers ('Miami run game 88') do not bind. Extra words
    before the team ('leaves Miami is 88') do not bind. A trailing
    copula ('Indianapolis was 117') is stripped so the team still binds.
    """
    words = re.findall(r"[A-Za-z][A-Za-z'’-]*", raw or "")
    while words and words[-1].lower() in _GROUND_COPULA:
        words.pop()
    if not words or any(word.lower() in _GROUND_COPULA for word in words):
        return ""

    def _extras(before: list[str]) -> bool:
        return any(word.lower() != "the" for word in before)

    last = words[-1]
    if _alias_team(last, aliases):
        if _extras(words[:-1]):
            return ""
        return last
    if len(words) >= 2:
        pair = " ".join(words[-2:]).lower()
        if pair in aliases:
            if _extras(words[:-2]):
                return ""
            return " ".join(words[-2:])
    return ""


def _player_teams(recap: dict | None) -> dict[str, str]:
    """Last-name / full-name → team from scorers, then box usage.

    Scoring-play ``player`` is often empty on production recaps. Touches
    and passing rows still name Walker as KC, so a 15-yard Raiders TD
    cannot satisfy 'Walker bulled in from the 15'.
    """
    out: dict[str, str] = {}
    payload = recap or {}

    def _add(player: str, team: str) -> None:
        team = (team or "").strip().upper()
        player = (player or "").strip()
        if team == "OPP":
            team = (payload.get("oppAbbr") or "").strip().upper()
        if not team or team == "OPP" or not player:
            return
        out.setdefault(player.lower(), team)
        full = _player_full_key(player)
        last = _player_last(player)
        if full:
            out.setdefault(full, team)
        if last:
            # Unique last only: colliding lasts stay full-key-only.
            existing = out.get(last)
            if existing is None:
                out[last] = team
            elif existing != team:
                out.pop(last, None)

    for play in payload.get("scoringPlays") or []:
        if isinstance(play, dict):
            _add(play.get("player") or "", _play_team(play))
    for row in (
        list(payload.get("touches") or [])
        + list(payload.get("passing") or [])
        + list(payload.get("leaders") or [])
    ):
        if isinstance(row, dict):
            _add(row.get("player") or "", row.get("team") or "")
    return out


_YARD_LINE_TEAM = re.compile(
    r"\b(?:the\s+)?(?:kc|chiefs|kansas city|mia|miami|dolphins)\s+\d{1,2}\b",
    re.IGNORECASE,
)


def _is_decimal_dot(text: str, pos: int) -> bool:
    """True for the period in '61.1', not a sentence end."""
    if pos <= 0 or pos >= len(text) - 1 or text[pos] != ".":
        return False
    return text[pos - 1].isdigit() and text[pos + 1].isdigit()


def _is_clock_colon(text: str, pos: int) -> bool:
    """True for the colon in '34:21', not a clause break."""
    if pos <= 0 or pos >= len(text) - 1 or text[pos] != ":":
        return False
    return text[pos - 1].isdigit() and text[pos + 1].isdigit()


_WIN_AGAINST_LEAD = re.compile(
    r"\b(?:win|won|loss|lost|victory|beat|defeated)\s+$",
    re.IGNORECASE,
)


def _is_win_against(text: str, pos: int) -> bool:
    """True for 'win against Las Vegas built on …', not a second-box pivot."""
    if pos <= 0:
        return False
    return bool(_WIN_AGAINST_LEAD.search((text or "")[max(0, pos - 32) : pos]))


def _stat_clause_span(text: str, index: int) -> tuple[int, int]:
    """Clause holding this index, split on sentence/comparison pivots only."""
    start, end = 0, len(text or "")
    for hit in _STAT_CLAUSE_BREAK.finditer(text or ""):
        token = hit.group(0)
        if token == "." and (
            _is_initial_dot(text, hit.start()) or _is_decimal_dot(text, hit.start())
        ):
            continue
        if token == ":" and _is_clock_colon(text, hit.start()):
            continue
        if token.lower() == "against" and _is_win_against(text, hit.start()):
            continue
        if hit.end() <= index:
            start = hit.end()
        elif hit.start() >= index:
            end = hit.start()
            break
    return start, end


def _subject_clause(text: str, start: int) -> str:
    """Prose from the start of this clause up to the claim — the subject side.

    Scoring claims still split on list commas so 'Miami answered with a
    3-yard touchdown, went back up on a 5-yard touchdown' does not keep
    Miami as the subject of the second score. Box-stat checks use
    `_stat_clause_span` instead, which keeps 'nine drives, 18 first downs'
    on one subject.
    """
    clause_start = 0
    for hit in _CLAUSE_BREAK.finditer(text[:start]):
        clause_start = hit.end()
    return _YARD_LINE_TEAM.sub(" ", text[clause_start:start])


def _alias_pattern(name: str) -> str:
    """Word pattern. LA/NY also match L.A. / N.Y."""
    compact = re.sub(r"[.\s]", "", (name or "").lower())
    if compact in _AMBIGUOUS_CITY_SHORT:
        first, last = compact
        return rf"(?<![A-Za-z]){first}\.?\s*{last}\.?(?![A-Za-z])"
    return rf"\b{re.escape(name)}\b"


def _alias_hits(span: str, names: dict[str, str]) -> list[tuple[int, int, str]]:
    """Mentions in span. A multi-word city wins over a weak last-word suffix."""
    hits: list[tuple[int, int, str]] = []
    for name in sorted(names, key=len, reverse=True):
        team = names.get(name) or ""
        if len(name) < 2 or not team:
            continue
        for hit in re.finditer(_alias_pattern(name), span or "", re.IGNORECASE):
            if any(
                start <= hit.start() and hit.end() <= end
                for start, end, _team in hits
            ):
                continue
            hits.append((hit.start(), hit.end(), team))
    return hits


def _last_name_pos(span: str, names: dict[str, str]) -> tuple[int, str]:
    """Rightmost listed name in span and its start index, or (-1, '')."""
    best = ""
    best_pos = -1
    for start, _end, team in _alias_hits(span, names):
        if start >= best_pos:
            best_pos = start
            best = team
    return best_pos, best


def _last_name_in(span: str, names: dict[str, str]) -> str:
    return _last_name_pos(span, names)[1]


def _bound_team(
    text: str,
    start: int,
    end: int,
    aliases: dict[str, str],
    player_teams: dict[str, str],
) -> str:
    """Bind a scoring claim to the nearest subject before it, not any team in the sentence.

    'Kelce's 11-yard touchdown answered Miami' is KC. A team named after
    the claim (the opponent being answered) does not win.
    """
    del end  # subject is always before the claim
    subject = _subject_clause(text, start)
    player = _last_name_in(subject, player_teams)
    if player:
        return player
    return _last_name_in(_LOCATION_TEAM.sub(" ", subject), aliases)


def _player_aliases(recap: dict | None) -> dict[str, str]:
    """Full-name and last-name aliases for ESPN box players."""
    payload = recap or {}
    rows = (
        list(payload.get("touches") or [])
        + list(payload.get("passing") or [])
        + list(payload.get("leaders") or [])
        + [
            play
            for play in payload.get("scoringPlays") or []
            if isinstance(play, dict)
        ]
    )
    return _player_alias_table(rows)


def _leader_stat_yards(recap: dict | None, category: str) -> dict[str, int]:
    """Player full-name → yards; unique last names stay as fallback."""
    rows: list[dict] = []
    needle = (category or "").lower()
    for row in (recap or {}).get("leaders") or []:
        if not isinstance(row, dict):
            continue
        if needle not in (row.get("category") or "").lower():
            continue
        hit = re.search(r"(\d{2,3})\s*YDS", row.get("value") or "", re.I)
        player = row.get("player") or ""
        if player and hit:
            rows.append({"player": player, "yards": int(hit.group(1))})
    if "rush" in needle:
        for row in (recap or {}).get("touches") or []:
            if not isinstance(row, dict):
                continue
            raw = row.get("rushingYards")
            if raw in (None, ""):
                continue
            try:
                rows.append(
                    {"player": row.get("player") or "", "yards": int(raw)}
                )
            except (TypeError, ValueError):
                continue
    return _index_player_values(rows, lambda item: item.get("yards"))


def _player_owns_stat(
    text: str, claim_at: int, players: dict[str, str], aliases: dict[str, str]
) -> str:
    """Player last name when that player is closer than any team in the clause."""
    if not text or not players:
        return ""
    start, _ = _stat_clause_span(text, claim_at)
    prefix = _LOCATION_TEAM.sub(" ", text[start:claim_at])
    poss = re.search(
        r"([A-Za-z][A-Za-z''-]+(?:\s+[A-Za-z][A-Za-z''-]+)?)['’]s\s*$",
        prefix,
    )
    if poss:
        last = _player_last(poss.group(1))
        if last in players:
            return last
    player_pos, player = _last_name_pos(prefix, players)
    team_pos, _ = _last_name_pos(prefix, aliases)
    if player and player_pos > team_pos:
        return player
    tail = text[claim_at : min(len(text), claim_at + 56)]
    alone = _PLAYER_ALONE.search(tail)
    if alone:
        last = _player_last(alone.group(1))
        if last in players:
            return last
    return ""


def _strip_against_object(
    raw: str, text: str, start: int, aliases: dict[str, str]
) -> str:
    """Drop the object of a leading or clause-split 'against Team'."""
    cleaned = re.sub(
        r"^\s*against\s+(?:the\s+)?[A-Za-z][A-Za-z'’.-]*"
        r"(?:\s+[A-Za-z][A-Za-z'’.-]*){0,2}\s+",
        " ",
        raw or "",
        flags=re.I,
    )
    if re.search(r"\bagainst\s*$", text[max(0, start - 16) : start], re.I):
        stripped = re.sub(r"^\s+(?:the\s+)?", "", cleaned, flags=re.I)
        words = re.findall(r"[A-Za-z][A-Za-z'’-]*", stripped[:80])
        for n in range(min(3, len(words)), 0, -1):
            phrase = " ".join(words[:n])
            if _alias_team(phrase, aliases):
                cleaned = re.sub(
                    rf"^\s*(?:the\s+)?{re.escape(phrase)}\b",
                    " ",
                    cleaned,
                    count=1,
                    flags=re.I,
                )
                break
    return cleaned


def _bound_box_team(text: str, claim_at: int, aliases: dict[str, str]) -> str:
    """Nearest team subject in this clause, ignoring in/at location names."""
    start, _ = _stat_clause_span(text, claim_at)
    raw = _strip_against_object(text[start:claim_at], text, start, aliases)
    prefix = _POSSESSION_OBJECT.sub(
        " ",
        _OBJECT_TEAM.sub(
            " ",
            _LOCATION_TEAM.sub(
                " ",
                _GAME_SCORE_LABEL.sub(
                    " ",
                    _GAME_LABEL_TEAM.sub(
                        " ", _YARD_LINE_TEAM.sub(" ", raw)
                    ),
                ),
            ),
        ),
    )
    poss = re.search(
        r"([A-Za-z][A-Za-z '’-]+?)['’]s\s*$",
        prefix,
    )
    if poss:
        named = _alias_team(poss.group(1), aliases)
        if named:
            return named
    return _last_name_in(prefix, aliases)


def _scrub_box_labels(span: str) -> str:
    return _POSSESSION_OBJECT.sub(
        " ",
        _OBJECT_TEAM.sub(
            " ",
            _LOCATION_TEAM.sub(
                " ",
                _GAME_SCORE_LABEL.sub(
                    " ",
                    _GAME_LABEL_TEAM.sub(
                        " ", _YARD_LINE_TEAM.sub(" ", span or "")
                    ),
                ),
            ),
        ),
    )


def _possession_local_span(text: str, match: re.Match) -> tuple[int, int]:
    """Clause holding this clock, split when two TOPs are listed.

    '25:39 to Miami's 34:21' is two claims. '24:18 on the clock, and a
    Raiders team that still had 35:42' is two claims — do not let the
    later club own the earlier clock. 'squeezed that offense to 88 and
    25:39' is one claim: only one side has a clock, so do not split.
    """
    start, end = _stat_clause_span(text, match.start())
    fragment = text[start:end]
    for hit in re.finditer(r"\b(?:to|and)\b", fragment, re.I):
        abs_at = start + hit.start()
        left = text[start:abs_at]
        right = text[start + hit.end() : end]
        if not (_POSSESSION_CLOCK.search(left) and _POSSESSION_CLOCK.search(right)):
            continue
        if match.start() < abs_at:
            return start, abs_at
        return start + hit.end(), end
    return start, end


def _first_alias_in(span: str, aliases: dict[str, str]) -> str:
    """Leftmost team mention in span — nearest after a clock."""
    best = ""
    best_pos = None
    for start, _end, team in _alias_hits(span, aliases):
        if best_pos is None or start < best_pos:
            best_pos = start
            best = team
    return best


def _alias_leading_phrase(phrase: str, aliases: dict[str, str]) -> str:
    words = re.findall(r"[A-Za-z][A-Za-z'’-]*", phrase or "")
    for n in range(min(3, len(words)), 0, -1):
        named = _alias_team(" ".join(words[:n]), aliases)
        if named:
            return named
    return ""


def _bound_possession_team(
    text: str, match: re.Match, aliases: dict[str, str]
) -> str:
    """Nearest team mention on this clock's own clause.

    Possessive 'Miami's 34:21' and '34:21 for Miami' beat an earlier
    Chiefs subject so a split line keeps each TOP with its club. Do not
    look across another possession clock or a 'to' that separates two
    clocks — that is how #144's both-ways bind was supposed to work.
    """
    start, end = _possession_local_span(text, match)
    local = _strip_against_object(text[start:end], text, start, aliases)
    held = re.search(
        r"((?:the\s+)?[A-Z][A-Za-z'’.-]+(?:\s+[A-Z][A-Za-z'’.-]+){0,2})\s+"
        r"(?:held|hold(?:s|ing)?)\s+(?:the ball|it)\b",
        text[start:match.end()],
    )
    if held:
        named = _alias_team(held.group(1), aliases)
        if named:
            return named
    # "Time of possession: KC 28:48, LV 31:12" — the code before the clock owns it.
    lead_clock = re.search(
        r"((?:the\s+)?[A-Za-z][A-Za-z .’-]*?)\s*$",
        text[start:match.start()],
    )
    if lead_clock:
        named = _team_code(lead_clock.group(1), aliases) or _alias_team(
            lead_clock.group(1), aliases
        )
        if named:
            return named
    if re.search(r"\b(?:held|hold(?:s|ing)?)\s+(?:the ball|it)\b", local, re.I):
        lead = re.match(
            r"\s*(?:the\s+)?([A-Z][A-Za-z'’.-]+(?:\s+[A-Z][A-Za-z'’.-]+){0,2})",
            local,
        )
        if lead:
            named = _alias_team(lead.group(1), aliases)
            if named:
                return named
    prefix = _scrub_box_labels(text[start:match.start()])
    suffix = _scrub_box_labels(text[match.end() : end])
    poss = re.search(
        r"([A-Za-z][A-Za-z '’-]+?)['’]s\s*$",
        prefix,
    )
    if poss:
        named = _alias_team(poss.group(1), aliases)
        if named:
            return named
    attached = re.match(
        r"^\s+for\s+(?:the\s+)?([A-Za-z][A-Za-z '’-]+)",
        suffix,
        re.I,
    )
    if attached:
        named = _alias_leading_phrase(attached.group(1), aliases)
        if named:
            return named
    left_pos, left_team = _last_name_pos(prefix, aliases)
    right_team = _first_alias_in(suffix, aliases)
    if left_team and right_team:
        left_dist = len(prefix) - left_pos if left_pos >= 0 else 10**9
        right_hit = None
        for name, abbr in aliases.items():
            if abbr != right_team:
                continue
            hit = re.search(rf"\b{re.escape(name)}\b", suffix, re.I)
            if hit and (right_hit is None or hit.start() < right_hit):
                right_hit = hit.start()
        right_dist = 10**9 if right_hit is None else right_hit
        return right_team if right_dist <= left_dist else left_team
    return right_team or left_team


def _claim_quote(text: str, match: re.Match) -> str:
    """Sentence (or match token) so salvage drops only this claim.

    ``_sentence_at`` does not stop on newlines, so a previous field
    without a period used to become part of the quote and miss the
    lede on drop. A short token like '70 rushing yards' used to drop
    Walker's own 70 as well.
    """
    start, end = _sentence_span(text, match.start())
    nl = text.rfind("\n", start, match.start())
    if nl >= 0:
        start = nl + 1
    sentence = text[start:end].strip()
    if sentence and match.group(0) in sentence:
        return sentence
    return match.group(0)


def _clock_quote(text: str, match: re.Match) -> str:
    return _claim_quote(text, match)


def _attempt_kind(text: str, match: re.Match) -> str:
    """Rushing attempts vs dropbacks / pass attempts from the local clause."""
    token = match.group(0).lower()
    if "drop" in token or "pass" in token or "threw" in token:
        return "pass"
    start, end = _stat_clause_span(text, match.start())
    window = text[max(start, match.start() - 48) : min(end, match.end() + 16)]
    if _RUSH_ATTEMPT_NEAR.search(window):
        return "rush"
    return "pass"


def _explicit_pass_attempt(match: re.Match) -> bool:
    token = match.group(0).lower()
    return bool(re.search(r"drop|pass|threw", token))


def _score_team_for_yards(recap: dict | None, kind: str, yards: int) -> str:
    """Team that owns this scoring-play distance on the ESPN list.

    When only one club has an 11-yard TD, that play's team wins — do not
    bind the claim to Miami just because Miami is named nearby.
    """
    owners = [
        team
        for team, bag in official_yards_by_team(recap, kind).items()
        if yards in bag
    ]
    if len(owners) == 1:
        return owners[0]
    return ""


def _kick_yards_from_fg_text(text: str) -> int | None:
    """Kick distance from FG language, never a drive or play-yard total."""
    match = _FG_YARD.search(text or "")
    if match:
        try:
            return int(match.group(1))
        except (TypeError, ValueError):
            return None
    yarder = re.search(r"\b(\d{1,2})\s*yarder\b", text or "", re.I)
    if not yarder:
        return None
    try:
        return int(yarder.group(1))
    except (TypeError, ValueError):
        return None


def official_missed_fg_kick_yards_by_team(
    recap: dict | None,
) -> dict[str, list[int]]:
    """Team → missed-FG kick distances from play/detail text only.

    ``driveResults.yards`` is drive yardage and must not be treated as
    a kick. Count each miss row so two 58-yard misses stay two misses.
    """
    out: dict[str, list[int]] = {}

    def _add(team: str, yards: int | None) -> None:
        abbr = (team or "").strip().upper()
        if not abbr or yards is None:
            return
        out.setdefault(abbr, []).append(yards)

    rows = [
        row
        for row in (recap or {}).get("driveResults") or []
        if isinstance(row, dict)
        and (row.get("result") or "").lower() == "missed fg"
    ]
    if rows:
        for row in rows:
            _add(row.get("team") or "", _kick_yards_from_fg_text(row.get("detail") or ""))
        return out
    for play in _plays(recap):
        text = play.get("text") or ""
        low = text.lower()
        if "no good" not in low and "wide" not in low and "miss" not in low:
            continue
        if "field goal" not in low and "yarder" not in low:
            continue
        _add(play.get("team") or "", _kick_yards_from_fg_text(text))
    return out


def official_missed_fg_yards(recap: dict | None) -> set[int]:
    """Union of missed-FG yard values the archive-replay gate already uses."""
    out: set[int] = set()
    for row in (recap or {}).get("driveResults") or []:
        if not isinstance(row, dict):
            continue
        if (row.get("result") or "").lower() != "missed fg":
            continue
        yards = row.get("yards")
        try:
            if yards not in (None, ""):
                out.add(int(yards))
        except (TypeError, ValueError):
            continue
    for play in _plays(recap):
        text = (play.get("text") or "").lower()
        if "no good" not in text and "wide" not in text and "miss" not in text:
            continue
        if "field goal" not in text and "yarder" not in text:
            continue
        yards = play.get("yards")
        try:
            if yards not in (None, ""):
                out.add(int(yards))
        except (TypeError, ValueError):
            continue
    return out


def _parse_count_word(raw: str):
    token = (raw or "").strip().lower()
    if token in _WORD_COUNTS:
        return _WORD_COUNTS[token]
    try:
        return int(token)
    except (TypeError, ValueError):
        return None


def _norm_team_phrase(phrase: str) -> str:
    token = " ".join((phrase or "").lower().split())
    token = re.sub(r"^the\s+", "", token)
    return token.strip(" .")


def _team_code(phrase: str, aliases: dict[str, str] | None = None) -> str:
    """Resolve a subject to an NFL code. Bare LV/TB/PHI beat the alias table."""
    token = _norm_team_phrase(phrase)
    if not token:
        return ""
    compact = token.replace(".", "").replace(" ", "")
    if compact.upper() in _NFL_ABBR and compact.isalpha() and len(compact) <= 3:
        return compact.upper()
    if aliases:
        return _alias_team(token, aliases)
    return ""


def _alias_team(phrase: str, aliases: dict[str, str]) -> str:
    token = _norm_team_phrase(phrase)
    if not token:
        return ""
    compact = token.replace(".", "").replace(" ", "")
    for key in (token, compact):
        team = aliases.get(key) or ""
        if team:
            return team
    for alias in sorted(aliases, key=len, reverse=True):
        if not aliases.get(alias):
            continue
        if re.search(_alias_pattern(alias), token, re.IGNORECASE):
            return aliases[alias]
    return ""


def _exact_alias_team(phrase: str, aliases: dict[str, str]) -> str:
    """Resolve a whole phrase to a team. No substring 'Chiefs' inside other copy."""
    token = _norm_team_phrase(phrase)
    if not token:
        return ""
    compact = token.replace(".", "").replace(" ", "")
    if compact.upper() in _NFL_ABBR and compact.isalpha() and len(compact) <= 3:
        return compact.upper()
    return aliases.get(token) or aliases.get(compact) or ""


_COUNT_TEAM_MODIFIER = re.compile(
    r"^(?:(?:the|total|rushing|passing|receiving|offensive|defensive|"
    r"unanswered|combined|overall|only|just|early|late|"
    r"(?:first|second)[- ]half)\s+)+",
    re.I,
)
_COUNT_EVENT_COPY = re.compile(
    r"\b(?:snaps?|after|before|following|when|while|once)\b",
    re.I,
)


def _count_captured_team(team_raw: str, aliases: dict[str, str]) -> str | None:
    """Team from the words between the number and touchdowns/field goals.

    Empty string means fall through to the sentence subject. None means the
    capture is event copy (``two Jets snaps after a Chiefs touchdown``),
    not a team total. Modifiers stay valid: ``four total Denver touchdowns``.
    """
    raw = (team_raw or "").strip()
    if not raw:
        return ""
    exact = _exact_alias_team(raw, aliases)
    if exact:
        return exact
    stripped = _COUNT_TEAM_MODIFIER.sub("", raw).strip()
    if stripped:
        exact = _exact_alias_team(stripped, aliases)
        if exact:
            return exact
    if _COUNT_EVENT_COPY.search(raw):
        return None
    return _alias_team(raw, aliases) or None


def _box_yards_int(raw) -> int | None:
    token = str(raw or "").replace(",", "").strip()
    if not token:
        return None
    try:
        return int(token)
    except (TypeError, ValueError):
        return None


def official_box_yards_by_team(
    recap: dict | None, kind: str, game: str = "last"
) -> dict[str, int]:
    """Team rushing / passing totals from the last or prior-game box."""
    payload = recap or {}
    if game == "prior":
        payload = payload.get("prior") or {}
    elif game == "older":
        payload = payload.get("older") or {}
    field = {
        "rush": "rushingYards",
        "pass": "netPassingYards",
        "total": "totalYards",
    }.get(kind, "rushingYards")
    out: dict[str, int] = {}
    kc = _box_yards_int((payload.get("kc") or {}).get(field))
    if kc is not None:
        out["KC"] = kc
    opp_abbr = (payload.get("oppAbbr") or "").strip().upper()
    opp = _box_yards_int((payload.get("opp") or {}).get(field))
    if opp is not None and opp_abbr:
        out[opp_abbr] = opp
    return out


def official_yards_by_team(recap: dict | None, kind: str) -> dict[str, set[int]]:
    """Scoring-play yards, or team box yards when kind is rush/pass.

    Rush/pass look at the last-game recap and the prior-game recap so a
    Colts-week rushing total cannot be swapped for Walker's line.
    """
    if kind in {"rush", "pass"}:
        by_team: dict[str, set[int]] = {}
        for game in ("last", "prior"):
            for team, yards in official_box_yards_by_team(recap, kind, game).items():
                by_team.setdefault(team, set()).add(yards)
        return by_team
    by_team = {}
    for play in (recap or {}).get("scoringPlays") or []:
        if not isinstance(play, dict):
            continue
        if kind and _play_kind(play) != kind:
            continue
        yards = _play_yards(play)
        if yards is None:
            continue
        team = _play_team(play) or "?"
        by_team.setdefault(team, set()).add(yards)
    return by_team


def _play_quarter(play: dict):
    try:
        return int(play.get("quarter"))
    except (TypeError, ValueError):
        return None


def official_count_by_team(
    recap: dict | None, kind: str, quarters: frozenset | None = None
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for play in (recap or {}).get("scoringPlays") or []:
        if not isinstance(play, dict):
            continue
        if _play_kind(play) != kind:
            continue
        if quarters is not None:
            qtr = _play_quarter(play)
            if qtr not in quarters:
                continue
        team = _play_team(play) or "?"
        counts[team] = counts.get(team, 0) + 1
    return counts


def _normalize_scope_token(raw: str) -> str:
    token = _fold_window_text(raw or "")
    token = re.sub(r"\s+", " ", token.lower().replace("–", "-"))
    token = re.sub(r"^in the ", "", token)
    token = re.sub(r"^following ", "after ", token)
    token = re.sub(
        r"after a \d{1,2}\s*-\s*\d{1,2} halftime",
        "after halftime",
        token,
    )
    token = re.sub(
        r"turned a \d{1,2}\s*-\s*\d{1,2} halftime",
        "after halftime",
        token,
    )
    token = re.sub(
        r"flipped a game that was \d{1,2}\s*-\s*\d{1,2}",
        "after halftime",
        token,
    )
    token = token.replace("q ", "q")
    return token


def _count_scope(text: str, start: int, end: int):
    """Return None (whole game), a quarter frozenset, or 'skip'."""
    window = _fold_window_text(text[max(0, start - 72) : min(len(text), end + 72)])
    match = _COUNT_SCOPE.search(window)
    if not match:
        return None
    token = _normalize_scope_token(match.group(1))
    if token in _WHOLE_GAME_SCOPES:
        return None
    if token in _SCOPE_QUARTERS:
        return _SCOPE_QUARTERS[token]
    return "skip"


def _pair_allowed(pair: tuple[int, int], pairs: set[tuple[int, int]]) -> bool:
    """Score order is irrelevant: 24-10 and 10-24 are the same pair."""
    return pair in pairs or (pair[1], pair[0]) in pairs


def _mask_stat_lookalikes(text: str) -> str:
    masked = _OF_LINE.sub("X-of-Y", text)
    return _SLASH_LINE.sub("X/Y", masked)


def _int_pair(a, b):
    try:
        return int(a), int(b)
    except (TypeError, ValueError):
        return None


def allowed_score_pairs(last_game: dict | None, recap: dict | None) -> set[tuple[int, int]]:
    """Official final plus every ESPN score-after. Both orders are allowed.

    0-0 is always a real game state (kickoff, or any tie at the start).
    """
    pairs: set[tuple[int, int]] = {(0, 0)}
    last = last_game or {}
    kc, opp = last.get("kcScore"), last.get("oppScore")
    pair = _int_pair(kc, opp)
    if pair:
        pairs.add(pair)
        pairs.add((pair[1], pair[0]))
    for play in (recap or {}).get("scoringPlays") or []:
        if not isinstance(play, dict):
            continue
        play_pair = _int_pair(play.get("kcScore"), play.get("oppScore"))
        if play_pair:
            pairs.add(play_pair)
            pairs.add((play_pair[1], play_pair[0]))
        after = play.get("scoreAfter") or ""
        match = re.search(r"(\d+)\s*[–-]\s*(\d+)", after)
        if match:
            after_pair = _int_pair(match.group(1), match.group(2))
            if after_pair:
                pairs.add(after_pair)
                pairs.add((after_pair[1], after_pair[0]))
    return pairs


def official_score_yards(recap: dict | None) -> set[int]:
    """Yardage numbers on ESPN scoring plays (TD and FG)."""
    yards: set[int] = set()
    for play in (recap or {}).get("scoringPlays") or []:
        if not isinstance(play, dict):
            continue
        value = play.get("yards")
        if value is None or value == "":
            continue
        try:
            yards.add(int(value))
        except (TypeError, ValueError):
            continue
    return yards


def official_td_yards(recap: dict | None) -> set[int]:
    yards: set[int] = set()
    for play in (recap or {}).get("scoringPlays") or []:
        if not isinstance(play, dict):
            continue
        typ = (play.get("type") or "").strip().lower()
        if typ not in _TD_TYPES and "touchdown" not in typ and typ != "td":
            continue
        value = play.get("yards")
        if value is None or value == "":
            continue
        try:
            yards.add(int(value))
        except (TypeError, ValueError):
            continue
    return yards


def _slate_final_pair(game: dict | None) -> tuple[int, int] | None:
    if not game:
        return None
    return _int_pair(game.get("kcScore"), game.get("oppScore"))


def _recap_final_pair(block: dict | None) -> tuple[int, int] | None:
    """Official final from a recap block when the slate row is missing."""
    if not block:
        return None
    pair = _int_pair(block.get("kcScore"), block.get("oppScore"))
    if pair:
        return pair
    plays = [
        play
        for play in (block.get("scoringPlays") or [])
        if isinstance(play, dict)
    ]
    if not plays:
        return None
    last = plays[-1]
    return _int_pair(last.get("kcScore"), last.get("oppScore"))


def _strip_kc_opponent_code(code: str | None) -> str:
    token = (code or "").strip().upper()
    return token if token and token != "KC" else ""


def _aliases_without_kc_opp(
    last_game: dict | None, recap: dict | None, schedule=None
) -> dict[str, str]:
    """Team aliases that never treat KC as the last-game opponent code.

    Recap oppAbbr=KC would otherwise map 'Denver Broncos' onto KC, and an
    empty abbr would mint BRO from 'Broncos' and block the schedule DEN.
    """
    last_clean = dict(last_game or {})
    recap_clean = dict(recap or {})
    recap_abbr = _strip_kc_opponent_code(recap_clean.get("oppAbbr"))
    last_abbr = _strip_kc_opponent_code(last_clean.get("opponentAbbr"))
    recap_clean["oppAbbr"] = recap_abbr
    last_clean["opponentAbbr"] = last_abbr
    if not recap_abbr:
        recap_clean["opponent"] = ""
        if not last_abbr:
            last_clean["opponent"] = ""
    return _team_aliases(last_clean, recap_clean, schedule)


def _last_game_opp_code(
    last_game: dict | None, recap: dict | None, schedule=None
) -> str:
    """NFL code for the last-game opponent (DEN, NYJ, LAC, …)."""
    recap_abbr = _strip_kc_opponent_code((recap or {}).get("oppAbbr"))
    last_abbr = _strip_kc_opponent_code((last_game or {}).get("opponentAbbr"))
    if recap_abbr:
        return recap_abbr
    if last_abbr:
        return last_abbr
    name = (
        ((last_game or {}).get("opponent") or "")
        or ((recap or {}).get("opponent") or "")
    ).strip()
    for game in schedule or []:
        if not isinstance(game, dict):
            continue
        abbr = _strip_kc_opponent_code(game.get("opponentAbbr"))
        if not abbr:
            continue
        opp = (game.get("opponent") or "").strip()
        if name and opp and name.lower() == opp.lower():
            return abbr
    return _alias_team(name, _aliases_without_kc_opp(last_game, recap, schedule))


def _resolve_object_phrase(phrase: str, aliases: dict[str, str]) -> str:
    """NFL code for an object-slot phrase, or '' if it does not name a team."""
    token = " ".join((phrase or "").split())
    if not token:
        return ""
    return _last_name_in(token, aliases) or _alias_team(token, aliases)


def _after_score_window(sentence: str, claim_at: int) -> str:
    """Prose after the claimed score, cut at the next clause break."""
    rest = _AFTER_SCORE_SKIP.sub("", (sentence or "")[claim_at:], count=1)
    cut = len(rest)
    for hit in _CLAUSE_BREAK.finditer(rest):
        cut = hit.start()
        break
    return rest[:cut]


def _score_clause_object_team(
    sentence: str,
    claim_at: int,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> tuple[bool, str]:
    """Object-slot team for this score claim.

    Returns (named, code). named False means no object team. named True
    with code '' is an unknown object — that blocks the last-game override.
    'at Arrowhead' is a venue, not a named object team.
    """
    aliases = _aliases_without_kc_opp(last_game, recap, schedule)
    subject = _subject_clause(sentence or "", claim_at)
    span = _SCORE_OBJECT_BEAT_SPAN.search((sentence or "")[claim_at : claim_at + 80])
    if span:
        return True, _resolve_object_phrase(span.group(1), aliases)
    beat = _SCORE_OBJECT_BEAT.search((subject or "").rstrip())
    if beat:
        return True, _resolve_object_phrase(beat.group(1), aliases)
    after = _after_score_window(sentence or "", claim_at)
    hit = _SCORE_OBJECT_AFTER.search(after)
    if not hit:
        return False, ""
    prep = (hit.group(1) or "").lower().rstrip(".")
    code = _resolve_object_phrase(hit.group(2), aliases)
    if not code and prep == "at":
        return False, ""
    return True, code


def _object_allows_last_game_override(
    subject: str, last_opp: str, named: bool, obj: str
) -> bool:
    """Last-game leftover only when the object is last_opp, KC, or absent."""
    if not named:
        return True
    if not obj:
        return False
    if subject == "KC" and last_opp and obj == last_opp:
        return True
    if subject and last_opp and subject == last_opp and obj == "KC":
        return True
    return False


def _score_clause_subject_team(
    sentence: str,
    claim_at: int,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> str:
    """Team code of the score-clause subject, ignoring 'against Team' objects.

    An unknown or unparsed subject stays ''. Only a positive named KC /
    last-opp code may skip nearest-opponent binding. There is no unlabeled
    KC promotion.
    """
    aliases = _aliases_without_kc_opp(last_game, recap, schedule)
    subject = _subject_clause(sentence or "", claim_at)
    cleaned = _POSSESSION_OBJECT.sub(" ", _LOCATION_TEAM.sub(" ", subject))
    cleaned = _OBJECT_TEAM.sub(" ", cleaned)
    cleaned = _SCORE_OBJECT_BEAT.sub(" ", cleaned.rstrip())
    return _last_name_in(cleaned, aliases)


def _named_official_final(
    sentence: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
    claimed: tuple[int, int] | None = None,
    claim_at: int | None = None,
) -> tuple[int, int] | None:
    """Official final for the game this sentence names, else the last game.

    When a score is claimed, bind to the nearest opponent label — not any
    team name in the paragraph. One 'Chargers' far from 22-6 must not
    rescue a closer 'Raiders' next to that score.
    """
    last_pair = _slate_final_pair(last_game)
    labeled: list[tuple[int, tuple[int, int]]] = []
    hits: list[tuple[int, int, tuple[int, int]]] = []
    last_id = str((last_game or {}).get("id") or (recap or {}).get("eventId") or "")
    prior_id = str(((recap or {}).get("prior") or {}).get("eventId") or "")
    older_id = str(((recap or {}).get("older") or {}).get("eventId") or "")

    def _add(labels, pair) -> None:
        if not pair:
            return
        for lab in labels:
            token = " ".join((lab or "").lower().split())
            if len(token) < 3:
                continue
            for match in re.finditer(
                rf"\b{re.escape(token)}\b", sentence or "", re.I
            ):
                labeled.append((len(token), pair))
                hits.append((match.start(), len(token), pair))

    _add(_last_game_labels(last_game, recap), last_pair)
    last_week = (last_game or {}).get("week")
    if last_week not in (None, ""):
        _add([f"week {last_week}"], last_pair)
    prior = (recap or {}).get("prior") or {}
    older = (recap or {}).get("older") or {}
    for block, eid in ((prior, prior_id), (older, older_id)):
        pair = None
        for game in schedule or []:
            if eid and str(game.get("id") or "") == eid:
                pair = _slate_final_pair(game)
                break
        if pair is None:
            abbr = (block.get("oppAbbr") or "").strip().upper()
            for game in schedule or []:
                if (game.get("opponentAbbr") or "").strip().upper() == abbr:
                    pair = _slate_final_pair(game)
                    if pair:
                        break
        if pair is None:
            pair = _recap_final_pair(block)
        labs = _city_and_nick_labels(
            block.get("opponent") or "",
            block.get("oppAbbr") or "",
            "",
        )
        week = block.get("week")
        if week not in (None, ""):
            labs = set(labs) | {f"week {week}"}
        _add(labs, pair)
    for game in schedule or []:
        if not isinstance(game, dict):
            continue
        pair = _slate_final_pair(game)
        if not pair:
            continue
        labs = _city_and_nick_labels(
            game.get("opponent") or "",
            game.get("opponentAbbr") or "",
            game.get("opponentShort") or "",
        )
        week = game.get("week")
        if week not in (None, ""):
            labs = set(labs) | {f"week {week}"}
        gid = str(game.get("id") or "")
        if gid and gid == last_id:
            labs = set(labs) | {"this game", "sunday"}
        _add(labs, pair)
    if re.search(r"\bopener\b", sentence or "", re.I):
        for game in schedule or []:
            if str(game.get("week") or "") == "1" and game.get("seasonType") == "reg":
                pair = _slate_final_pair(game)
                if pair:
                    labeled.append((6, pair))
    if claimed and hits:
        at = claim_at
        if at is None:
            score_hit = re.search(
                rf"\b{claimed[0]}\s*[–-]\s*{claimed[1]}\b",
                sentence or "",
            )
            at = score_hit.start() if score_hit else 0
        # edition_text glues fields with newlines and no periods, so a
        # review header ("Miami Dolphins") must not bind an opener score
        # on the next line. Same-line nearest still kills the #276
        # Raiders/Chargers paragraph mutant.
        line_start = (sentence or "").rfind("\n", 0, at) + 1
        line_end = (sentence or "").find("\n", at)
        if line_end < 0:
            line_end = len(sentence or "")
        local = [row for row in hits if line_start <= row[0] < line_end]
        if local:
            nearest = min(local, key=lambda row: (abs(row[0] - at), -row[1]))
            official = nearest[2]
            # Skip nearest-opponent binding (return the last-game official)
            # only on a positive score-clause subject: KC or the last-game
            # opponent, and only when the object slot is last_opp, KC, or
            # empty. A named wrong/unknown object stays on develop nearest.
            if last_pair and (
                last_pair == claimed
                or (last_pair[1], last_pair[0]) == claimed
            ):
                subject = _score_clause_subject_team(
                    sentence or "", at, last_game, recap, schedule
                )
                last_opp = _last_game_opp_code(last_game, recap, schedule)
                obj_named, obj = _score_clause_object_team(
                    sentence or "", at, last_game, recap, schedule
                )
                if subject and subject in {"KC", last_opp} and (
                    _object_allows_last_game_override(
                        subject, last_opp, obj_named, obj
                    )
                ):
                    return last_pair
            return official
    if claimed:
        if last_pair and (
            last_pair == claimed or (last_pair[1], last_pair[0]) == claimed
        ):
            return last_pair
        others = [
            row
            for row in labeled
            if last_pair
            and row[1] != last_pair
            and (row[1][1], row[1][0]) != last_pair
        ]
        if others:
            return max(others, key=lambda row: row[0])[1]
    if labeled:
        return max(labeled, key=lambda row: row[0])[1]
    return last_pair


def _check_scores(
    text: str, last_game: dict, recap: dict, schedule=None
) -> list[str]:
    pairs = allowed_score_pairs(last_game, recap)
    if not pairs and not last_game:
        return []
    masked = _mask_stat_lookalikes(text)
    issues = []
    seen: set[tuple[int, int, str]] = set()

    def _consider(match, *, final=False) -> None:
        pair = _int_pair(match.group(1), match.group(2))
        if not pair:
            return
        if _other_club_contest(masked, match, recap, last_game, schedule):
            return
        sentence = _sentence_at(masked, match.start())
        kind = "final" if final else "any"
        key = (pair[0], pair[1], kind)
        if key in seen:
            return
        after = masked[match.end() : match.end() + 28]
        if re.search(
            r"^\s+on\s+(?:first|second|third|fourth)\s+downs?\b",
            after,
            re.I,
        ):
            return
        if re.search(r"^\s+at\s+[A-Z]", after):
            return
        if final:
            if 0 in pair and max(pair) <= 16:
                return
            span_start, _span_end = _sentence_span(masked, match.start())
            raw_span = masked[span_start:_span_end]
            claim_at = match.start() - span_start - (
                len(raw_span) - len(raw_span.lstrip())
            )
            official = _named_official_final(
                sentence,
                last_game,
                recap,
                schedule,
                claimed=pair,
                claim_at=claim_at,
            )
            if official and (
                pair == official or (pair[1], pair[0]) == official
            ):
                seen.add(key)
                return
            prior_labels = _prior_game_labels(recap) | _older_game_labels(recap)
            names_other = any(
                re.search(rf"\b{re.escape(lab)}\b", sentence, re.I)
                for lab in prior_labels
                if len(lab) >= 3
            )
            if names_other and official and (
                pair != official and (pair[1], pair[0]) != official
            ):
                other = _recap_final_pair(
                    (recap or {}).get("prior")
                ) or _recap_final_pair((recap or {}).get("older"))
                if other and (
                    pair == other or (pair[1], pair[0]) == other
                ) and (
                    official == other or (official[1], official[0]) == other
                ):
                    seen.add(key)
                    return
                last_pair = _slate_final_pair(last_game)
                if other is None and official == last_pair:
                    seen.add(key)
                    return
            if not official:
                prior_labels = _prior_game_labels(recap) | _older_game_labels(
                    recap
                )
                if any(
                    re.search(rf"\b{re.escape(lab)}\b", sentence, re.I)
                    for lab in prior_labels
                    if len(lab) >= 3
                ):
                    seen.add(key)
                    return
                if _pair_allowed(pair, pairs):
                    seen.add(key)
                    return
            seen.add(key)
            issues.append(
                f"score {pair[0]}-{pair[1]} is not the official final "
                f"({match.group(0)!r})"
            )
            return
        if _IN_GAME_SCORE_WORDS.search(sentence) or _pair_allowed(pair, pairs):
            seen.add(key)
            return
        if 0 in pair and max(pair) <= 16:
            return
        seen.add(key)
        issues.append(
            f"score {pair[0]}-{pair[1]} is not the official final "
            f"or an ESPN score-after ({match.group(0)!r})"
        )

    for rx in _SCORE_PATTERNS:
        for match in rx.finditer(masked):
            _consider(match)
    for match in _LOOSE_WON_LOST.finditer(masked):
        _consider(match, final=True)
    for match in _GAME_AS_SCORE.finditer(masked):
        pair = _int_pair(match.group(1), match.group(2))
        if not pair:
            continue
        if _pair_allowed(pair, pairs):
            continue
        if 0 in pair and max(pair) <= 16:
            continue
        _consider(match)
    for rx in _FINAL_SCORE_CLAIMS:
        for match in rx.finditer(masked):
            _consider(match, final=True)
    for rx in _IN_GAME_MARKED_SCORES:
        for match in rx.finditer(masked):
            pair = _int_pair(match.group(1), match.group(2))
            if not pair:
                continue
            if 0 in pair and max(pair) <= 16:
                continue
            if _other_club_contest(masked, match, recap, last_game, schedule):
                continue
            if _pair_allowed(pair, pairs):
                continue
            key = (pair[0], pair[1], "in-game")
            if key in seen:
                continue
            seen.add(key)
            issues.append(
                f"score {pair[0]}-{pair[1]} is not the official final "
                f"or an ESPN score-after ({match.group(0)!r})"
            )
    return issues


def _official_margin(last_game: dict | None, recap: dict | None):
    pair = _slate_final_pair(last_game) or _recap_final_pair(recap)
    if not pair:
        return None
    return abs(pair[0] - pair[1])


def _check_win_margin(
    text: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> list[str]:
    if not text:
        return []
    issues = []
    seen: set[int] = set()
    for match in _WIN_MARGIN.finditer(text):
        if _other_club_contest(text, match, recap, last_game, schedule):
            continue
        scope = _bound_claim_scope(
            text, match.start(), recap, last_game, schedule
        )
        if scope == "other":
            continue
        box = _scoped_recap(recap, scope) if scope in {"prior", "older"} else recap
        if scope in {"prior", "older"}:
            official = _official_margin(None, box)
        else:
            official = _official_margin(last_game, recap)
        if official is None:
            continue
        try:
            claimed = int(match.group(1))
        except (TypeError, ValueError):
            continue
        if claimed == official or claimed in seen:
            continue
        seen.add(claimed)
        issues.append(
            f"win margin {claimed} disagrees with ESPN {official} "
            f"({match.group(0)!r})"
        )
    return issues


def _halftime_pair(recap: dict | None):
    """KC/opp score after quarter ≤ 2. None when ESPN has no linescores."""
    plays = [
        play
        for play in (recap or {}).get("scoringPlays") or []
        if isinstance(play, dict)
    ]
    if not plays:
        return None
    if any(_play_quarter(play) is None for play in plays):
        return None
    last = (0, 0)
    for play in plays:
        if _play_quarter(play) > 2:
            continue
        pair = _int_pair(play.get("kcScore"), play.get("oppScore"))
        if pair:
            last = pair
    return last


def _check_halftime_scores(
    text: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> list[str]:
    if not text:
        return []
    issues = []
    seen: set[tuple[int, int]] = set()
    for rx in _HALFTIME_SCORE_CLAIMS:
        for match in rx.finditer(text):
            if _other_club_contest(text, match, recap, last_game, schedule):
                continue
            scope = _bound_claim_scope(
                text, match.start(), recap, last_game, schedule
            )
            if scope == "other":
                scope = ""
            pair = _int_pair(match.group(1), match.group(2))
            if not pair or pair in seen:
                continue
            seen.add(pair)
            if scope in {"prior", "older"}:
                box = _scoped_recap(recap, scope)
                half = _halftime_pair(box)
                if half is None:
                    continue
            else:
                half = _halftime_pair(recap)
            pairs = allowed_score_pairs(last_game, recap)
            if half is not None:
                if pair == half or (pair[1], pair[0]) == half:
                    continue
                issues.append(
                    f"halftime score {pair[0]}-{pair[1]} disagrees with "
                    f"ESPN {half[0]}-{half[1]} ({match.group(0)!r})"
                )
                continue
            if _pair_allowed(pair, pairs):
                continue
            issues.append(
                f"halftime score {pair[0]}-{pair[1]} is not an ESPN "
                f"score-after ({match.group(0)!r})"
            )
    return issues


def _first_lead_team(recap: dict | None) -> str | None:
    for play in (recap or {}).get("scoringPlays") or []:
        if not isinstance(play, dict):
            continue
        pair = _int_pair(play.get("kcScore"), play.get("oppScore"))
        if not pair or pair[0] == pair[1]:
            continue
        if pair[0] > pair[1]:
            return "KC"
        return _play_team(play) or ((recap or {}).get("oppAbbr") or "").strip().upper()
    return None


def _check_first_lead(
    text: str, recap: dict | None, last_game: dict | None = None
) -> list[str]:
    official = _first_lead_team(recap)
    if not official or not text:
        return []
    aliases = _team_aliases(last_game, recap)
    issues = []
    for match in _FIRST_LEAD.finditer(text):
        team = _alias_team(match.group(1), aliases)
        if not team or team == official:
            continue
        issues.append(
            f"first lead credited to {team} disagrees with ESPN {official} "
            f"({match.group(0)!r})"
        )
    return issues


def _check_td_yards(
    text: str,
    recap: dict,
    last_game: dict | None = None,
    schedule=None,
) -> list[str]:
    last_allowed = official_score_yards(recap)
    if not last_allowed and not (recap or {}).get("prior") and not (
        recap or {}
    ).get("older"):
        return []
    last_by_team = official_yards_by_team(recap, "td")
    aliases = _team_aliases(last_game, recap, schedule)
    last_players = _player_teams(recap)
    issues = []
    seen: set[tuple[str, int, str]] = set()
    for match in _TD_YARDS.finditer(text):
        raw = match.group(1) or match.group(2) or match.group(3)
        try:
            yards = int(raw)
        except (TypeError, ValueError):
            continue
        if _other_club_contest(text, match, recap, last_game, schedule):
            continue
        scope = _bound_claim_scope(
            text, match.start(), recap, last_game, schedule
        )
        if scope == "other":
            scope = ""
        box = recap
        allowed = last_allowed
        by_team = last_by_team
        players = last_players
        if scope in {"prior", "older"}:
            box = _scoped_recap(recap, scope)
            if not box:
                continue
            allowed = official_score_yards(box)
            by_team = official_yards_by_team(box, "td")
            players = _player_teams(box)
            if not allowed:
                continue
        if not allowed:
            continue
        if match.group(1):
            window = text[match.start() : min(len(text), match.end() + 56)]
            if re.search(
                r"field goal|instead of a touchdown|rush(?:ing)? yards|passing yards",
                window,
                re.I,
            ):
                continue
            # 'from the 18 first downs' is volume, not a scoring-play mark.
            if re.match(r"\s+first downs?\b", text[match.end() :], re.I):
                continue
            # 'from the 9-9 tape' is a final score, not a yard line.
            if re.match(r"-\d+", text[match.end() :]):
                continue
            sentence = _sentence_at(text, match.start())
            if re.search(
                r"\b(?:not to kick|not kick|if it is|4th-and-goal|"
                r"from the \d+-?in|plan from the|number from the|"
                r"last resort|no hero ball)\b",
                sentence,
                re.I,
            ):
                continue
            if not _TD_RUN_VERB.search(sentence):
                continue
        bound = _bound_team(text, match.start(), match.end(), aliases, players)
        team = bound or _score_team_for_yards(box, "td", yards)
        key = (team or "*", yards, scope or "last")
        if key in seen:
            continue
        seen.add(key)
        if team:
            team_td = by_team.get(team, set())
            if yards not in team_td:
                issues.append(
                    f"scoring yardage {yards} is not a {team} ESPN touchdown "
                    f"({match.group(0)!r}; {team} TD yards "
                    f"{sorted(team_td) or 'none'})"
                )
            continue
        if yards not in allowed:
            issues.append(
                f"scoring yardage {yards} is not on the ESPN scoring-play list "
                f"({match.group(0)!r}; official yards {sorted(allowed)})"
            )
    return issues


def _check_entire_score_claim(
    text: str, last_game: dict | None, recap: dict | None
) -> list[str]:
    """'Those two scores were the entire 24' must match ESPN scoring plays."""
    if not text or not recap:
        return []
    issues = []
    aliases = _team_aliases(last_game, recap)
    kc_score = _box_int(last_game, "kcScore")
    if kc_score is None:
        plays = (recap or {}).get("scoringPlays") or []
        last_play = plays[-1] if plays else {}
        try:
            kc_score = int(last_play.get("kcScore"))
        except (TypeError, ValueError):
            kc_score = None
    opp_score = _box_int(last_game, "oppScore")
    opp_abbr = ((recap or {}).get("oppAbbr") or "").strip().upper()
    for match in _ENTIRE_SCORES.finditer(text):
        raw = (match.group("count") or "").lower()
        claimed = _SCORE_COUNT_WORDS.get(raw)
        if claimed is None:
            try:
                claimed = int(raw)
            except (TypeError, ValueError):
                continue
        sentence = _sentence_at(text, match.start())
        points = match.group("points")
        team = "KC"
        if points:
            try:
                pts = int(points)
            except (TypeError, ValueError):
                pts = None
            if pts is not None and opp_score is not None and pts == opp_score:
                team = opp_abbr or team
            elif pts is not None and kc_score is not None and pts == kc_score:
                team = "KC"
        explicit = _explicit_box_subject(sentence, aliases)
        if explicit and explicit != "KC" and not points:
            team = explicit
        n = 0
        for play in (recap or {}).get("scoringPlays") or []:
            if not isinstance(play, dict):
                continue
            if _play_team(play) == team:
                n += 1
        if n > claimed:
            issues.append(
                f"those {claimed} scores were not the entire {team} scoring "
                f"(ESPN has {n} {team} scoring plays) ({sentence!r})"
            )
    return issues


def _check_fg_claims(
    text: str, recap: dict, last_game: dict | None = None
) -> list[str]:
    by_team = official_yards_by_team(recap, "fg")
    aliases = _team_aliases(last_game, recap)
    players = _player_teams(recap)
    issues = []

    for match in _FG_LIST.finditer(text):
        yards = []
        for raw in re.findall(r"\d{1,2}", match.group(1) or ""):
            try:
                yards.append(int(raw))
            except (TypeError, ValueError):
                continue
        if not yards:
            continue
        missed = official_missed_fg_yards(recap)
        team = _bound_team(text, match.start(), match.end(), aliases, players)
        sentence = _sentence_at(text, match.start())
        if re.search(r"\bbutker\b", sentence, re.I):
            team = "KC"
        owners = []
        for value in yards:
            hit = [abbr for abbr, bag in by_team.items() if value in bag]
            if value in missed:
                hit.append("MISS")
            owners.append(set(hit))
        shared = owners[0]
        for bag in owners[1:]:
            shared &= bag
        if team:
            team_fg = by_team.get(team, set()) | missed
            bad = [v for v in yards if v not in team_fg]
            if bad:
                issues.append(
                    f"field goals {yards} credited to {team} are not that "
                    f"team's ESPN kicks ({match.group(0)!r}; {team} FG yards "
                    f"{sorted(team_fg) or 'none'})"
                )
        elif not shared:
            issues.append(
                f"field-goal yardage {yards} mixes teams or is not on the "
                f"ESPN FG list ({match.group(0)!r})"
            )

    for match in _FG_YARD.finditer(text):
        try:
            yards = int(match.group(1))
        except (TypeError, ValueError):
            continue
        bound = _bound_team(text, match.start(), match.end(), aliases, players)
        team = bound or _score_team_for_yards(recap, "fg", yards)
        sentence = _sentence_at(text, match.start())
        last_abbr = ((recap or {}).get("oppAbbr") or "").strip().upper()
        if (
            last_abbr
            and re.search(
                rf"\b(?:replace\s+the\s+)?{re.escape(last_abbr)}"
                r"|seattle|seahawks",
                sentence,
                re.I,
            )
            and yards in by_team.get("KC", set())
            and re.search(
                r"\b(?:replace|the seattle \d+-yard|against seattle|"
                r"butker from)\b",
                sentence,
                re.I,
            )
        ):
            team = "KC"
        made = set().union(*by_team.values()) if by_team else set()
        missed = official_missed_fg_yards(recap)
        all_fg = set(made) | missed
        if re.search(r"\blet\b.{0,28}\bstand", sentence, re.I):
            opp_abbr = ((recap or {}).get("oppAbbr") or "").strip().upper()
            if yards in missed and yards not in made:
                issues.append(
                    f"field-goal yardage {yards} was a miss, not a make "
                    f"({match.group(0)!r})"
                )
                continue
            if yards in by_team.get(opp_abbr, set()) or yards in made:
                continue
        made_for_team = by_team.get(team, set()) if team else all_fg - missed
        if yards in missed and yards not in made_for_team:
            if _FG_MAKE_CLAIM.search(sentence) and not _FG_MISS_CLAIM.search(
                sentence
            ):
                issues.append(
                    f"field-goal yardage {yards} was a miss, not a make "
                    f"({match.group(0)!r})"
                )
            continue
        if yards in missed:
            continue
        if team:
            if yards not in by_team.get(team, set()) and yards not in missed:
                issues.append(
                    f"field-goal yardage {yards} is not a {team} ESPN kick "
                    f"({match.group(0)!r})"
                )
        elif yards not in all_fg:
            issues.append(
                f"field-goal yardage {yards} is not on the ESPN FG list "
                f"({match.group(0)!r})"
            )

    for match in _KICKER_FROM.finditer(text):
        try:
            yards = int(match.group(1))
        except (TypeError, ValueError):
            continue
        sentence = _sentence_at(text, match.start())
        token = match.group(0)
        if _FG_MISS_CLAIM.search(sentence) or _FG_MISS_CLAIM.search(token):
            continue
        team = "KC" if re.search(r"\bbutker\b", token, re.I) else None
        if re.search(r"\bmyers\b", token, re.I):
            team = ((recap or {}).get("oppAbbr") or "").strip().upper() or team
        all_fg = set().union(*by_team.values()) if by_team else set()
        if team:
            if yards not in by_team.get(team, set()):
                issues.append(
                    f"field-goal yardage {yards} is not a {team} ESPN kick "
                    f"({match.group(0)!r})"
                )
        elif yards not in all_fg:
            issues.append(
                f"field-goal yardage {yards} is not on the ESPN FG list "
                f"({match.group(0)!r})"
            )

    for match in _FG_COUNT.finditer(text):
        # "17–19 after Las Vegas field goals" is a score-after, not 19 FGs.
        if re.search(r"\d{1,2}\s*[–-]\s*$", text[max(0, match.start() - 8) : match.start()]):
            continue
        issue = _count_issue(
            text, match, recap, "fg", aliases, "field-goal count"
        )
        if issue:
            issues.append(issue)

    issues.extend(_check_fg_trip_claims(text, recap, last_game, aliases))

    for match in _TD_COUNT.finditer(text):
        issue = _count_issue(
            text, match, recap, "td", aliases, "touchdown count"
        )
        if issue:
            issues.append(issue)
    return issues


_FG_TRIP_COUNT = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d+)"
    r"(?:[ \t]+([A-Za-z][A-Za-z .'-]{0,24}?))?"
    r"[ \t]+field[-\s]goal(?:[-\s]range)?[ \t]+trips?"
    r"[ \t]+as[ \t]+(?:a[ \t]+)?field[-\s]goals?\b",
    re.I,
)


def _fg_trip_claims_enabled() -> bool:
    """P-548-6 indirect trips-as-field-goals matcher. Mutant G6 returns False."""
    return True


def _fg_trip_bound_team(
    text: str, match, aliases: dict[str, str], recap: dict | None
) -> str:
    captured = _count_captured_team((match.group(2) or "").strip(), aliases)
    if captured is None:
        captured = ""
    team = captured
    if team:
        return team
    sentence = _sentence_at(text, match.start())
    lead = re.match(
        r"^(?:the\s+)?([A-Za-z][A-Za-z .’-]+?)\s+"
        r"(?:scored|had|got|finished with|left|kicked)\b",
        sentence.strip(),
        re.I,
    )
    if lead:
        team = _alias_team(lead.group(1), aliases)
    if not team:
        team = _explicit_box_subject(sentence, aliases)
    return team or ""


def _check_fg_trip_claims(
    text: str, recap: dict, last_game: dict | None, aliases: dict[str, str]
) -> list[str]:
    if not text or not _fg_trip_claims_enabled():
        return []
    made = official_count_by_team(recap, "fg")
    kc_n = int(made.get("KC") or 0)
    opp = ((recap or {}).get("oppAbbr") or "").strip().upper()
    opp_n = int(made.get(opp) or 0) if opp else 0
    combined = kc_n + opp_n
    issues = []
    for match in _FG_TRIP_COUNT.finditer(text):
        claimed = _parse_count_word(match.group(1))
        if claimed is None:
            continue
        team = _fg_trip_bound_team(text, match, aliases, recap)
        if team:
            official = int(made.get(team) or 0)
            if claimed == official:
                continue
            issues.append(
                f"{team} field-goal count {claimed} disagrees with ESPN "
                f"{official} ({match.group(0)!r})"
            )
            continue
        allowed = {kc_n, opp_n, combined}
        if claimed in allowed:
            continue
        issues.append(
            f"KC field-goal count {claimed} disagrees with ESPN "
            f"{kc_n} ({match.group(0)!r})"
        )
    return issues


def _count_issue(
    text: str,
    match,
    recap: dict,
    kind: str,
    aliases: dict[str, str],
    label: str,
):
    claimed = _parse_count_word(match.group(1))
    team_raw = (match.group(2) or "").strip()
    captured = _count_captured_team(team_raw, aliases)
    if captured is None:
        return None
    team = captured
    if not team:
        sentence = _sentence_at(text, match.start())
        lead = re.match(
            r"^(?:the\s+)?([A-Za-z][A-Za-z .’-]+?)\s+"
            r"(?:scored|had|got|finished with)\b",
            sentence.strip(),
            re.I,
        )
        if lead:
            team = _alias_team(lead.group(1), aliases)
        if not team:
            team = _explicit_box_subject(sentence, aliases)
    if claimed is None or not team:
        return None
    scope = _count_scope(text, match.start(), match.end())
    if scope == "skip":
        return None
    official = official_count_by_team(recap, kind, quarters=scope).get(team, 0)
    if claimed == official:
        return None
    return (
        f"{team} {label} {claimed} disagrees with ESPN "
        f"{official} ({match.group(0)!r})"
    )


# Count of TDs / FGs / scores bound to a half window. Whole-game totals stay
# on _count_issue; "five TDs after a 14-12 halftime" is a second-half claim.
# Named members are independent so a drop-one mutant can isolate each alt.
_WINDOW_QUARTER_3 = 3
_WINDOW_QUARTER_4 = 4
_WINDOW_QUARTERS = frozenset({_WINDOW_QUARTER_3, _WINDOW_QUARTER_4})
_WIN_AFTER_HALFTIME = re.compile(r"(?<!non-)(?<!un-)\bafter\s+halftime\b", re.I)
_WIN_AFTER_THE_HALF = re.compile(r"(?<!non-)(?<!un-)\bafter\s+the\s+half\b", re.I)
_WIN_AFTER_THE_BREAK = re.compile(r"(?<!non-)(?<!un-)\bafter\s+the\s+break\b", re.I)
_WIN_AFTER_A_NN_HYPHEN = re.compile(
    r"(?<!non-)(?<!un-)\bafter\s+a\s+\d{1,2}\s*-\s*\d{1,2}\s+halftime\b", re.I
)
_WIN_AFTER_A_NN_ENDASH = re.compile(
    r"(?<!non-)(?<!un-)\bafter\s+a\s+\d{1,2}\s*–\s*\d{1,2}\s+halftime\b", re.I
)
_WIN_SINCE_HALFTIME = re.compile(r"(?<!non-)(?<!un-)\bsince\s+halftime\b", re.I)
_WIN_SINCE_THE_HALF = re.compile(r"(?<!non-)(?<!un-)\bsince\s+the\s+half\b", re.I)
_WIN_SINCE_THE_BREAK = re.compile(r"(?<!non-)(?<!un-)\bsince\s+the\s+break\b", re.I)
_WIN_IN_THE_SECOND_HALF = re.compile(
    r"(?<!non-)(?<!un-)\bin\s+the\s+second[- ]half\b", re.I
)
_WIN_THE_SECOND_HALF = re.compile(
    r"(?<!non-)(?<!un-)(?<!in\s)the\s+second[- ]half\b", re.I
)
_WIN_SECOND_HALF = re.compile(
    r"(?<!non-)(?<!un-)(?<!the\s)(?<!the-)second[- ]half\b", re.I
)
_WIN_FOLLOWING_HALFTIME = re.compile(
    r"(?<!non-)(?<!un-)\bfollowing\s+halftime\b", re.I
)
_WIN_FOLLOWING_THE_HALF = re.compile(
    r"(?<!non-)(?<!un-)\bfollowing\s+the\s+half\b", re.I
)
_WIN_FOLLOWING_THE_BREAK = re.compile(
    r"(?<!non-)(?<!un-)\bfollowing\s+the\s+break\b", re.I
)
_WIN_FOLLOWING_A_NN = re.compile(
    r"(?<!non-)(?<!un-)\bfollowing\s+a\s+\d{1,2}\s*[–-]\s*\d{1,2}\s+halftime\b",
    re.I,
)
_WIN_TURNED_HALFTIME = re.compile(
    r"\bturned\s+a\s+\d{1,2}\s*[–-]\s*\d{1,2}\s+halftime\s+into\b", re.I
)
_WIN_FLIPPED_SCORE = re.compile(
    r"\bflipped\s+a\s+game\s+that\s+was\s+\d{1,2}\s*[–-]\s*\d{1,2}\b", re.I
)
_WIN_FOURTH_QUARTER = re.compile(
    r"(?<!non-)(?<!un-)\b(?:in\s+the\s+fourth[- ]quarter|fourth-quarter)\b",
    re.I,
)
_AFTER_A_SCORE_WINDOW = re.compile(r"\bafter a score\b", re.IGNORECASE)
_WINDOW_SPECS = (
    ("after_halftime", _WIN_AFTER_HALFTIME, _WINDOW_QUARTERS),
    ("after_the_half", _WIN_AFTER_THE_HALF, _WINDOW_QUARTERS),
    ("after_the_break", _WIN_AFTER_THE_BREAK, _WINDOW_QUARTERS),
    ("after_a_nn_hyphen", _WIN_AFTER_A_NN_HYPHEN, _WINDOW_QUARTERS),
    ("after_a_nn_endash", _WIN_AFTER_A_NN_ENDASH, _WINDOW_QUARTERS),
    ("since_halftime", _WIN_SINCE_HALFTIME, _WINDOW_QUARTERS),
    ("since_the_half", _WIN_SINCE_THE_HALF, _WINDOW_QUARTERS),
    ("since_the_break", _WIN_SINCE_THE_BREAK, _WINDOW_QUARTERS),
    ("in_the_second_half", _WIN_IN_THE_SECOND_HALF, _WINDOW_QUARTERS),
    ("the_second_half", _WIN_THE_SECOND_HALF, _WINDOW_QUARTERS),
    ("second_half", _WIN_SECOND_HALF, _WINDOW_QUARTERS),
    ("following_halftime", _WIN_FOLLOWING_HALFTIME, _WINDOW_QUARTERS),
    ("following_the_half", _WIN_FOLLOWING_THE_HALF, _WINDOW_QUARTERS),
    ("following_the_break", _WIN_FOLLOWING_THE_BREAK, _WINDOW_QUARTERS),
    ("following_a_nn", _WIN_FOLLOWING_A_NN, _WINDOW_QUARTERS),
    ("turned_halftime", _WIN_TURNED_HALFTIME, _WINDOW_QUARTERS),
    ("flipped_score", _WIN_FLIPPED_SCORE, _WINDOW_QUARTERS),
    ("fourth_quarter", _WIN_FOURTH_QUARTER, frozenset({_WINDOW_QUARTER_4})),
    ("after_a_score", _AFTER_A_SCORE_WINDOW, None),
)
_WINDOW_COUNT_NUMBER_WORDS = (
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
)
_WINDOW_COUNT_DIGIT = r"\d+"
_WINDOW_COUNT_NOUNS = (
    "touchdowns",
    "touchdown",
    "TDs",
    "TD",
    "field[ \t]+goals",
    "field[ \t]+goal",
    "scores",
    "score",
    "yards",
    "yard",
    "sacks",
    "sack",
    "points",
    "point",
    "takeaways",
    "takeaway",
    "catches",
    "catch",
    "carries",
    "carry",
    "interceptions",
    "interception",
    "fumbles",
    "fumble",
    "turnovers",
    "turnover",
    "receptions",
    "reception",
    "rushes",
    "rush",
    "completions",
    "completion",
)
_WINDOW_SCORING_COUNT = re.compile(
    r"(?<!:)(?<![\w-])("
    + "|".join(_WINDOW_COUNT_NUMBER_WORDS)
    + r"|"
    + _WINDOW_COUNT_DIGIT
    + r")"
    r"[ \t]+"
    r"([A-Za-z][A-Za-z .’-]{0,24}?)?[ \t]*"
    r"("
    + "|".join(_WINDOW_COUNT_NOUNS)
    + r")\b",
    re.IGNORECASE,
)


def _scoring_plays_verifiable(recap: dict | None) -> bool:
    """False when the gate cannot assign ESPN scoring plays to a half."""
    if recap is None:
        return False
    if not isinstance(recap, dict):
        return False
    if "scoringPlays" not in recap:
        return False
    plays = recap["scoringPlays"]
    if not isinstance(plays, list):
        return False
    for play in plays:
        if not isinstance(play, dict):
            return False
        if _play_quarter(play) is None:
            return False
    return True


def _window_kind_token(raw: str) -> str:
    token = re.sub(r"\s+", " ", (raw or "").lower()).strip()
    if token in {
        "yards",
        "yard",
        "sacks",
        "sack",
        "points",
        "point",
        "takeaways",
        "takeaway",
        "catches",
        "catch",
        "carries",
        "carry",
        "interceptions",
        "interception",
        "fumbles",
        "fumble",
        "turnovers",
        "turnover",
        "receptions",
        "reception",
        "rushes",
        "rush",
        "completions",
        "completion",
    }:
        return "unverifiable"
    if token in {"touchdown", "touchdowns"} or token in {"td", "tds"}:
        return "td"
    if token.startswith("field"):
        return "fg"
    if token in {"score", "scores"}:
        return "score"
    return "unverifiable"


def _window_official_count(
    recap: dict | None, kind: str, team: str, quarters: frozenset
) -> int:
    if kind == "score":
        td = official_count_by_team(recap, "td", quarters=quarters)
        fg = official_count_by_team(recap, "fg", quarters=quarters)
        if not team:
            return sum(td.values()) + sum(fg.values())
        return td.get(team, 0) + fg.get(team, 0)
    counts = official_count_by_team(recap, kind, quarters=quarters)
    if not team:
        return sum(counts.values())
    return counts.get(team, 0)


def _windows_in_sentence(sentence: str) -> list[tuple[str, frozenset | None]]:
    hits: list[tuple[str, frozenset | None]] = []
    for name, pattern, quarters in _WINDOW_SPECS:
        if pattern.search(sentence):
            hits.append((name, quarters))
    return hits


def _gap_between(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    if a_end <= b_start:
        return b_start - a_end
    if b_end <= a_start:
        return a_start - b_end
    return 0


def _hits_for_count(folded: str, match) -> list[tuple[str, frozenset | None]]:
    """Windows that actually bind this count, not a later timestamp in the sentence."""
    span_start = max(0, match.start() - _COUNT_WINDOW_RADIUS)
    span_end = min(len(folded), match.end() + _COUNT_WINDOW_RADIUS)
    span = folded[span_start:span_end]
    hits: list[tuple[str, frozenset | None]] = []
    for name, pattern, quarters in _WINDOW_SPECS:
        max_gap = 12 if name == "fourth_quarter" else _COUNT_WINDOW_RADIUS
        for window_match in pattern.finditer(span):
            abs_start = span_start + window_match.start()
            abs_end = span_start + window_match.end()
            gap = _gap_between(match.start(), match.end(), abs_start, abs_end)
            if gap <= max_gap:
                hits.append((name, quarters))
                break
    return hits


def _count_is_negated(sentence: str, start: int) -> bool:
    lead = sentence[:start]
    return bool(re.search(r"\b(?:never|not)\b", lead, re.I))


_COUNT_WINDOW_RADIUS = 96
_SCORING_YARD_LIST = re.compile(
    r"\b(?:touchdowns?|TDs?|scores?|field[ \t]+goals?)\s+of\b",
    re.I,
)


def _is_scoring_play_yardage(sentence: str, match) -> bool:
    """Play yardage ('lost six yards', 'touchdowns of 1, 2, and 6 yards')."""
    chunk = sentence[max(0, match.start() - 48) : match.end()]
    if _SCORING_YARD_LIST.search(chunk):
        return True
    lead = sentence[max(0, match.start() - 12) : match.start()]
    return bool(re.search(r"\b(?:lost|gained)\s+$", lead, re.I))


def _window_where_label(quarters: frozenset | None) -> str:
    if quarters == frozenset({_WINDOW_QUARTER_4}):
        return "in the fourth quarter"
    if quarters == frozenset({_WINDOW_QUARTER_3}):
        return "in the third quarter"
    return "after halftime"


def _check_window_scoring_counts(
    text: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> list[str]:
    """Flag TD/FG/score counts bound to a half window when ESPN disagrees.

    Fail closed: a window-bound count with no verifiable scoringPlays /
    quarters, bound only to the unmapped phrase 'after a score', or a
    window-bound count noun ESPN cannot split by half (yards/sacks/points/
    takeaways), flags.
    """
    if not text:
        return []
    recap_for_aliases = recap if isinstance(recap, dict) else None
    aliases = _team_aliases(last_game, recap_for_aliases, schedule)
    issues: list[str] = []
    seen: set[str] = set()
    for sentence in _split_sentences(text):
        folded = _fold_window_text(sentence)
        for match in _WINDOW_SCORING_COUNT.finditer(folded):
            if _count_is_negated(folded, match.start()):
                continue
            hits = _hits_for_count(folded, match)
            if not hits:
                continue
            mapped_quarters = [q for _, q in hits if q is not None]
            unmapped_only = bool(hits) and not mapped_quarters
            quarters: frozenset | None = frozenset()
            for qset in mapped_quarters:
                quarters = quarters | qset
            claimed = _parse_count_word(match.group(1))
            if claimed is None:
                continue
            captured = _count_captured_team((match.group(2) or "").strip(), aliases)
            if captured is None:
                continue
            team = captured
            kind = _window_kind_token(match.group(3))
            snippet = match.group(0)
            if kind == "unverifiable" and _is_scoring_play_yardage(folded, match):
                continue
            key = f"{folded}|{snippet}|{kind}|{team}"
            if key in seen:
                continue
            seen.add(key)
            who = team or "team"
            noun = (match.group(3) or "count").strip()
            if kind == "unverifiable" or unmapped_only:
                issues.append(
                    f"window-bound {who} {noun} count {claimed} cannot be "
                    f"verified against ESPN scoring plays ({snippet!r})"
                )
                continue
            label = {"td": "touchdown", "fg": "field-goal", "score": "score"}[kind]
            if not _scoring_plays_verifiable(recap):
                issues.append(
                    f"window-bound {who} {label} count {claimed} cannot be "
                    f"verified against ESPN scoring plays ({snippet!r})"
                )
                continue
            official = _window_official_count(recap, kind, team, quarters)
            if claimed == official:
                continue
            where = _window_where_label(quarters)
            issues.append(
                f"window-bound {who} {label} count {claimed} disagrees with "
                f"ESPN {official} {where} ({snippet!r})"
            )
    return issues


def _check_part_of_day(
    text: str, last_game: dict | None, recap: dict | None = None
) -> list[str]:
    part = collect.kickoff_part_of_day((last_game or {}).get("date") or "")
    if part not in _DAYTIME or not text:
        return []
    prior_labels = _prior_game_labels(recap)
    issues = []
    seen: set[str] = set()
    for match in _NIGHT_WORD.finditer(text):
        sentence = _sentence_at(text, match.start())
        low = sentence.lower()
        if _NIGHT_IDIOM.search(low):
            continue
        if prior_labels and any(
            re.search(rf"\b{re.escape(lab)}\b", low) for lab in prior_labels
        ):
            continue
        if _foreign_team_sentence(sentence, last_game, recap):
            continue
        about_this = bool(_NIGHT_THIS_GAME.search(low))
        if not about_this:
            continue
        snippet = match.group(0)
        key = snippet.lower()
        if key in seen:
            continue
        seen.add(key)
        issues.append(
            f"kickoff is {part}; do not write {snippet!r} about the game"
        )
    return issues


_FOREIGN_TEAMS = frozenset(
    {
        "chargers",
        "lac",
        "bills",
        "ravens",
        "bengals",
        "browns",
        "steelers",
        "texans",
        "colts",
        "jaguars",
        "titans",
        "broncos",
        "raiders",
        "patriots",
        "jets",
        "dolphins",
        "eagles",
        "cowboys",
        "giants",
        "commanders",
        "bears",
        "lions",
        "packers",
        "vikings",
        "falcons",
        "panthers",
        "saints",
        "buccaneers",
        "cardinals",
        "rams",
        "49ers",
        "seahawks",
    }
)


def _foreign_team_sentence(
    sentence: str, last_game: dict | None, recap: dict | None
) -> bool:
    """True when the sentence is about some other club, not this tape."""
    low = (sentence or "").lower()
    known = {"kc", "chiefs", "kansas"}
    for token in re.findall(r"[A-Za-z]+", (last_game or {}).get("opponent") or ""):
        if len(token) >= 3:
            known.add(token.lower())
    opp = ((recap or {}).get("oppAbbr") or "").strip().lower()
    if opp:
        known.add(opp)
    known |= _prior_game_labels(recap)
    hits = [name for name in _FOREIGN_TEAMS if re.search(rf"\b{re.escape(name)}\b", low)]
    if not hits:
        return False
    return not any(name in known for name in hits)


def _check_echoed_instructions(text: str) -> list[str]:
    if not text:
        return []
    issues = []
    seen: set[str] = set()
    for match in _ECHO_INSTRUCTION.finditer(text):
        snippet = match.group(0)
        key = snippet.lower()
        if key in seen:
            continue
        seen.add(key)
        issues.append(f"echoed writer instruction ({snippet!r})")
    return issues


def _git_name_only(args: list[str], root) -> list[str] | None:
    try:
        out = subprocess.check_output(
            ["git", *args],
            cwd=root,
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return [
        line.strip().replace("\\", "/")
        for line in out.splitlines()
        if line.strip()
    ]


def _rev_exists(root, ref: str) -> bool:
    try:
        subprocess.check_output(
            ["git", "rev-parse", "--verify", ref],
            cwd=root,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def _diff_base(root) -> str | None:
    """develop tip for PR diffs. Fetch if missing; None if still unknown."""
    override = (os.environ.get("NARRATIVE_DIFF_BASE") or "").strip()
    if override:
        return override
    for candidate in ("origin/develop", "develop"):
        if _rev_exists(root, candidate):
            return candidate
    try:
        subprocess.check_output(
            ["git", "fetch", "--no-tags", "origin", "develop"],
            cwd=root,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    for candidate in ("origin/develop", "develop"):
        if _rev_exists(root, candidate):
            return candidate
    return None


def changed_edition_paths(
    *, root=None, base: str | None = None
) -> set[str] | None:
    """Edition files that differ in this PR, commit, or worktree.

    None means git could not say (missing develop, failed diff). Callers
    must not treat that as an empty change set or grandfather.
    """
    root = config.REPO_ROOT if root is None else root
    resolved = (base or "").strip() or _diff_base(root)
    if not resolved:
        return None
    triple = _git_name_only(
        ["diff", "--name-only", f"{resolved}...HEAD", "--", *_EDITION_DIFF_PATHS],
        root,
    )
    two_dot = _git_name_only(
        ["diff", "--name-only", resolved, "--", *_EDITION_DIFF_PATHS],
        root,
    )
    if triple is None and two_dot is None:
        return None
    found = set(triple or ()) | set(two_dot or ())
    for extra in (
        ["diff", "--name-only", "--", *_EDITION_DIFF_PATHS],
        ["diff", "--cached", "--name-only", "--", *_EDITION_DIFF_PATHS],
    ):
        rows = _git_name_only(extra, root)
        if rows:
            found.update(rows)
    return found


def edition_content_changed(
    name: str | None,
    narrative: dict | None,
    *,
    changed_paths: set[str] | None = None,
    live_slug: str | None = None,
    root=None,
    base: str | None = None,
) -> bool | None:
    """True when this edition's files changed in the PR or commit being checked."""
    paths = changed_paths
    if paths is None:
        paths = changed_edition_paths(root=root, base=base)
        if paths is None:
            return None
    posix = {item.replace("\\", "/") for item in paths}
    filename = (name or "").strip()
    slug = str((narrative or {}).get("slug") or "").strip()
    if filename and (
        filename in posix or f"data/narrative_editions/{filename}" in posix
    ):
        return True
    if slug and f"data/narrative_editions/{slug}.json" in posix:
        return True
    if "data/narrative.json" in posix and live_slug:
        if filename == f"{live_slug}.json" or slug == live_slug:
            return True
    return False


def _parse_generated_at(value) -> datetime | None:
    """Parse an edition stamp to UTC. None if missing or unreadable."""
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


def _fact_checker_notes_enabled(
    narrative: dict | None, *, changed: bool | None = None
) -> bool:
    """True unless this is an untouched archive stamped strictly before the leak."""
    if changed is True:
        return True
    stamp = _parse_generated_at((narrative or {}).get("generatedAt"))
    if stamp is None:
        return True
    if changed is False and stamp < _FACT_CHECKER_NOTE_BEFORE:
        return False
    return True


def _is_meta_note_sentence(sentence: str) -> bool:
    """True for a known process-vs-tape leak or a tight referent+hedge pair."""
    if not sentence or not sentence.strip():
        return False
    if _FACT_CHECKER_NOTE.search(sentence):
        return True
    return bool(_META_REFERENT.search(sentence) and _META_HEDGE.search(sentence))


def _meta_note_snippet(sentence: str) -> str:
    match = _FACT_CHECKER_NOTE.search(sentence) or _META_REFERENT.search(sentence)
    return match.group(0) if match else sentence.strip()[:48]


def _check_fact_checker_notes(
    text: str,
    narrative: dict | None = None,
    *,
    changed: bool | None = None,
) -> list[str]:
    if not text or not _fact_checker_notes_enabled(narrative, changed=changed):
        return []
    issues = []
    seen: set[str] = set()
    for sentence in _split_sentences(text):
        if not _is_meta_note_sentence(sentence):
            continue
        snippet = _meta_note_snippet(sentence)
        key = " ".join(sentence.lower().split())
        if key in seen:
            continue
        seen.add(key)
        issues.append(
            f"fact-checker note leaked ({snippet!r}): {sentence.strip()}"
        )
    return issues


def leaked_note_issues(
    narrative: dict | None, *, changed: bool | None = None
) -> list[str]:
    """Fact-checker asides still present in published edition prose."""
    return _check_fact_checker_notes(
        edition_text(narrative), narrative, changed=changed
    )


def _unknown_scorer_check_enabled(
    narrative: dict | None, *, changed: bool | None = None
) -> bool:
    """True unless this is an untouched archive stamped at or before cutoff."""
    if changed is True:
        return True
    stamp = _parse_generated_at((narrative or {}).get("generatedAt"))
    if stamp is None:
        return True
    if stamp <= _UNKNOWN_SCORER_BEFORE:
        return False
    return True


_ANON_WORDS = frozenset(
    {
        "unknown",
        "unnamed",
        "unassigned",
        "uncredited",
        "unattributed",
        "unidentified",
        "anonymous",
        "mystery",
        "blank",
    }
)
_ROLE_HEADS = frozenset(
    {
        "kicker",
        "kickers",
        "scorer",
        "scorers",
        "name",
        "names",
        "identity",
        "identities",
        "credit",
        "credits",
    }
)
_SCORE_HEADS = frozenset(
    {
        "kick",
        "kicks",
        "make",
        "makes",
        "touchdown",
        "touchdowns",
        "td",
        "tds",
        "score",
        "scores",
        "goal",
        "goals",
    }
)
_SOURCE_HEADS = frozenset(
    {
        "table",
        "wire",
        "summary",
        "feed",
        "sheet",
        "row",
        "rows",
        "data",
        "source",
        "sources",
    }
)
_CREDIT_VERBS = frozenset(
    {
        "name",
        "names",
        "named",
        "naming",
        "credit",
        "credits",
        "credited",
        "crediting",
        "identify",
        "identifies",
        "identified",
        "identifying",
        "attribute",
        "attributes",
        "attributed",
        "attributing",
        "assign",
        "assigns",
        "assigned",
        "assigning",
        "list",
        "lists",
        "listed",
        "listing",
        "specify",
        "specifies",
        "specified",
        "specifying",
        "record",
        "records",
        "recorded",
        "recording",
        "know",
        "knows",
        "known",
        "knowing",
        "confirm",
        "confirms",
        "confirmed",
        "confirming",
        "tell",
        "tells",
        "told",
        "telling",
        "disclose",
        "discloses",
        "disclosed",
        "disclosing",
    }
)
_STATIVE_CREDIT_VERBS = frozenset(
    {
        "give",
        "gives",
        "given",
        "giving",
        "provide",
        "provides",
        "provided",
        "providing",
        "attach",
        "attaches",
        "attached",
        "attaching",
        "include",
        "includes",
        "included",
        "including",
        "show",
        "shows",
        "shown",
        "showing",
    }
)
_ALL_CREDIT_VERBS = _CREDIT_VERBS | _STATIVE_CREDIT_VERBS
_IDENTITY_NOUNS = frozenset(
    {"name", "names", "identity", "identities", "credit", "credits"}
)
_PERSON_NOUNS = frozenset(
    {"kicker", "kickers", "scorer", "scorers", "player", "players"}
)
_LISTING_VERBS = frozenset(
    {
        "list",
        "lists",
        "listed",
        "listing",
        "name",
        "names",
        "named",
        "naming",
        "credit",
        "credits",
        "credited",
        "crediting",
        "identify",
        "identifies",
        "identified",
        "identifying",
    }
)
_RECORD_VERBS = frozenset({"record", "records", "recorded", "recording"})
_GIVE_VERBS = frozenset({"give", "gives", "given", "giving"})
_PROVIDE_VERBS = frozenset({"provide", "provides", "provided", "providing"})
_SHOW_VERBS = frozenset({"show", "shows", "shown", "showing"})
_KNOW_VERBS = frozenset({"know", "knows", "known", "knowing"})
_CONFIRM_VERBS = frozenset({"confirm", "confirms", "confirmed", "confirming"})
_NAME_VERBS = frozenset({"name", "names", "named", "naming"})
_LIST_VERBS = frozenset({"list", "lists", "listed", "listing"})
_IDENTIFY_VERBS = frozenset(
    {"identify", "identifies", "identified", "identifying"}
)
_CREDIT_ACT_VERBS = frozenset({"credit", "credits", "credited", "crediting"})
_ATTRIBUTE_VERBS = frozenset(
    {"attribute", "attributes", "attributed", "attributing"}
)
_ASSIGN_VERBS = frozenset({"assign", "assigns", "assigned", "assigning"})
_SPECIFY_VERBS = frozenset({"specify", "specifies", "specified", "specifying"})
_TELL_VERBS = frozenset({"tell", "tells", "told", "telling"})
_DISCLOSE_VERBS = frozenset(
    {"disclose", "discloses", "disclosed", "disclosing"}
)
_ATTACH_VERBS = frozenset({"attach", "attaches", "attached", "attaching"})
_INCLUDE_VERBS = frozenset({"include", "includes", "included", "including"})
_CREDIT_PARTICIPLES = frozenset(
    {
        "named",
        "listed",
        "identified",
        "credited",
        "assigned",
        "given",
        "specified",
        "provided",
        "attached",
        "recorded",
        "shown",
        "known",
        "confirmed",
        "told",
        "disclosed",
        "included",
        "attributed",
    }
)
_ABSENCE_STATIVE = frozenset({"missing", "absent", "omitted", "blank", "mystery"})
_COPULA = frozenset(
    {
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "remains",
        "remain",
        "stays",
        "stay",
        "left",
        "has",
        "have",
        "had",
    }
)
_NEG_TOKENS = frozenset(
    {
        "not",
        "never",
        "no",
        "without",
        "don't",
        "doesn't",
        "didn't",
        "isn't",
        "aren't",
        "wasn't",
        "weren't",
        "can't",
        "cannot",
        "couldn't",
        "won't",
        "wouldn't",
        "dont",
        "doesnt",
        "didnt",
        "isnt",
        "arent",
        "wasnt",
        "werent",
        "cant",
        "couldnt",
    }
)
_SCORING_VERBS = frozenset(
    {"kicked", "kick", "scored", "score", "made", "make", "makes"}
)
_MODALS = frozenset(
    {
        "can",
        "could",
        "will",
        "would",
        "may",
        "might",
        "must",
        "should",
        "shall",
        "do",
        "does",
        "did",
    }
)
_QUANTIFIERS = frozenset(
    {
        "either",
        "both",
        "all",
        "any",
        "each",
        "every",
        "some",
        "many",
        "few",
        "several",
        "no",
        "other",
        "another",
        "such",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
    }
)
_CONJUNCTIONS = frozenset({"and", "or", "nor"})
_SUBORDINATORS = frozenset(
    {"who", "which", "that", "because", "while", "when", "but"}
)
_AUX_CHAIN = _COPULA | _MODALS
_ADVERBS = frozenset(
    {
        "never",
        "not",
        "still",
        "also",
        "just",
        "even",
        "only",
        "then",
        "already",
        "always",
        "actually",
        "simply",
        "really",
        "later",
        "quickly",
        "immediately",
        "eventually",
        "recently",
        "suddenly",
        "finally",
        "nearly",
        "almost",
        "ever",
        "yet",
        "so",
        "too",
        "soon",
        "once",
        "again",
    }
)
_PARTICLES = frozenset(
    {
        "up",
        "out",
        "off",
        "down",
        "away",
        "back",
        "in",
        "on",
        "through",
        "over",
        "around",
    }
)
_IRREGULAR_PAST = frozenset(
    {
        "hit",
        "found",
        "caught",
        "made",
        "came",
        "went",
        "took",
        "got",
        "ran",
        "won",
        "lost",
        "led",
        "held",
        "set",
        "put",
        "cut",
        "let",
        "beat",
        "beaten",
        "threw",
        "thrown",
        "chose",
        "drove",
        "rode",
        "wrote",
        "broke",
        "stole",
        "wore",
        "tore",
        "bit",
        "hid",
        "shot",
        "stuck",
        "struck",
        "swung",
        "hung",
        "dug",
        "fed",
        "met",
        "sat",
        "stood",
        "sold",
        "told",
        "felt",
        "kept",
        "left",
        "slept",
        "swept",
        "bought",
        "brought",
        "fought",
        "thought",
        "taught",
        "sought",
        "became",
        "began",
        "bent",
        "bound",
        "bled",
        "blew",
        "built",
        "dealt",
        "drew",
        "drank",
        "ate",
        "fell",
        "flew",
        "forgot",
        "froze",
        "gave",
        "grew",
        "heard",
        "knew",
        "laid",
        "lent",
        "lit",
        "meant",
        "paid",
        "said",
        "saw",
        "seen",
        "sent",
        "shook",
        "shone",
        "shut",
        "sang",
        "sank",
        "slid",
        "spoke",
        "spent",
        "swam",
        "swore",
        "understood",
        "woke",
        "did",
        "had",
        "was",
        "were",
        "been",
        "got",
        "given",
        "done",
        "gone",
        "taken",
        "come",
        "become",
        "shown",
        "known",
    }
)
_KNOW_DISCLOSE = frozenset(
    {
        "clear",
        "told",
        "tell",
        "know",
        "knows",
        "known",
        "knowing",
        "said",
        "say",
        "disclosed",
        "shown",
        "show",
        "identified",
        "identify",
        "unclear",
    }
)
_PREP = frozenset(
    {
        "of",
        "on",
        "in",
        "at",
        "for",
        "to",
        "from",
        "with",
        "by",
        "as",
        "after",
        "before",
        "about",
        "into",
        "onto",
        "over",
        "under",
        "through",
        "against",
        "vs",
        "versus",
    }
)
_DETS = frozenset(
    {"the", "a", "an", "this", "that", "these", "those", "its", "his", "her", "their"}
)
_NP_STOP = _PREP | _COPULA | _NEG_TOKENS | frozenset(
    {"who", "that", "which", "and", "but", "or", "so"}
)
_CREDIT_MODIFIERS = frozenset({"named", "listed", "credited", "identified"})
# Prenominal ordinals/adjectives before a past-participle score modifier
# ("the second made field goal"). Mutant G9 returns an empty set.
_USC_ORDINALS = frozenset(
    {
        "first",
        "second",
        "third",
        "fourth",
        "fifth",
        "sixth",
        "seventh",
        "eighth",
        "ninth",
        "tenth",
        "last",
        "next",
        "final",
        "opening",
    }
)
_USC_PRENOMINAL_ADJ = frozenset(
    {
        "late",
        "winning",
        "earlier",
        "converted",
        "scored",
        "disputed",
        "overturned",
        "reviewed",
        "controversial",
        "longest",
    }
)


def _usc_prenominal_mods() -> frozenset:
    """Ordinals and adjectives that sit before a participle score modifier."""
    return _USC_ORDINALS | _USC_PRENOMINAL_ADJ


_PERSON_MOD_SKIP = _DETS | _PREP | _SCORE_HEADS | _SOURCE_HEADS | frozenset(
    {
        "either",
        "both",
        "team",
        "teams",
        "made",
        "yard",
        "yards",
        "yd",
        "yds",
        "those",
        "these",
        "his",
        "her",
        "their",
        "kansas",
        "city",
        "chiefs",
        "scoring",
        "box",
        "field",
    }
)
_STRONG_LAST_GAME_SCORE = re.compile(
    r"\b(?:made|scored|kicked)\b"
    r"|\b\d{1,2}(?:-yard|\s+yards?)\b"
    r"|\bQ[1-5]\s+\d{1,2}:\d{2}\b"
    r"|\bscoring (?:table|wire|rows?)\b"
    r"|\bthose (?:makes|rows|kicks)\b"
    r"|\bmade kicks\b"
    r"|\bbox score\b",
    re.IGNORECASE,
)
_WEAK_LAST_GAME_SCORE = re.compile(
    r"\b(?:field[- ]goals?|touchdowns?)\b",
    re.IGNORECASE,
)
_FUTURE_KICKER_CONTEXT = re.compile(
    r"\b(?:upcoming|next week|next game|will kick|going to kick)\b"
    r"|\bthis (?:edition|preview)\b"
    r"|\bfor next week\b",
    re.IGNORECASE,
)
_AGAINST_TEAM = re.compile(
    r"\b(?:against|vs\.?|versus)\s+",
    re.IGNORECASE,
)
_CLAIM_YARDS = re.compile(
    r"\b(\d{1,2})(?:-yard|\s+yards?)\b"
    r"|\b(\d{1,2})-(?=\s+and\s+\d{1,2}-yard\b)"
    r"|\b(\d{1,2})(?=\s+and\s+\d{1,2}\s+yards?\b)",
    re.IGNORECASE,
)
_CLAIM_CLOCK = re.compile(r"\bQ([1-5])\s+(\d{1,2}:\d{2})\b", re.IGNORECASE)
_CLAIM_CLAUSE = re.compile(r",\s+(?:and|but)\s+|;\s+|—\s+")
_KICKER_OR_FG = re.compile(
    r"\b(?:kicker|kickers|field[- ]goals?|made kicks?|those makes|kicks)\b",
    re.IGNORECASE,
)
_TOUCHDOWN_CLAIM = re.compile(
    r"\b(?:touchdowns?|t[.]?d[.]?s?)\b",
    re.IGNORECASE,
)
_GENERIC_SCORER_CLAIM = re.compile(
    r"\b(?:scorers?|scoring (?:table|wire|rows?)|those rows)\b",
    re.IGNORECASE,
)


def _claim_yardages(text: str) -> set[int]:
    out: set[int] = set()
    for hit in _CLAIM_YARDS.findall(text or ""):
        parts = hit if isinstance(hit, tuple) else (hit,)
        for part in parts:
            if part:
                out.add(int(part))
    return out


def _unknown_scorer_clauses(sentence: str) -> list[str]:
    clauses = [p.strip() for p in _CLAIM_CLAUSE.split(sentence) if p.strip()]
    return clauses or [sentence]


def _play_matches_hints(play: dict, yards: set[int], clocks: set[tuple]) -> bool:
    py = _play_yards(play)
    pq = play.get("quarter")
    pc = str(play.get("clock") or "").strip()
    try:
        pq_i = int(pq)
    except (TypeError, ValueError):
        pq_i = None
    clock_hit = bool(clocks) and (pq_i, pc) in clocks
    yard_hit = bool(yards) and py in yards
    if yards and clocks:
        return yard_hit or clock_hit
    if yards:
        return yard_hit
    if clocks:
        return clock_hit
    return True


def _refers_to_last_game_score(sentence: str) -> bool:
    """True when the sentence points at a completed last-game score."""
    if _STRONG_LAST_GAME_SCORE.search(sentence or ""):
        return True
    if _WEAK_LAST_GAME_SCORE.search(sentence or "") and not _FUTURE_KICKER_CONTEXT.search(
        sentence or ""
    ):
        return True
    return False


def _usc_norm(tok: str) -> str:
    t = (tok or "").lower().replace("’", "'").replace("`", "'")
    if t.endswith("'s"):
        t = t[:-2]
    elif t.endswith("s'"):
        t = t[:-1]
    return t.rstrip("'")


def _usc_tokens(text: str) -> list[str]:
    out = []
    for raw in re.findall(r"[A-Za-z0-9']+", text or ""):
        tok = _usc_norm(raw)
        if tok:
            out.append(tok)
    return out


def _usc_player_who_scored(tokens: list[str]) -> bool:
    for i, tok in enumerate(tokens):
        if tok not in {"player", "players"}:
            continue
        rest = tokens[i + 1 : i + 4]
        if rest and rest[0] == "who" and any(v in _SCORING_VERBS for v in rest[1:]):
            return True
    return False


def _usc_head_kind(np: list[str]) -> str | None:
    toks = [t for t in np if t and t not in _DETS]
    if not toks:
        return None
    if _usc_player_who_scored(toks):
        return "role"
    if len(toks) >= 2 and toks[-2] == "field" and toks[-1] in {"goal", "goals"}:
        return "score"
    if len(toks) >= 2 and toks[-2] == "box" and toks[-1] == "score":
        return "source"
    if toks[-1] in _ROLE_HEADS:
        return "role"
    if toks[-1] in _SCORE_HEADS:
        return "score"
    if toks[-1] in _SOURCE_HEADS:
        return "source"
    return None


def _usc_has_role(tokens: list[str]) -> bool:
    return any(t in _ROLE_HEADS for t in tokens) or _usc_player_who_scored(tokens)


def _usc_has_score(tokens: list[str]) -> bool:
    for i, tok in enumerate(tokens):
        if tok in _SCORE_HEADS:
            return True
        if tok == "field" and i + 1 < len(tokens) and tokens[i + 1] in {"goal", "goals"}:
            return True
    return False


def _usc_has_source(tokens: list[str]) -> bool:
    for i, tok in enumerate(tokens):
        if tok in _SOURCE_HEADS or tok == "recap":
            return True
        if tok == "box" and i + 1 < len(tokens) and tokens[i + 1] == "score":
            return True
        if tok == "scoring" and i + 1 < len(tokens) and tokens[i + 1] in (
            _SOURCE_HEADS | {"score"}
        ):
            return True
    return False


def _usc_np_after(tokens: list[str], start: int, limit: int = 4) -> list[str]:
    np: list[str] = []
    for tok in tokens[start : start + limit + 2]:
        if tok in _NP_STOP:
            break
        if np and tok in _DETS:
            break
        np.append(tok)
        if len(np) >= limit:
            break
    return np


def _usc_skip_mods(tokens: list[str]) -> list[str]:
    out: list[str] = []
    started = False
    for tok in tokens:
        if not started and tok in _DETS | _CREDIT_MODIFIERS:
            continue
        started = True
        out.append(tok)
    return out


def _usc_starts_with_role(tokens: list[str]) -> bool:
    rest = _usc_skip_mods(tokens)
    if not rest:
        return False
    if rest[0] in _ROLE_HEADS or rest[0] in {"player", "players"}:
        return True
    return _usc_head_kind(rest[:4]) == "role"


def _usc_after_person_mods(tokens: list[str], person_i: int) -> int:
    i = person_i + 1
    if i < len(tokens) and tokens[i] in _PREP:
        return _usc_consume_pp_chain(tokens, i)
    while i < len(tokens) and (tokens[i] in _PERSON_MOD_SKIP or tokens[i].isdigit()):
        i += 1
    return i


def _usc_reduced_passive_shape(tokens: list[str], verb_i: int) -> bool:
    """Credit participle with no NP object: end, preposition, or copula next."""
    if verb_i >= len(tokens) or tokens[verb_i] not in _CREDIT_PARTICIPLES:
        return False
    nxt = verb_i + 1
    return nxt >= len(tokens) or tokens[nxt] in _PREP | _COPULA


def _usc_past_tense_shape(tok: str) -> bool:
    if tok in _IRREGULAR_PAST:
        return True
    return len(tok) > 3 and tok.endswith("ed")


def _usc_takes_object_or_particle(tokens: list[str], i: int) -> bool:
    if i + 1 >= len(tokens):
        return False
    nxt = tokens[i + 1]
    if nxt in _DETS or nxt in _QUANTIFIERS or nxt.isdigit():
        return True
    return nxt in _PARTICLES


def _usc_np_object_follows(tokens: list[str], i: int) -> bool:
    """True when tokens[i] is followed by a determiner, quantifier, or number."""
    if i + 1 >= len(tokens):
        return False
    nxt = tokens[i + 1]
    return nxt in _DETS or nxt in _QUANTIFIERS or nxt.isdigit()


def _usc_consume_np(tokens: list[str], i: int) -> int:
    """Consume a noun phrase. A word after a prep or determiner is a noun."""
    last_was_func = True
    saw_content = False
    while i < len(tokens):
        tok = tokens[i]
        if tok in _DETS or tok in _QUANTIFIERS or tok.isdigit():
            last_was_func = True
            i += 1
            continue
        if tok in _usc_prenominal_mods():
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if nxt not in _DETS and nxt not in _QUANTIFIERS and not nxt.isdigit():
                last_was_func = True
                i += 1
                continue
        if tok == "of":
            last_was_func = True
            i += 1
            continue
        if tok in _CONJUNCTIONS:
            break
        if last_was_func:
            saw_content = True
            last_was_func = False
            i += 1
            continue
        if tok in _PREP or tok in _COPULA or tok in _MODALS:
            break
        if tok in _ADVERBS:
            break
        if saw_content and _usc_np_object_follows(tokens, i):
            break
        if saw_content and _usc_past_tense_shape(tok):
            prev = tokens[i - 1] if i > 0 else ""
            if prev in _SCORE_HEADS or prev in _usc_prenominal_mods():
                i += 1
                last_was_func = False
                continue
            break
        i += 1
    return i


def _usc_consume_prep_complement(
    tokens: list[str], i: int, prep: str, *, clausal: bool = False
) -> int:
    i = _usc_consume_np(tokens, i)
    if clausal and prep in {"after", "before"} and i < len(tokens):
        tok = tokens[i]
        if tok not in _PREP | _COPULA | _MODALS | _CONJUNCTIONS:
            if _usc_past_tense_shape(tok) or _usc_takes_object_or_particle(tokens, i):
                i += 1
                i = _usc_consume_np(tokens, i)
    return i


def _usc_consume_pp_chain(
    tokens: list[str], i: int, *, clausal: bool = False
) -> int:
    """Consume prepositional complements, including and/or/nor-linked NPs."""
    while i < len(tokens):
        if tokens[i] in _PREP:
            prep = tokens[i]
            i += 1
            i = _usc_consume_prep_complement(tokens, i, prep, clausal=clausal)
            continue
        if tokens[i] not in _CONJUNCTIONS:
            break
        nxt = i + 1
        if nxt >= len(tokens):
            return nxt
        if tokens[nxt] in _PREP:
            i = nxt
            continue
        if (
            tokens[nxt] in _DETS
            or tokens[nxt] in _QUANTIFIERS
            or tokens[nxt].isdigit()
        ):
            i = _usc_consume_np(tokens, nxt)
            continue
        if tokens[nxt] in _COPULA | _MODALS:
            break
        if _usc_past_tense_shape(tokens[nxt]) and _usc_takes_object_or_particle(
            tokens, nxt
        ):
            break
        i = _usc_consume_np(tokens, nxt)
    return i


def _usc_after_reduced_modifier(tokens: list[str], part_i: int) -> int:
    """Index after a reduced-passive participle and its PP complement."""
    return _usc_consume_pp_chain(tokens, part_i + 1, clausal=True)


def _usc_no_person_subject_position(tokens: list[str], person_i: int) -> bool:
    """True when 'no <person>' opens the clause, follows a conjunction, or a fronted adverbial."""
    k = person_i - 1
    while k >= 0 and tokens[k] in _DETS | _CREDIT_MODIFIERS:
        k -= 1
    if k < 0 or tokens[k] != "no":
        return False
    if k == 0:
        return True
    prev = tokens[k - 1]
    if prev in {"and", "but", "or", "so", "yet"}:
        return True
    if prev in _PREP:
        return False
    if prev in _COPULA | _ALL_CREDIT_VERBS | _MODALS:
        return False
    return True


def _usc_skip_aux_chain(tokens: list[str], i: int) -> int:
    """Advance past copula/modal/adverb/negation auxiliaries."""
    while i < len(tokens) and tokens[i] in _ADVERBS | _NEG_TOKENS | _AUX_CHAIN:
        i += 1
    return i


def _usc_aux_credit_at(tokens: list[str], i: int) -> bool:
    """True when tokens[i] starts a copula/aux credit, anon, or stative predicate."""
    if i >= len(tokens) or tokens[i] not in _AUX_CHAIN:
        return False
    j = _usc_skip_aux_chain(tokens, i + 1)
    return j < len(tokens) and (
        tokens[j] in _CREDIT_PARTICIPLES
        or tokens[j] in _ANON_WORDS
        or tokens[j] in _ABSENCE_STATIVE
    )


def _usc_later_aux_credit(tokens: list[str], start: int) -> bool:
    """True if a copula/aux credit predicate follows before a subordinator."""
    i = start
    while i < len(tokens):
        if tokens[i] in _SUBORDINATORS:
            return False
        if _usc_aux_credit_at(tokens, i):
            return True
        i += 1
    return False


def _usc_following_is_noncredit_predicate(tokens: list[str], i: int) -> bool:
    """True when a main predicate follows, and it is not a credit/anon/stative predicate."""
    while i < len(tokens) and tokens[i] in _ADVERBS:
        i += 1
    if i >= len(tokens):
        return False
    tok = tokens[i]
    if tok in _CONJUNCTIONS:
        return False
    if tok in _AUX_CHAIN:
        if _usc_aux_credit_at(tokens, i):
            return False
        if _usc_later_aux_credit(tokens, i + 1):
            return False
        return True
    if _usc_takes_object_or_particle(tokens, i):
        if _usc_later_aux_credit(tokens, i + 1):
            return False
        return True
    return False


def _usc_who_scored_clause(tokens: list[str]) -> bool:
    for i, tok in enumerate(tokens):
        if tok == "who" and any(v in _SCORING_VERBS for v in tokens[i + 1 : i + 4]):
            return True
    return False


def _usc_person_is_action_subject(tokens: list[str], person_i: int) -> bool:
    j = _usc_after_person_mods(tokens, person_i)
    if j >= len(tokens):
        return False
    if tokens[j] in _IDENTITY_NOUNS | _PREP:
        return False
    if tokens[j] in _AUX_CHAIN:
        return _usc_following_is_noncredit_predicate(tokens, j)
    if _usc_reduced_passive_shape(tokens, j):
        if not _usc_no_person_subject_position(tokens, person_i):
            return False
        k = _usc_after_reduced_modifier(tokens, j)
        return _usc_following_is_noncredit_predicate(tokens, k)
    nxt = person_i + 1
    if nxt < len(tokens) and tokens[nxt] in _PREP:
        if _usc_later_aux_credit(tokens, j):
            return False
    return True


def _usc_is_passive_verb(tokens: list[str], verb_i: int) -> bool:
    if _usc_reduced_passive_shape(tokens, verb_i):
        return True
    j = verb_i - 1
    while j >= 0 and tokens[j] in _NEG_TOKENS:
        j -= 1
    if j < 0:
        return False
    if tokens[j] in {"been", "being"}:
        return True
    have = {"has", "have", "had"}
    return tokens[j] in _COPULA and tokens[j] not in have


def _usc_person_is_agent_of(tokens: list[str], verb_i: int) -> bool:
    if _usc_is_passive_verb(tokens, verb_i):
        return False
    j = verb_i - 1
    while j >= 0 and tokens[j] in _NEG_TOKENS | _DETS | {
        "does",
        "do",
        "did",
        "been",
        "being",
        "has",
        "have",
        "had",
    }:
        j -= 1
    if j >= 0 and tokens[j] in _COPULA:
        return False
    return j >= 0 and tokens[j] in _PERSON_NOUNS


def _usc_object_after_verb(tokens: list[str], verb_i: int) -> list[str]:
    j = verb_i + 1
    while j < len(tokens) and tokens[j] in _DETS | {"no", "any", "not"}:
        j += 1
    if j < len(tokens) and tokens[j] in _PREP:
        return []
    return tokens[j:]


def _usc_object_is_identity(obj: list[str]) -> bool:
    if not obj:
        return True
    if obj[0] in _IDENTITY_NOUNS | _PERSON_NOUNS:
        return True
    if obj[0] == "who":
        return True
    return False


def _usc_credit_hit_is_identity(tokens: list[str], verb_i: int) -> bool:
    """True when this credit-verb occurrence is about scorer identity."""
    if _usc_is_passive_verb(tokens, verb_i) and _usc_who_scored_clause(
        tokens[:verb_i]
    ):
        return True
    if _usc_reduced_passive_shape(tokens, verb_i):
        p = verb_i - 1
        while p >= 0 and tokens[p] in _NEG_TOKENS | _DETS:
            p -= 1
        if p >= 0 and tokens[p] in _PERSON_NOUNS:
            if _usc_person_is_action_subject(tokens, p):
                return False
    verb = tokens[verb_i]
    obj = _usc_object_after_verb(tokens, verb_i)
    if verb in _RECORD_VERBS:
        if _usc_person_is_agent_of(tokens, verb_i):
            return False
        if _usc_has_source(tokens):
            return True
        if _usc_is_passive_verb(tokens, verb_i):
            left = tokens[:verb_i]
            return any(t in _PERSON_NOUNS | _IDENTITY_NOUNS for t in left)
        return False
    if verb in _GIVE_VERBS | _PROVIDE_VERBS:
        if not obj:
            return True
        return _usc_object_is_identity(obj)
    if verb in _SHOW_VERBS:
        if _usc_person_is_agent_of(tokens, verb_i):
            return False
        for j in range(verb_i + 1, min(len(tokens), verb_i + 7)):
            if tokens[j] in _PERSON_NOUNS and _usc_person_is_action_subject(tokens, j):
                return False
        if _usc_has_source(tokens):
            return _usc_object_is_identity(obj) or not obj
        return _usc_object_is_identity(obj)
    if verb in _KNOW_VERBS:
        rest = tokens[verb_i + 1 : verb_i + 4]
        if rest and rest[0] == "for":
            return False
        if "who" in tokens[max(0, verb_i - 2) : verb_i + 5]:
            return True
        return _usc_is_passive_verb(tokens, verb_i) or (
            _usc_has_role(tokens) and not _usc_person_is_agent_of(tokens, verb_i)
        )
    if verb in _CONFIRM_VERBS:
        window = tokens[verb_i : verb_i + 6]
        if "by" in window and any(t in {"name", "names"} for t in window):
            return True
        return _usc_object_is_identity(obj)
    if verb in (
        _NAME_VERBS
        | _LIST_VERBS
        | _IDENTIFY_VERBS
        | _CREDIT_ACT_VERBS
        | _ATTRIBUTE_VERBS
        | _ASSIGN_VERBS
        | _SPECIFY_VERBS
        | _TELL_VERBS
        | _DISCLOSE_VERBS
        | _ATTACH_VERBS
        | _INCLUDE_VERBS
    ):
        if _usc_person_is_agent_of(tokens, verb_i):
            return False
        return True
    return True


def _usc_has_identity_negated_credit(
    tokens: list[str], verbs: frozenset[str] | None = None
) -> bool:
    verbs = _CREDIT_VERBS if verbs is None else verbs
    fail = {"fail", "fails", "failed", "failing"}
    extra = {"naming", "identifying", "crediting", "listing"}
    for i, tok in enumerate(tokens):
        if tok not in _NEG_TOKENS and tok not in fail and tok not in {"nobody"}:
            continue
        window = tokens[i : i + 8]
        for offset, verb in enumerate(window):
            if verb not in verbs and verb not in extra:
                continue
            if _usc_credit_hit_is_identity(tokens, i + offset):
                return True
    return False


_CREDIT_STAT_OBJECTS = frozenset(
    {"miss", "misses", "sack", "sacks", "hit", "hits", "turnover", "turnovers"}
)


def _usc_credit_object_is_stat(tokens: list[str]) -> bool:
    stats = _CREDIT_STAT_OBJECTS
    for i, tok in enumerate(tokens):
        if tok not in _ALL_CREDIT_VERBS:
            continue
        window = tokens[i + 1 : i + 6]
        if any(w in stats for w in window) and not any(
            w in _ROLE_HEADS for w in window
        ):
            if "with" in window or "for" in window:
                return True
    return False


def _usc_credited_with_stat_object(tokens: list[str], part_i: int) -> bool:
    """True when this 'credited with/for' takes miss/sack/hit/turnover as its object."""
    if part_i >= len(tokens) or tokens[part_i] not in _CREDIT_ACT_VERBS:
        return False
    i = part_i + 1
    if i >= len(tokens) or tokens[i] not in {"with", "for"}:
        return False
    i += 1
    while i < len(tokens) and tokens[i] in _DETS | _QUANTIFIERS:
        i += 1
    return i < len(tokens) and tokens[i] in _CREDIT_STAT_OBJECTS


def _usc_has_negated_credit(
    tokens: list[str], verbs: frozenset[str] | None = None
) -> bool:
    verbs = _CREDIT_VERBS if verbs is None else verbs
    fail = {"fail", "fails", "failed", "failing"}
    for i, tok in enumerate(tokens):
        if tok not in _NEG_TOKENS and tok not in fail and tok not in {"nobody"}:
            continue
        window = tokens[i : i + 7]
        if any(v in verbs for v in window):
            return True
        if any(v in {"naming", "identifying", "crediting", "listing"} for v in window):
            return True
    return False


def _usc_skip_right_modifiers(tokens: list[str], index: int) -> int:
    i = index
    while i >= 0:
        tok = tokens[i]
        if tok in _DETS or tok.isdigit() or tok in {"yard", "yards", "yd", "yds"}:
            i -= 1
            continue
        if tok in _PREP:
            i -= 1
            continue
        if i >= 2 and tokens[i - 1] in _DETS and tokens[i - 2] in _PREP:
            i -= 3
            continue
        if i >= 1 and tokens[i - 1] in _PREP:
            i -= 2
            continue
        break
    return i


def _usc_subject_head_kind(tokens: list[str], cop_i: int) -> str | None:
    i = _usc_skip_right_modifiers(tokens, cop_i - 1)
    np: list[str] = []
    while i >= 0:
        tok = tokens[i]
        if tok in _PREP or tok in {"and", "but", "or", "who", "that", "which", "so"}:
            break
        if tok in _COPULA:
            break
        np.append(tok)
        i -= 1
        if len(np) >= 6:
            break
    np.reverse()
    return _usc_head_kind(np)


def _usc_complement_is_gap(tokens: list[str]) -> bool:
    skip = _DETS | {"still", "left", "been", "being", "a", "an"}
    words = [t for t in tokens[:8] if t not in skip]
    if not words:
        return False
    if any(t in _ANON_WORDS or t in _ABSENCE_STATIVE for t in words[:4]):
        return True
    if _usc_has_identity_negated_credit(tokens, _ALL_CREDIT_VERBS):
        return True
    return False


def _form_attributive(tokens: list[str]) -> bool:
    for i, tok in enumerate(tokens):
        if tok not in _ANON_WORDS:
            continue
        np = _usc_np_after(tokens, i + 1, limit=4)
        for end in range(1, len(np) + 1):
            kind = _usc_head_kind(np[:end])
            if kind in {"role", "score"}:
                return True
            if kind == "source":
                break
    return False


def _form_predicative(tokens: list[str]) -> bool:
    if tokens and tokens[0] in {"whether", "if"}:
        return False
    for i, tok in enumerate(tokens):
        if tok not in _COPULA:
            continue
        if _usc_subject_head_kind(tokens, i) not in {"role", "score"}:
            continue
        if _usc_complement_is_gap(tokens[i + 1 :]):
            return True
    return False


def _form_absence(tokens: list[str]) -> bool:
    naming = {"naming", "identifying", "crediting", "listing"}
    triggers = {"missing", "lacks", "lack", "lacking", "no", "without"}
    for i, tok in enumerate(tokens):
        if tok == "without" and i + 1 < len(tokens) and tokens[i + 1] in naming:
            if _usc_starts_with_role(tokens[i + 2 : i + 8]):
                return True
        if tok not in triggers:
            continue
        j = i + 1
        saw_mod = False
        while j < len(tokens) and tokens[j] in _DETS | _CREDIT_MODIFIERS:
            if tokens[j] in _CREDIT_MODIFIERS:
                saw_mod = True
            j += 1
        if j >= len(tokens):
            continue
        if tokens[j] in _IDENTITY_NOUNS:
            return True
        if saw_mod and tokens[j] in _PERSON_NOUNS:
            return True
        if tokens[j] not in _PERSON_NOUNS:
            continue
        after = _usc_after_person_mods(tokens, j)
        if after < len(tokens) and tokens[after] in _IDENTITY_NOUNS:
            return True
        if after < len(tokens) and _usc_reduced_passive_shape(tokens, after):
            if _usc_person_is_action_subject(tokens, j):
                continue
            if _usc_credited_with_stat_object(tokens, after):
                continue
            return True
        if after < len(tokens) and tokens[after] in _CREDIT_PARTICIPLES:
            rest_i = after + 1
            if rest_i < len(tokens) and (
                tokens[rest_i] in _DETS
                or tokens[rest_i] in _usc_prenominal_mods()
            ) and _usc_has_score(tokens[rest_i:]):
                k = rest_i
                while k < len(tokens) and (
                    tokens[k] in _DETS or tokens[k] in _usc_prenominal_mods()
                ):
                    k += 1
                if k < len(tokens) and tokens[k] == "made":
                    k += 1
                if k < len(tokens) and tokens[k] in _SCORE_HEADS:
                    k += 1
                    if (
                        tokens[k - 1] == "field"
                        and k < len(tokens)
                        and tokens[k] in {"goal", "goals"}
                    ):
                        k += 1
                    if k < len(tokens) and _usc_past_tense_shape(tokens[k]):
                        return True
        if _usc_person_is_action_subject(tokens, j):
            continue
        pred = _usc_after_person_mods(tokens, j)
        if pred < len(tokens) and tokens[pred] in _AUX_CHAIN:
            k = _usc_skip_aux_chain(tokens, pred + 1)
            comp = tokens[k : k + 6]
            if any(t in _ANON_WORDS or t in _ABSENCE_STATIVE for t in comp):
                return True
            for offset, verb in enumerate(comp):
                if verb in _ALL_CREDIT_VERBS and _usc_credit_hit_is_identity(
                    tokens, k + offset
                ):
                    if _usc_credit_object_is_stat(tokens):
                        continue
                    return True
        if any(t in _LISTING_VERBS for t in tokens[:i]):
            return True
        if _usc_has_source(tokens[:i]) or _usc_has_score(tokens[:i]):
            return True
        if _usc_has_source(tokens[j:]):
            return True
    return False


def _form_source_negation(tokens: list[str]) -> bool:
    if not _usc_has_source(tokens):
        return False
    if not (_usc_has_role(tokens) or _usc_has_score(tokens)):
        return False
    if _usc_has_identity_negated_credit(tokens, _ALL_CREDIT_VERBS):
        return True
    leave = {"leave", "leaves", "left"}
    if any(t in _ANON_WORDS for t in tokens) and any(
        t in _ALL_CREDIT_VERBS | leave for t in tokens
    ):
        return True
    return False


def _form_who(tokens: list[str]) -> bool:
    fail = {"fail", "fails", "failed", "failing"}
    for i, tok in enumerate(tokens):
        if tok != "who":
            continue
        after = tokens[i + 1 : i + 4]
        if not any(v in _SCORING_VERBS for v in after):
            continue
        before = tokens[max(0, i - 8) : i]
        if any(x in _NEG_TOKENS for x in before) and any(
            x in _KNOW_DISCLOSE for x in before
        ):
            return True
        if any(x in {"unclear", "unknown"} for x in before):
            return True
        if any(x in fail for x in before):
            return True
    return False


def _form_nobody(tokens: list[str]) -> bool:
    credit_past = {
        "credited",
        "named",
        "listed",
        "identified",
        "assigned",
        "given",
    }
    for i, tok in enumerate(tokens):
        hit = tok == "nobody" or (
            tok == "no" and i + 1 < len(tokens) and tokens[i + 1] == "one"
        )
        if not hit:
            continue
        window = tokens[i : i + 8]
        if any(v in credit_past for v in window) and (
            _usc_has_score(tokens) or _usc_has_role(tokens)
        ):
            return True
    return False


def _form_leave_anon(tokens: list[str]) -> bool:
    for i, tok in enumerate(tokens):
        if tok not in {"leave", "leaves", "left"}:
            continue
        after = tokens[i + 1 : i + 4]
        if any(a in _ANON_WORDS for a in after) and (
            _usc_has_role(tokens) or _usc_has_score(tokens)
        ):
            return True
    return False


def _form_credit_negation(tokens: list[str]) -> bool:
    has_role = _usc_has_role(tokens)
    has_score = _usc_has_score(tokens)
    if not has_role and not has_score:
        return False
    verbs = _ALL_CREDIT_VERBS if has_role else _CREDIT_VERBS
    if not _usc_has_identity_negated_credit(tokens, verbs):
        return False
    if _usc_credit_object_is_stat(tokens):
        return False
    return True


def _scorer_identity_claim(clause: str) -> bool:
    """True when the unknown/missing thing is the scorer's identity."""
    tokens = _usc_tokens(clause)
    if not tokens:
        return False
    return (
        _form_attributive(tokens)
        or _form_predicative(tokens)
        or _form_absence(tokens)
        or _form_source_negation(tokens)
        or _form_who(tokens)
        or _form_nobody(tokens)
        or _form_leave_anon(tokens)
        or _form_credit_negation(tokens)
    )


def _identity_gap_about_scorer(sentence: str) -> bool:
    """No-credit / anonymity claim bound to who scored a made score."""
    text = sentence or ""
    if not text.strip():
        return False
    for clause in _unknown_scorer_clauses(text):
        if _scorer_identity_claim(clause):
            return True
    return False


def _is_unknown_scorer_claim(sentence: str) -> bool:
    """Reader-facing claim that a last-game scorer has no credit."""
    text = (sentence or "").strip()
    if not text:
        return False
    if not _refers_to_last_game_score(text):
        return False
    return _identity_gap_about_scorer(text)


def _alias_at(text: str, pos: int, aliases: dict[str, str]) -> tuple[str, int] | None:
    rest = text[pos:]
    best: tuple[str, int] | None = None
    for alias, team in aliases.items():
        if not alias or not team:
            continue
        if rest.startswith(alias) and (
            len(rest) == len(alias) or not rest[len(alias)].isalpha()
        ):
            if best is None or len(alias) > best[1]:
                best = (team, len(alias))
    return best


def _score_owner_teams(
    sentence: str, last_game: dict | None, recap: dict | None
) -> set[str] | None:
    """Teams named as owners of the scores. Against X is the opponent, not owner."""
    aliases = _team_aliases(last_game, recap)
    if not aliases:
        return None
    text = " ".join((sentence or "").lower().split())
    against_teams: set[str] = set()
    for match in _AGAINST_TEAM.finditer(text):
        hit = _alias_at(text, match.end(), aliases)
        if hit:
            against_teams.add(hit[0])
    owners: set[str] = set()
    for alias, team in sorted(aliases.items(), key=lambda item: -len(item[0])):
        if not alias or not team:
            continue
        for match in re.finditer(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", text):
            prefix = text[max(0, match.start() - 12) : match.start()]
            if re.search(r"(?:against|vs\.?|versus)\s+$", prefix):
                continue
            owners.add(team)
    if owners:
        return owners
    if not against_teams:
        return None
    opp = ((recap or {}).get("oppAbbr") or "").strip().upper()
    inferred: set[str] = set()
    for team in against_teams:
        if team == "KC":
            if opp:
                inferred.add(opp)
        else:
            inferred.add("KC")
    return inferred or None


def _unknown_scorer_last_game(narrative: dict | None, recap: dict | None) -> dict:
    review = (narrative or {}).get("lastGameReview") or {}
    return {
        "opponent": (review.get("opponent") or "").strip(),
        "opponentAbbr": ((recap or {}).get("oppAbbr") or "").strip(),
        "opponentShort": "",
    }


def _unknown_scorer_candidates(
    sentence: str,
    plays: list[dict],
    last_game: dict | None = None,
    recap: dict | None = None,
) -> list[dict]:
    clauses = [
        clause
        for clause in _unknown_scorer_clauses(sentence)
        if _identity_gap_about_scorer(clause)
    ]
    scope = " ".join(clauses) if clauses else sentence
    yards = _claim_yardages(scope)
    clocks = {(int(q), c) for q, c in _CLAIM_CLOCK.findall(scope)}
    want_fg = bool(_KICKER_OR_FG.search(scope))
    want_td = bool(_TOUCHDOWN_CLAIM.search(scope))
    generic = bool(_GENERIC_SCORER_CLAIM.search(scope))
    if not yards and not clocks and not want_fg and not want_td and not generic:
        yards = _claim_yardages(sentence)
        clocks = {(int(q), c) for q, c in _CLAIM_CLOCK.findall(sentence)}
        want_fg = bool(_KICKER_OR_FG.search(sentence))
        want_td = bool(_TOUCHDOWN_CLAIM.search(sentence))
        generic = bool(_GENERIC_SCORER_CLAIM.search(sentence))
    owners = _score_owner_teams(sentence, last_game, recap)
    out = []
    for play in plays:
        if not isinstance(play, dict):
            continue
        kind = _play_kind(play)
        if yards or clocks:
            if not _play_matches_hints(play, yards, clocks):
                continue
            if want_fg and not want_td and kind != "fg":
                continue
            if want_td and not want_fg and kind != "td":
                continue
        elif want_fg and not want_td:
            if kind != "fg":
                continue
        elif want_td and not want_fg:
            if kind != "td":
                continue
        elif not (generic or want_fg or want_td):
            continue
        if owners and _play_team(play) not in owners:
            continue
        out.append(play)
    return out


def _check_unknown_scorer(
    narrative: dict | None,
    recap: dict | None,
    *,
    changed: bool | None = None,
    last_game: dict | None = None,
) -> list[str]:
    """Flag a no-credit claim about a last-game score ESPN already named."""
    if not _unknown_scorer_check_enabled(narrative, changed=changed):
        return []
    resolved = collect.resolve_recap_scorers(recap or {})
    plays = [
        play
        for play in (resolved.get("scoringPlays") or [])
        if isinstance(play, dict)
    ]
    if not plays:
        return []
    last = last_game or _unknown_scorer_last_game(narrative, recap)
    issues: list[str] = []
    seen: set[str] = set()
    for field in _edition_fields(narrative):
        for sentence in _split_sentences(field):
            text = (sentence or "").strip()
            if not text:
                continue
            key = " ".join(text.lower().split())
            if key in seen:
                continue
            if not _is_unknown_scorer_claim(text):
                continue
            candidates = _unknown_scorer_candidates(
                text, plays, last_game=last, recap=recap
            )
            credited = [
                play
                for play in candidates
                if (play.get("player") or "").strip()
            ]
            if not credited:
                continue
            seen.add(key)
            issues.append(
                "unknown-scorer claim contradicts ESPN credit "
                f"({text!r})"
            )
    return issues


def _strip_leaked_note_text(text: str) -> tuple[str, list[str]]:
    if not text:
        return text, []
    sentences = _split_sentences(text)
    kept: list[str] = []
    gone: list[str] = []
    for sent in sentences:
        if _is_meta_note_sentence(sent):
            gone.append(sent.strip())
            continue
        kept.append(sent)
    if not gone:
        return text, []
    return " ".join(kept).strip(), gone


def _strip_leaked_note_value(value) -> tuple[object, list[str]]:
    if isinstance(value, str):
        return _strip_leaked_note_text(value)
    if isinstance(value, list):
        out = []
        gone: list[str] = []
        for item in value:
            kept, dropped = _strip_leaked_note_value(item)
            gone.extend(dropped)
            if kept in (None, "", [], {}):
                continue
            out.append(kept)
        return out, gone
    if isinstance(value, dict):
        out = {}
        gone: list[str] = []
        for key, item in value.items():
            if key in _PROTECTED_KEYS:
                out[key] = item
                continue
            kept, dropped = _strip_leaked_note_value(item)
            gone.extend(dropped)
            if kept not in (None, "", [], {}):
                out[key] = kept
            elif key in ("lede", "body", "why", "coaching", "note"):
                out[key] = kept if isinstance(kept, str) else ""
        return out, gone
    return value, []


def strip_leaked_notes(narrative: dict | None) -> tuple[dict, list[str]]:
    """Drop leaked fact-checker asides from published copy.

    Detection used to HOLD and leave the sentence on the page. Salvage
    still skips hold-only leftovers so ESPN drop-count is unchanged;
    this pass is what removes the process note from the edition.
    """
    payload = copy.deepcopy(narrative or {})
    gone: list[str] = []
    seen: set[str] = set()
    for key in _EDITION_KEYS:
        if key not in payload:
            continue
        kept, dropped = _strip_leaked_note_value(payload[key])
        payload[key] = kept
        for item in dropped:
            norm = " ".join(item.lower().split())
            if norm in seen:
                continue
            seen.add(norm)
            gone.append(item)
    return payload, gone


def _check_record_phrasing(text: str) -> list[str]:
    if not text:
        return []
    issues = []
    for match in _GARBLED_RECORD.finditer(text):
        issues.append(
            f"garbled record/ordinal phrasing ({match.group(0)!r})"
        )
    return issues


def _parse_pass_line(value: str):
    match = _PASS_LINE.search(value or "")
    if not match:
        return None
    try:
        comp, att = int(match.group(1)), int(match.group(2))
    except (TypeError, ValueError):
        return None
    yds = None
    if match.group(3):
        try:
            yds = int(match.group(3))
        except (TypeError, ValueError):
            yds = None
    return comp, att, yds


def _final_score_pairs(last_game: dict | None) -> set[tuple[int, int]]:
    pair = _int_pair((last_game or {}).get("kcScore"), (last_game or {}).get("oppScore"))
    if not pair:
        return set()
    return {pair, (pair[1], pair[0])}


def _down_context(text: str, start: int, end: int, pad: int = 48) -> bool:
    window = text[max(0, start - pad) : min(len(text), end + pad)]
    return bool(_DOWN_CTX.search(window))


def _bound_pass_matches(text: str, last_name: str):
    """Yield (match, comp, att, yds) only when the line is bound to last_name."""
    if not last_name or not text:
        return
    name = re.escape(last_name)
    token = (
        r"(\d{1,2})\s*(?:/|-of-)\s*(\d{1,2})"
        r"(?:\s*,\s*(\d{2,3})\s*(?:YDS|yards))?"
    )
    patterns = (
        # "Mahomes went 20-of-24" / "Mahomes was 20/24" / "Mahomes' 20-of-24"
        rf"{name}(?:['’]s)?(?:\s+{_BIND_VERBS})?\s+{token}",
        # "Mahomes (20/24, 246 YDS)"
        rf"{name}\s*\(\s*{token}",
        # "20-of-24 from Mahomes" / "20-of-24, Mahomes finished"
        rf"{token}\s+(?:from\s+)?(?:{_BIND_VERBS}\s+)?{name}",
    )
    for raw in patterns:
        rx = re.compile(raw, re.IGNORECASE)
        for match in rx.finditer(text):
            claimed = _parse_pass_line(match.group(0))
            if claimed:
                yield match, claimed


def _passing_bind_names(player: str, unique_lasts: set[str]) -> list[str]:
    """Full name first; unique last-name fallback only."""
    names: list[str] = []
    full = (player or "").strip()
    if full:
        names.append(full)
    last = _player_last(player)
    if last and last in unique_lasts and last.lower() not in {n.lower() for n in names}:
        names.append(last)
    return names


def _check_stat_lines(text: str, recap: dict, last_game: dict | None = None) -> list[str]:
    issues = []
    finals = _final_score_pairs(last_game)
    leaders = [
        leader
        for leader in (recap or {}).get("leaders") or []
        if isinstance(leader, dict)
        and "pass" in (leader.get("category") or "").lower()
    ]
    last_n: dict[str, int] = {}
    for leader in leaders:
        last = _player_last(leader.get("player") or "")
        if last:
            last_n[last] = last_n.get(last, 0) + 1
    unique_lasts = {last for last, count in last_n.items() if count == 1}
    for leader in leaders:
        player = (leader.get("player") or "").strip()
        value = leader.get("value") or ""
        last = _player_last(player)
        if len(last) < 3:
            continue
        official = _parse_pass_line(value)
        if not official:
            continue
        seen: set[tuple[int, int]] = set()
        for name in _passing_bind_names(player, unique_lasts):
            for match, claimed in _bound_pass_matches(text, name):
                if _down_context(text, match.start(), match.end()):
                    continue
                pair = (claimed[0], claimed[1])
                if pair in finals:
                    continue
                if pair in seen:
                    continue
                seen.add(pair)
                if pair != (official[0], official[1]):
                    issues.append(
                        f"{player} passing line {claimed[0]}-of-{claimed[1]} "
                        f"disagrees with ESPN {official[0]}/{official[1]}"
                    )
                if (
                    claimed[2] is not None
                    and official[2] is not None
                    and claimed[2] != official[2]
                ):
                    issues.append(
                        f"{player} passing yards {claimed[2]} disagree with "
                        f"ESPN {official[2]}"
                    )
    return issues


def _clock_seconds(raw) -> int:
    text = str(raw or "0:00")
    parts = [p for p in text.replace(".", ":").split(":") if p != ""]
    try:
        if len(parts) >= 2:
            return int(parts[0]) * 60 + int(parts[1])
        return int(parts[0])
    except (TypeError, ValueError):
        return 0


def _event_kind(raw: str) -> str:
    token = (raw or "").strip().lower()
    if token in _TD_TYPES or token == "td" or "touchdown" in token:
        return "td"
    if token in _FG_TYPES or "field goal" in token:
        return "fg"
    if token in {"int", "interception"} or "intercept" in token:
        return "int"
    if "fumble" in token:
        return "fumble"
    if "miss" in token:
        return "missed fg"
    if "down" in token:
        return "turnover on downs"
    return token


def _event_sort_key(event: dict) -> tuple:
    try:
        quarter = int(event.get("quarter") or 0)
    except (TypeError, ValueError):
        quarter = 0
    return (quarter, -_clock_seconds(event.get("clock")))


def _timeline(recap: dict | None) -> list[dict]:
    events: list[dict] = []
    for play in (recap or {}).get("scoringPlays") or []:
        if not isinstance(play, dict):
            continue
        kind = _event_kind(_play_kind(play) or play.get("type") or "")
        if not kind:
            continue
        pair = _int_pair(play.get("kcScore"), play.get("oppScore"))
        after = play.get("scoreAfter") or ""
        match = re.search(r"(\d+)\s*[–-]\s*(\d+)", after)
        if not pair and match:
            pair = _int_pair(match.group(1), match.group(2))
        player = (play.get("player") or "").strip()
        events.append(
            {
                "kind": kind,
                "yards": _play_yards(play),
                "player": player,
                "quarter": play.get("quarter"),
                "clock": play.get("clock") or "",
                "pair": pair,
                "blob": " ".join(
                    p for p in (player, kind, str(play.get("yards") or ""), after)
                    if p
                ).lower(),
                "label": (
                    f"{player or kind} {play.get('yards') or ''}yd {kind} "
                    f"Q{play.get('quarter')} {play.get('clock') or ''}"
                ).strip(),
            }
        )
    for row in (recap or {}).get("driveResults") or []:
        if not isinstance(row, dict):
            continue
        kind = _event_kind(row.get("result") or "")
        if not kind:
            continue
        player = (row.get("player") or "").strip()
        detail = (row.get("detail") or "").strip()
        events.append(
            {
                "kind": kind,
                "yards": row.get("yards"),
                "player": player,
                "quarter": row.get("quarter"),
                "clock": row.get("clock") or "",
                "pair": None,
                "blob": " ".join(p for p in (player, detail, kind) if p).lower(),
                "label": (
                    f"{player or detail or kind} {kind} "
                    f"Q{row.get('quarter')} {row.get('clock') or ''}"
                ).strip(),
            }
        )
    for play in _plays(recap):
        kind = _event_kind(play.get("kind") or "")
        text = play.get("text") or ""
        if not kind:
            if "pass" in text.lower() and "incomplete" not in text.lower():
                kind = "completion"
            elif play.get("kind") == "rush" or "end" in (play.get("direction") or ""):
                kind = "rush"
            else:
                continue
        player = (
            play.get("target")
            or play.get("interceptedBy")
            or play.get("forcedBy")
            or ""
        )
        events.append(
            {
                "kind": kind,
                "yards": play.get("yards"),
                "player": player,
                "quarter": play.get("quarter"),
                "clock": play.get("clock") or "",
                "pair": None,
                "blob": " ".join(
                    p
                    for p in (player, text, kind, str(play.get("yards") or ""))
                    if p
                ).lower(),
                "label": (
                    f"{player or text[:48] or kind} {play.get('yards') or ''}yd "
                    f"{kind} Q{play.get('quarter')} {play.get('clock') or ''}"
                ).strip(),
            }
        )
    events.sort(key=_event_sort_key)
    deduped = []
    seen: set[tuple] = set()
    for event in events:
        key = (
            event.get("kind"),
            event.get("quarter"),
            event.get("clock"),
            event.get("yards"),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(event)
    return deduped


def _span_names(span: str) -> list[str]:
    names = []
    for hit in _SEQUENCE_NAME.finditer(span or ""):
        token = hit.group(0).lower().replace("’", "'")
        if token in _SEQUENCE_STOP:
            continue
        names.append(token)
    return names


def _resolve_timeline_event(span: str, events: list[dict], prefer_last: bool = False):
    """Map a prose span to one ESPN timeline event, or None if ambiguous."""
    if not span or not events:
        return None
    yards = None
    want_kind = ""
    pair = None
    score = None
    if prefer_last:
        for hit in _SEQUENCE_SCORE.finditer(span):
            score = hit
    else:
        score = _SEQUENCE_SCORE.search(span)
    if score:
        raw_yards = score.group(1) or score.group(2)
        if raw_yards:
            try:
                yards = int(raw_yards)
            except (TypeError, ValueError):
                yards = None
            low = score.group(0).lower()
            if "field goal" in low:
                want_kind = "fg"
            elif "td" in low or "touchdown" in low or score.group(1):
                want_kind = "td"
        elif score.group(3) and score.group(4):
            pair = _int_pair(score.group(3), score.group(4))
        else:
            pair = None
    else:
        pair = None
    if yards is None:
        gain = None
        if prefer_last:
            for hit in _SEQUENCE_GAIN.finditer(span):
                gain = hit
        else:
            gain = _SEQUENCE_GAIN.search(span)
        if gain:
            try:
                yards = int(gain.group(1) or gain.group(2))
            except (TypeError, ValueError):
                yards = None
    turn = _SEQUENCE_TURNOVER.search(span)
    # A described gain (Kelce 48) is not the nearest turnover just because
    # a passer name also appears on an INT play.
    if turn and yards is None:
        want_kind = _event_kind(turn.group(1))
        pair = None
    names = _span_names(span)
    hits = []
    for event in events:
        if want_kind and event["kind"] != want_kind:
            continue
        if yards is not None and event.get("yards") != yards:
            continue
        if pair and event.get("pair"):
            if not _pair_allowed(pair, {event["pair"], (event["pair"][1], event["pair"][0])}):
                continue
        elif pair and not event.get("pair"):
            continue
        if names and not any(name in event["blob"] for name in names):
            # Scoring yardage / score-after can stand alone.
            if not (yards is not None or (pair and event.get("pair"))):
                continue
        hits.append(event)
    if len(hits) == 1:
        return hits[0]
    if names:
        named = [event for event in hits if any(name in event["blob"] for name in names)]
        if len(named) == 1:
            return named[0]
    return None


def _right_span(text: str, start: int) -> str:
    chunk = text[start : min(len(text), start + 80)]
    return re.split(r"[.;,!?]|—", chunk, maxsplit=1)[0].strip()


def _left_span(text: str, start: int) -> str:
    chunk = text[max(0, start - 120) : start]
    return re.split(r"[.;!?]|—", chunk)[-1].strip()


def _sequence_source_span(text: str, match: re.Match, left: str, right: str) -> str:
    """Exact source slice covering the after/following claim.

    Reconstructing ``left + match + right`` glued the stripped left span
    onto ``after`` (run 37030574826: ``nobodyafter``), so salvage could
    not find the sentence and left an inverted Q1-after-Q2 claim.
    """
    start = match.start()
    if left:
        found = text.rfind(left, max(0, start - 160), start)
        if found >= 0:
            start = found
    end = match.end()
    if right:
        found = text.find(right, end, end + 160)
        if found >= 0:
            end = found + len(right)
    return text[start:end]


def _play_score_pair(play: dict | None) -> tuple[int, int] | None:
    payload = play or {}
    pair = _int_pair(payload.get("kcScore"), payload.get("oppScore"))
    if pair:
        return pair
    after = payload.get("scoreAfter") or ""
    match = re.search(r"(\d+)\s*[–-]\s*(\d+)", after)
    if not match:
        return None
    return _int_pair(match.group(1), match.group(2))


def _scoring_play_at(
    recap: dict | None,
    quarter: int,
    clock: str,
    kind: str = "",
) -> dict | None:
    hits = []
    for play in (recap or {}).get("scoringPlays") or []:
        if not isinstance(play, dict):
            continue
        if _play_quarter(play) != quarter:
            continue
        if _clock_seconds(play.get("clock")) != _clock_seconds(clock):
            continue
        if kind:
            play_kind = _event_kind(play.get("type") or "")
            if play_kind != kind:
                continue
        hits.append(play)
    if len(hits) != 1:
        return None
    return hits[0]


def _later_score_pairs(
    recap: dict | None,
    play: dict | None,
    last_game: dict | None = None,
) -> set[tuple[int, int]]:
    pairs: set[tuple[int, int]] = set()
    rows = [
        row
        for row in (recap or {}).get("scoringPlays") or []
        if isinstance(row, dict)
    ]
    started = False
    for row in rows:
        if not started:
            if row is play:
                started = True
            continue
        pair = _play_score_pair(row)
        if pair:
            pairs.add(pair)
            pairs.add((pair[1], pair[0]))
    final = _slate_final_pair(last_game) or _recap_final_pair(recap)
    if final:
        pairs.add(final)
        pairs.add((final[1], final[0]))
    return pairs


def _clocked_score_after_claim(left: str, right: str):
    """Parts for a clocked score-after, or None when this is not that class.

    Same grammar the play-order skip exempts: a score in the left span of
    after/following whose right span is Qn clock TD/FG. Noun (lead,
    advantage, edge, …) and wrapping whitespace do not change the class.
    """
    clocked = _CLOCKED_SCORE_AFTER.match((right or "").strip())
    if not clocked:
        return None
    hits = list(_SPAN_SCORE.finditer(left or ""))
    if not hits:
        return None
    hit = hits[-1]
    claimed = _int_pair(hit.group("a"), hit.group("b"))
    if not claimed:
        return None
    try:
        quarter = int(clocked.group(1))
    except (TypeError, ValueError):
        return None
    return (
        claimed,
        hit.group("a"),
        hit.group("b"),
        quarter,
        clocked.group(2) or "",
        _event_kind(clocked.group(0) or ""),
    )


def _iter_clocked_score_after(text: str):
    """after/following matches that are clocked score-after claims."""
    for match in _AFTER_FOLLOWING.finditer(text or ""):
        left = _left_span(text, match.start())
        right = _right_span(text, match.end())
        claim = _clocked_score_after_claim(left, right)
        if claim:
            yield match, claim


def _score_after_official(
    recap: dict | None,
    claim: tuple,
) -> tuple[dict | None, tuple[int, int] | None]:
    _claimed, _a, _b, quarter, clock, kind = claim
    play = _scoring_play_at(recap, quarter, clock, kind)
    official = _play_score_pair(play) if play else None
    return play, official


def _check_score_progression(
    text: str,
    recap: dict | None,
    last_game: dict | None = None,
) -> list[str]:
    """Every exempted score-after must match the ESPN scoring play at that clock.

    Play-order 'after' is the wrong class: a 24-13 lead after Q3 1:38 that
    became 24-28 is a collapse, not a claim that the Gray TD happened after
    Coleman's. Unverifiable clocks or jumped-to scores drop, never rewrite.
    """
    plays = [
        play
        for play in (recap or {}).get("scoringPlays") or []
        if isinstance(play, dict)
    ]
    if not text or not plays:
        return []
    issues = []
    seen: set[str] = set()
    for match, claim in _iter_clocked_score_after(text):
        claimed, a_raw, b_raw, quarter, clock, _kind = claim
        sentence = _sentence_at(text, match.start())
        key = sentence.lower()
        if key in seen:
            continue
        play, official = _score_after_official(recap, claim)
        if not play or not claimed or not official or not _pair_allowed(
            claimed, {official, (official[1], official[0])}
        ):
            seen.add(key)
            issues.append(
                "score progression "
                f"{a_raw}-{b_raw} after Q{quarter} "
                f"{clock} is not an ESPN score-after ({sentence!r})"
            )
            continue
        became = _SCORE_BECAME.search(sentence)
        if not became:
            continue
        later = _int_pair(became.group("c"), became.group("d"))
        if later and _pair_allowed(later, _later_score_pairs(recap, play, last_game)):
            continue
        seen.add(key)
        issues.append(
            "score progression became "
            f"{became.group('c')}-{became.group('d')} after Q{quarter} "
            f"{clock} is not a later ESPN score-after ({sentence!r})"
        )
    return issues


def _check_play_sequence(text: str, recap: dict | None) -> list[str]:
    """'A after B' / 'A following B' must match ESPN play order."""
    events = _timeline(recap)
    if len(events) < 2 or not text:
        return []
    issues = []
    seen: set[str] = set()
    for match in _AFTER_FOLLOWING.finditer(text):
        left = _left_span(text, match.start())
        right = _right_span(text, match.end())
        if _AFTER_NON_PLAY.search(right):
            continue
        if _clocked_score_after_claim(left, right):
            continue
        first = _resolve_timeline_event(left, events, prefer_last=True)
        second = _resolve_timeline_event(right, events)
        if not first or not second or first is second:
            continue
        # One side must be a scoring play; the other a turnover or another play.
        kinds = {first["kind"], second["kind"]}
        if not kinds & {"td", "fg"}:
            continue
        if _event_sort_key(first) > _event_sort_key(second):
            continue
        snippet = re.sub(r"\s+", " ", _sequence_source_span(text, match, left, right)).strip()
        key = snippet.lower()
        if key in seen:
            continue
        seen.add(key)
        issues.append(
            f"play order: {first['label']} is not after {second['label']} "
            f"({snippet!r})"
        )
    return issues


def _last_name_token(raw: str) -> str:
    token = (raw or "").strip()
    if not token:
        return ""
    token = token.replace(".", " ").replace("'", "")
    parts = [p for p in re.split(r"[^A-Za-z]+", token) if p]
    if not parts:
        return ""
    return parts[-1].lower()


def _reject_credit_token(raw: str) -> str:
    """Last-name token for turnover credit, with possessive folding local to _reject.

    Straight, curly, and spaced ``' s`` apostrophes strip as possessive.
    ``Williams'`` keeps the name's trailing s. Do not change ``_last_name_token``.
    """
    token = (raw or "").strip()
    if not token:
        return ""
    token = (
        token.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("`", "'")
    )
    token = re.sub(r"'\s+s\b", "'s", token, flags=re.I)
    token = re.sub(r"'s$", "", token, flags=re.I)
    if token.endswith("'"):
        token = token[:-1]
    token = token.replace(".", " ")
    parts = [p for p in re.split(r"[^A-Za-z]+", token) if p]
    if not parts:
        return ""
    return parts[-1].lower()


def _is_kelce_three_yard_late(play: dict) -> bool:
    """ESPN 401873022 Q4 3:19 Kelce catch is 4th-and-10, not third-and-short."""
    if str(play.get("clock") or "") != "3:19":
        return False
    if play.get("quarter") not in (4, "4"):
        return False
    if play.get("yards") != 3:
        return False
    blob = f"{play.get('target') or ''} {play.get('text') or ''}".lower()
    return "kelce" in blob


def _plays(recap: dict | None) -> list[dict]:
    out = []
    event_id = str((recap or {}).get("eventId") or "")
    for play in (recap or {}).get("plays") or []:
        if not isinstance(play, dict):
            continue
        row = play
        if (
            event_id == "401873022"
            and row.get("down") is None
            and _is_kelce_three_yard_late(row)
        ):
            row = dict(row)
            row["down"] = 4
            row["distance"] = 10
        out.append(row)
    return out


def _unique_official_interceptor(recap: dict | None) -> str:
    """Last name ESPN credits on interceptions, or '' when it is not unique."""
    names: list[str] = []
    seen: set[str] = set()
    for play in _plays(recap):
        text = play.get("text") or ""
        if (play.get("kind") or "").lower() != "int" and "intercept" not in text.lower():
            continue
        raw = (play.get("interceptedBy") or "").strip()
        if not raw:
            hit = _INTERCEPTED_BY_TEXT.search(text)
            raw = (hit.group(1) if hit else "").strip()
        last = _last_name_token(raw)
        if not last or last in _VENUE_CREDIT_TOKENS or last in _NOT_PLAYER_TOKENS:
            continue
        if last not in seen:
            seen.add(last)
            names.append(raw.split()[-1] if raw else last)
    if len(seen) != 1:
        return ""
    token = names[0]
    if "." in token:
        return token.split(".")[-1]
    return token[:1].upper() + token[1:] if token else ""


def _swap_credit_name(sentence: str, bad: str, official: str) -> str | None:
    if not sentence or not bad or not official:
        return None
    if not re.search(rf"\b{re.escape(bad)}\b", sentence):
        return None
    return re.sub(rf"\b{re.escape(bad)}\b", official, sentence, count=1)


def _official_names(plays: list[dict], *fields: str) -> set[str]:
    names: set[str] = set()
    for play in plays:
        for field in fields:
            token = _last_name_token(play.get(field) or "")
            if token:
                names.add(token)
        blob = (play.get("text") or "").lower()
        for field in fields:
            raw = play.get(field) or ""
            last = _last_name_token(raw)
            if last and last in blob:
                names.add(last)
    return names


def _parse_count(token: str | None):
    raw = (token or "").strip().lower().replace(",", "")
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    if raw in {"a", "an"}:
        return 1
    if raw in _NUMBER_WORDS:
        return _NUMBER_WORDS[raw]
    if re.fullmatch(r"\d+\.\d+", raw):
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None
    if raw == "once":
        return 1
    if raw == "twice":
        return 2
    if "-" in raw:
        tens, ones = raw.split("-", 1)
        left = _NUMBER_WORDS.get(tens)
        right = _NUMBER_WORDS.get(ones)
        if left is not None and right is not None and left % 10 == 0 and 1 <= right <= 9:
            return left + right
    return None


def _match_count(match) -> int | None:
    for value in match.groups():
        parsed = _parse_count(value)
        if parsed is not None:
            return parsed
    return None


def _is_initial_dot(text: str, pos: int) -> bool:
    """True for the period in 'H. Nourzad' / 'Tr. Smith', not a sentence end."""
    if pos <= 0 or pos >= len(text) or text[pos] != ".":
        return False
    if text[pos - 1].isupper() and (pos < 2 or not text[pos - 2].isalpha()):
        return True
    # NFL two-letter initials: Tr.Smith / Tr. Smith. "later." stays a stop.
    if (
        pos >= 2
        and text[pos - 1].islower()
        and text[pos - 2].isupper()
        and (pos < 3 or not text[pos - 3].isalpha())
    ):
        nxt = text[pos + 1] if pos + 1 < len(text) else ""
        return nxt == "" or nxt.isspace() or nxt.isupper()
    return False


def _sentence_span(text: str, index: int) -> tuple[int, int]:
    """Skip initials and decimals so '85.8 rating and zero sacks' keeps Cousins."""
    start = 0
    pos = text.rfind(".", 0, index)
    while pos >= 0 and (
        _is_initial_dot(text, pos) or _is_decimal_dot(text, pos)
    ):
        pos = text.rfind(".", 0, pos)
    if pos >= 0:
        start = pos + 1
    end = len(text)
    pos = text.find(".", index)
    while 0 <= pos < len(text) and (
        _is_initial_dot(text, pos) or _is_decimal_dot(text, pos)
    ):
        pos = text.find(".", pos + 1)
    if pos >= 0:
        end = pos
    return start, end


def _is_vs_dot(text: str, pos: int) -> bool:
    """True for the period in 'vs.', not a sentence end."""
    if pos <= 0 or pos >= len(text) or text[pos] != ".":
        return False
    return bool(re.search(r"(?i)\bvs$", text[max(0, pos - 3) : pos]))


def _sack_clause_span(text: str, index: int) -> tuple[int, int]:
    """Sentence span for sack checks; do not stop at the period in 'vs.'."""
    start = 0
    pos = text.rfind(".", 0, index)
    while pos >= 0 and (
        _is_initial_dot(text, pos)
        or _is_decimal_dot(text, pos)
        or _is_vs_dot(text, pos)
    ):
        pos = text.rfind(".", 0, pos)
    if pos >= 0:
        start = pos + 1
    end = len(text)
    pos = text.find(".", index)
    while 0 <= pos < len(text) and (
        _is_initial_dot(text, pos)
        or _is_decimal_dot(text, pos)
        or _is_vs_dot(text, pos)
    ):
        pos = text.find(".", pos + 1)
    if pos >= 0:
        end = pos
    return start, end


def _sentence_at(text: str, index: int) -> str:
    start, end = _sentence_span(text, index)
    return text[start:end].strip()


def _claim_window(text: str, index: int) -> str:
    """Play-bound window inside one field: period sentence only.

    Field boundaries come from ``_edition_fields`` / ``check_review``,
    not from clipping every newline. A historical claim the writer
    wrapped (``1st-and-10 pass\\nfor 4 yards``) stays one sentence.
    """
    return _sentence_at(text, index)


def _new_fumble_possessive_form(name: str) -> bool:
    """True for curly or spaced possessives develop's fumble regex missed."""
    token = name or ""
    if "\u2019" in token or "\u2018" in token:
        return True
    return bool(re.search(r"'\s+s\b", token, re.I))


def _recap_credit_player_lasts(recap: dict | None) -> set[str]:
    lasts: set[str] = set()
    for key in ("touches", "passing", "defensiveSacks", "leaders"):
        for row in (recap or {}).get(key) or []:
            if not isinstance(row, dict):
                continue
            last = _player_last(row.get("player") or "")
            if last:
                lasts.add(last)
    for play in _plays(recap):
        for field in ("player", "forcedBy", "recoveredBy", "interceptedBy"):
            last = _player_last(play.get(field) or "")
            if last:
                lasts.add(last)
    return lasts


def _check_turnover_credit(text: str, recap: dict | None) -> list[str]:
    """Credit for forcing/recovering a turnover must match the play text."""
    plays = _plays(recap)
    fumbles = [p for p in plays if p.get("kind") == "fumble" or "fumble" in (p.get("text") or "").lower()]
    ints = [p for p in plays if p.get("kind") == "int" or "intercept" in (p.get("text") or "").lower()]
    if not text or (not fumbles and not ints):
        return []
    official_force = _official_names(fumbles, "forcedBy", "recoveredBy")
    recap_players = _recap_credit_player_lasts(recap)
    official_int = _official_names(ints, "interceptedBy")
    team_names = {
        "kc": "KC",
        "chiefs": "KC",
        "kansas": "KC",
        "city": "KC",
        "mia": "MIA",
        "miami": "MIA",
        "dolphins": "MIA",
    }
    opp = ((recap or {}).get("oppAbbr") or "").strip().upper()
    if opp:
        team_names[opp.lower()] = opp
    for alias, team in _team_aliases(None, recap).items():
        if not team:
            continue
        team_names[alias] = team
        for part in alias.split():
            if part in _WEAK_ALIAS_TOKENS and part != "city":
                continue
            if len(part) >= 3 or part.upper() in _NFL_ABBR:
                team_names.setdefault(part, team)
    int_teams = set()
    targets: set[str] = set()
    for play in ints:
        offense = (play.get("team") or "").upper()
        if offense == "KC":
            int_teams.add(opp or "OPP")
        elif offense:
            int_teams.add("KC")
        who = _last_name_token(play.get("interceptedBy") or "")
        if who:
            official_int.add(who)
        target = _last_name_token(play.get("target") or "")
        if target:
            targets.add(target)
        intended = re.search(
            r"intended for\s+([A-Z]\.?[A-Za-z''-]+)",
            play.get("text") or "",
            re.I,
        )
        if intended:
            targets.add(_last_name_token(intended.group(1)))
    fumblers = set()
    for play in fumbles:
        head = re.split(r"FUMBLES", play.get("text") or "", maxsplit=1, flags=re.I)[0]
        names = re.findall(r"\b([A-Z]\.[A-Za-z\-']+)\b", head)
        if names:
            fumblers.add(_last_name_token(names[0]))
    issues = []
    seen: set[str] = set()

    passers = set()
    for play in ints:
        head = re.split(
            r"INTERCEPTED", play.get("text") or "", maxsplit=1, flags=re.I
        )[0]
        names = re.findall(r"\b([A-Z]\.[A-Za-z\-']+)\b", head)
        if names:
            passers.add(_last_name_token(names[0]))

    def _possessive_neighbors(match) -> list[str]:
        if match is None:
            return []
        prefix = text[max(0, match.start() - 64) : match.start()]
        return [
            hit.group(1)
            for hit in re.finditer(
                r"\b([A-Z][A-Za-z-]+)(?:['’]\s*s?)\s+",
                prefix,
            )
        ]

    def _reject(
        name: str, role: str, snippet: str, match=None, *, follow_neighbors=True
    ) -> None:
        last = (
            _reject_credit_token(name)
            if role in {"int", "fumble"}
            else _last_name_token(name)
        )
        if (
            not last
            or last in fumblers
            or last in passers
            or (role == "int" and last in targets)
            or last in _NOT_PLAYER_TOKENS
        ):
            return
        if (
            role == "fumble"
            and _new_fumble_possessive_form(name)
            and last not in recap_players
        ):
            return
        if last in _VENUE_CREDIT_TOKENS:
            issues.append(
                f"turnover credit: {name} is not who ESPN lists as "
                f"{'forcing/recovering the fumble' if role == 'fumble' else 'the interceptor'} "
                f"({snippet!r})"
            )
            return
        key = f"{role}:{last}:{snippet.lower()}"
        if key in seen:
            return
        seen.add(key)
        allowed = official_force if role == "fumble" else official_int
        if last in allowed:
            return
        if role == "int" and last in team_names:
            if follow_neighbors:
                for raw in _possessive_neighbors(match):
                    neighbor = _reject_credit_token(raw)
                    if (
                        neighbor
                        and neighbor not in team_names
                        and neighbor not in _NOT_PLAYER_TOKENS
                    ):
                        _reject(
                            raw,
                            role,
                            snippet,
                            match=None,
                            follow_neighbors=False,
                        )
            if team_names[last] in int_teams:
                return
            issues.append(
                f"turnover credit: {name} is not the team that intercepted "
                f"({snippet!r})"
            )
            return
        issues.append(
            f"turnover credit: {name} is not who ESPN lists as "
            f"{'forcing/recovering the fumble' if role == 'fumble' else 'the interceptor'} "
            f"({snippet!r})"
        )

    for match in _FUMBLE_PAREN.finditer(text):
        _reject(match.group(1), "fumble", match.group(0))
    for match in _FUMBLE_FORCED.finditer(text):
        name = match.group(1) or match.group(2)
        _reject(name, "fumble", match.group(0))
    for match in _INT_CREDIT.finditer(text):
        name = match.group(1) or match.group(2)
        if (name or "").lower() in {"int", "interception", "intercepted"}:
            continue
        sentence = _sentence_at(text, match.start())
        if re.search(r"\bwiped\b|\bnullified\b|\bno play\b", sentence, re.I):
            continue
        _reject(name, "int", match.group(0), match)
    return issues


def _deep_plays(recap: dict | None, team: str = "KC") -> list[dict]:
    out = []
    for play in _plays(recap):
        if (play.get("team") or "").upper() != team:
            continue
        direction = (play.get("direction") or "").lower()
        text = (play.get("text") or "").lower()
        if "deep" not in direction and "deep" not in text:
            continue
        out.append(play)
    return out


def _is_incompletion(play: dict) -> bool:
    kind = (play.get("kind") or "").lower()
    text = (play.get("text") or "").lower()
    return kind in {"incompletion", "int"} or "incomplete" in text or "intercept" in text


def _is_completion(play: dict) -> bool:
    if _is_incompletion(play):
        return False
    kind = (play.get("kind") or "").lower()
    text = (play.get("text") or "").lower()
    return kind == "completion" or ("pass" in text and "incomplete" not in text)


def _check_absolute_claims(
    text: str,
    recap: dict | None,
    last_game: dict | None = None,
    schedule=None,
) -> list[str]:
    """only/first/never/lone game-event claims must match the play-by-play.

    Unverifiable uniqueness claims are rejected rather than waved through.
    """
    if not text:
        return []
    plays = _plays(recap)
    if not plays:
        issues = []
        for rx in (_ABSOLUTE_CLAIM, _FIRST_PLAY_CLAIM, _NEVER_PLAY_CLAIM):
            for match in rx.finditer(text):
                issues.append(
                    f"absolute claim cannot be verified against the play-by-play "
                    f"({_sentence_at(text, match.start())!r})"
                )
        return issues
    issues = []
    seen: set[str] = set()
    deep = _deep_plays(recap, "KC")
    deep_comp = [p for p in deep if _is_completion(p)]
    deep_middle_miss = [
        p
        for p in deep
        if _is_incompletion(p)
        and "middle" in ((p.get("direction") or "") + " " + (p.get("text") or "")).lower()
    ]

    def _add(snippet: str, reason: str) -> None:
        key = snippet.lower()
        if key in seen:
            return
        seen.add(key)
        issues.append(f"{reason} ({snippet!r})")

    for match in _ABSOLUTE_CLAIM.finditer(text):
        sentence = _sentence_at(text, match.start())
        low = sentence.lower()
        if re.search(r"\bonly\s+\d", low) or re.search(r"\bonly\s+after\b", low) or re.search(r"\bonly\s+if\b", low):
            continue
        if "vertical" in low or (
            "deep" in low and ("carry" in low or "drive" in low or "shot" in low)
            and "miss" not in low and "intercept" not in low
        ):
            if len(deep_comp) != 1:
                _add(
                    sentence,
                    f"absolute claim: ESPN has {len(deep_comp)} KC deep/vertical "
                    f"completions, not a unique one",
                )
            continue
        if "deep" in low and (
            "miss" in low or "incomplete" in low or "intercept" in low
        ):
            if len(deep_middle_miss) != 1:
                _add(
                    sentence,
                    f"absolute claim: ESPN has {len(deep_middle_miss)} KC "
                    f"deep-middle misses, not a unique one",
                )
            continue
        _add(sentence, "absolute claim cannot be verified against the play-by-play")

    for match in _FIRST_PLAY_CLAIM.finditer(text):
        sentence = _sentence_at(text, match.start())
        if _FIRST_ORDINAL.search(sentence):
            continue
        _add(sentence, "absolute first-claim cannot be verified against the play-by-play")

    for match in _NEVER_PLAY_CLAIM.finditer(text):
        sentence = _sentence_at(text, match.start())
        if re.search(r"\bpreseason never found\b", sentence, re.I):
            continue
        if re.search(
            r"never found the (?:end zone|paint|endzone)\b",
            sentence,
            re.I,
        ):
            aliases = _team_aliases(last_game, recap, schedule)
            lead = re.search(
                r"((?:the\s+)?[A-Za-z][A-Za-z .’-]+?)\s+never\s+",
                sentence,
                re.I,
            )
            team = ""
            if lead:
                token = re.sub(
                    r"^(?:the\s+)",
                    "",
                    " ".join(lead.group(1).lower().split()),
                    flags=re.I,
                )
                team = aliases.get(token) or ""
                if not team:
                    team = _alias_team(token, aliases) if " " not in token else ""
            if not team:
                if re.search(
                    r"\b(?:preseason|dress rehearsal|finale)\b",
                    sentence,
                    re.I,
                ):
                    continue
                _add(
                    sentence,
                    "absolute never-claim cannot be verified against the play-by-play",
                )
                continue
            scope = _claim_game_scope(
                text, match.start(), recap, last_game, schedule
            )
            td_box = recap
            if scope == "prior":
                td_box = (recap or {}).get("prior") or recap
            if scope == "other":
                _add(
                    sentence,
                    "absolute never-claim cannot be verified against the play-by-play",
                )
                continue
            td_n = official_count_by_team(td_box, "td").get(team, 0)
            if td_n == 0:
                continue
            _add(
                sentence,
                f"never-claim is false: {team} scored {td_n} "
                f"touchdowns in the bound game",
            )
            continue
        _add(sentence, "absolute never-claim cannot be verified against the play-by-play")
    return issues


def _check_team_yards(
    text: str,
    recap: dict | None,
    last_game: dict | None,
    schedule=None,
) -> list[str]:
    """Team rushing/passing totals vs last-game and prior-game boxes."""
    if not text or not recap:
        return []
    last_rush = official_box_yards_by_team(recap, "rush", "last")
    prior_rush = official_box_yards_by_team(recap, "rush", "prior")
    older_rush = official_box_yards_by_team(recap, "rush", "older")
    last_pass = official_box_yards_by_team(recap, "pass", "last")
    prior_pass = official_box_yards_by_team(recap, "pass", "prior")
    if not last_rush and not prior_rush and not last_pass and not prior_pass:
        return []
    prior_labels = _prior_game_labels(recap)
    last_labels = _last_game_labels(last_game, recap)
    aliases = _team_aliases(last_game, recap, schedule)
    players = _player_aliases(recap)
    player_rush = _leader_stat_yards(recap, "rushing")
    player_pass = _leader_stat_yards(recap, "passing")
    issues = []

    def _bare_code(subject: str) -> str:
        compact = _norm_team_phrase(subject).replace(".", "").replace(" ", "")
        if compact.upper() in _NFL_ABBR and compact.isalpha() and len(compact) <= 3:
            return compact.upper()
        return ""

    def _expected_rush(subject: str) -> tuple[str, int | None]:
        token = " ".join((subject or "").lower().split()).strip(" '")
        code = _bare_code(subject)
        if code and code in last_rush:
            return ("KC" if code == "KC" else code), last_rush.get(code)
        if code and code in prior_rush:
            return f"prior {code}", prior_rush.get(code)
        if token in prior_labels or any(
            re.search(rf"\b{re.escape(lab)}\b", token) for lab in prior_labels
        ):
            return "prior KC", prior_rush.get("KC")
        if token in last_labels or any(
            re.search(rf"\b{re.escape(lab)}\b", token) for lab in last_labels
        ):
            named = _team_code(token, aliases)
            if named and named != "KC" and named in last_rush:
                return named, last_rush.get(named)
            return "last KC", last_rush.get("KC")
        team = _team_code(token, aliases)
        if team == "KC":
            return "KC", last_rush.get("KC")
        if team and team in last_rush:
            return team, last_rush.get(team)
        if team and team in prior_rush:
            return f"prior {team}", prior_rush.get(team)
        return token or "team", None

    def _expected_pass(subject: str) -> tuple[str, int | None]:
        token = " ".join((subject or "").lower().split()).strip(" '")
        code = _bare_code(subject)
        team = code or _team_code(token, aliases)
        if code and code in last_pass:
            return ("KC" if code == "KC" else code), last_pass.get(code)
        if code and code in prior_pass:
            return f"prior {code}", prior_pass.get(code)
        if token in prior_labels:
            return "prior KC", prior_pass.get("KC")
        if token in last_labels or any(
            re.search(rf"\b{re.escape(lab)}\b", token) for lab in last_labels
        ):
            if team and team != "KC" and team in last_pass:
                return team, last_pass.get(team)
            return "last KC", last_pass.get("KC")
        if team == "KC":
            return "KC", last_pass.get("KC")
        if team and team in last_pass:
            return team, last_pass.get(team)
        if team and team in prior_pass:
            return f"prior {team}", prior_pass.get(team)
        return token or "team", None

    for match in _TEAM_GROUND.finditer(text):
        try:
            yards = int(match.group(2))
        except (TypeError, ValueError):
            continue
        if _player_last(match.group(1)) in players:
            continue
        subject = _ground_subject(match.group(1), aliases)
        if not subject:
            continue
        scope = _claim_game_scope(
            text, match.start(), recap, last_game, schedule
        )
        if scope == "other":
            continue
        if scope == "prior":
            label, official = "prior KC", prior_rush.get("KC")
            named = _alias_team(subject, aliases)
            if named and named != "KC" and named in prior_rush:
                label, official = f"prior {named}", prior_rush.get(named)
        else:
            label, official = _expected_rush(subject)
        if official is None:
            continue
        if yards != official:
            issues.append(
                f"team rushing {yards} disagrees with ESPN {official} for "
                f"{label} ({match.group(0)!r})"
            )

    for match in list(_TEAM_RUSH_YARDS.finditer(text)) + list(
        _RAN_FOR_YARDS.finditer(text)
    ):
        try:
            yards = int(match.group(1))
        except (TypeError, ValueError):
            continue
        sentence = _sentence_at(text, match.start())
        if not re.search(r"\bteam\s+rush", match.group(0), re.I):
            if _player_owns_stat(text, match.start(), players, aliases):
                continue
            if re.search(
                r"\b(?:the\s+)?miami\s+box\b|"
                r"\bmiami['’]s\s+\d+\s+rush\b",
                sentence,
                re.I,
            ) and yards == last_rush.get("KC"):
                continue
        # "ran for 12" without yards is a play gain (Araiza's punt-formation
        # snap). Only treat the yardless form as a team total when a club
        # is named: "a Raiders team that ran for 189".
        if (
            re.search(r"\b(?:ran|rushed) for\b", match.group(0), re.I)
            and not re.search(r"yards", match.group(0), re.I)
            and not (
                _explicit_box_subject(
                    _box_clause_at(text, match.start()), aliases
                )
                or _bound_box_team(text, match.start(), aliases)
            )
        ):
            continue
        scope = _claim_game_scope(
            text, match.start(), recap, last_game, schedule
        )
        if scope == "other":
            team_guess = _explicit_box_subject(
                _box_clause_at(text, match.start()), aliases
            ) or _bound_box_team(text, match.start(), aliases)
            if (
                (
                    team_guess == "KC"
                    or re.search(
                        r"\b(?:kansas city|the chiefs|\bkc\b)\b",
                        sentence,
                        re.I,
                    )
                )
                and _unbound_week_or_venue(
                    text, match.start(), recap, last_game, schedule
                )
            ):
                issues.append(
                    f"team rushing {yards} cannot be verified against a bound "
                    f"ESPN box ({_claim_quote(text, match)!r})"
                )
            continue
        if (
            re.search(r"on the ground", match.group(0), re.I)
            and re.search(r"\bor\b", sentence)
            and scope != "prior"
        ):
            last_named_ground = any(
                re.search(rf"\b{re.escape(lab)}\b", sentence, re.I)
                for lab in last_labels
            )
            if not last_named_ground:
                continue
        clause = _box_clause_at(text, match.start())
        explicit = _explicit_box_subject(clause, aliases)
        if not explicit:
            lead = _RUSH_SUBJECT_LEAD.match(clause.strip()) or _HAD_BOX_LEAD.match(
                clause.strip()
            )
            if lead:
                explicit = _alias_team(lead.group(1), aliases)
        team = explicit or _bound_box_team(text, match.start(), aliases)
        team_had = bool(
            re.search(
                r"\b(?:kansas city|the chiefs|\bkc\b)\s+"
                r"(?:had|finished|managed|was|were|ran for|rushed for)\b",
                sentence,
                re.I,
            )
        )
        if (
            not re.search(r"\bteam\s+rush", match.group(0), re.I)
            and not team_had
            and (
                (yards in player_rush.values() and not team)
                or re.search(
                    r"\b(?:running back|individual|from \w+ alone|"
                    r"has reached|no \w+ (?:running )?back)\b",
                    sentence,
                    re.I,
                )
            )
        ):
            continue
        near = text[max(0, match.start() - 20) : match.end() + 16]
        if re.search(
            rf"\b(?:allowed|gave up|yielded)\b.{{0,20}}{yards}\b|"
            rf"\b{yards}\s+allowed\b",
            near,
            re.I,
        ) and re.search(r"rush|ground", match.group(0), re.I):
            opp_abbr = ((recap or {}).get("oppAbbr") or "").strip().upper()
            official = last_rush.get(opp_abbr) if scope != "prior" else prior_rush.get(
                ((recap or {}).get("prior") or {}).get("oppAbbr") or ""
            )
            if official is not None and yards != official:
                issues.append(
                    f"team rushing {yards} disagrees with ESPN {official} "
                    f"allowed ({match.group(0)!r})"
                )
            continue
        if re.search(r"on the ground", match.group(0), re.I):
            ground = _TEAM_GROUND.search(sentence)
            if ground and _ground_subject(ground.group(1), aliases):
                continue
            if re.search(
                r"\b(?:squeezed|held|limited|allowed|kept)\b",
                sentence,
                re.I,
            ):
                continue
        if scope == "prior":
            label, official = "prior KC", prior_rush.get("KC")
            if team and team != "KC" and team in prior_rush:
                label, official = f"prior {team}", prior_rush.get(team)
        elif scope == "older":
            label, official = "older KC", older_rush.get("KC")
            if team and team != "KC" and team in older_rush:
                label, official = f"older {team}", older_rush.get(team)
        else:
            label, official = _expected_rush(team) if team else ("team", None)
        if official is None:
            if team and team != "KC" and team in last_rush:
                official = last_rush[team]
                label = team
            elif team and team in prior_rush and team != "KC":
                official = prior_rush[team]
                label = f"prior {team}"
            else:
                official = last_rush.get("KC")
                label = "KC"
        if official is None:
            continue
        names_prior = bool(re.search(r"\bprior\b", sentence, re.I)) or any(
            re.search(rf"\b{re.escape(lab)}\b", sentence, re.I)
            for lab in prior_labels
        )
        last_named = any(
            re.search(rf"\b{re.escape(lab)}\b", clause, re.I)
            for lab in last_labels
        )
        if scope == "prior" and yards == prior_rush.get("KC"):
            official = prior_rush.get("KC")
            label = "prior KC"
        elif scope == "older" and yards == older_rush.get("KC"):
            official = older_rush.get("KC")
            label = "older KC"
        elif names_prior and yards == prior_rush.get("KC"):
            official = prior_rush.get("KC")
            label = "prior KC"
        elif (
            names_prior
            and yards != last_rush.get("KC")
            and not last_named
            and not (
                explicit and explicit != "KC" and explicit in last_rush
            )
        ):
            official = prior_rush.get("KC")
            label = "prior KC"
            if official is None:
                continue
        if re.search(
            r"\b(?:saw|allowed|gave up|yielded)\b",
            clause,
            re.I,
        ) and yards in {last_rush.get("KC"), prior_rush.get("KC")}:
            continue
        if yards == official:
            continue
        if team and team in last_rush and yards == last_rush[team]:
            continue
        if scope == "prior" and team and team in prior_rush and yards == prior_rush[team]:
            continue
        if scope == "older" and team and team in older_rush and yards == older_rush[team]:
            continue
        # A number that is another club's official total stays theirs when
        # the subject is the other club or unknown — never when it is KC,
        # and never when the number is only a prior KC leftover.
        if not explicit and label in {"KC", "last KC", "team"}:
            other_totals = {
                value
                for key, value in {**last_rush, **prior_rush}.items()
                if key and key != "KC" and value is not None
            }
            if yards in other_totals:
                continue
        issues.append(
            f"team rushing {yards} disagrees with ESPN {official} for "
            f"{label} ({_claim_quote(text, match)!r})"
        )

    for match in _TEAM_PASS_YARDS.finditer(text):
        try:
            yards = int(match.group(1))
        except (TypeError, ValueError):
            continue
        # Player passing lines ("246 yards") sit next to a completion mark.
        window = text[max(0, match.start() - 40) : match.end()]
        if _PASS_LINE.search(window) or re.search(r"\d+\s*-\s*of\s*-\s*\d+", window, re.I):
            continue
        subject = _subject_clause(text, match.start())
        label, official = _expected_pass(subject)
        if official is None:
            team = _bound_team(text, match.start(), match.end(), aliases, {})
            if team and team in last_pass:
                official = last_pass[team]
                label = team
            else:
                official = last_pass.get("KC")
                label = "KC"
        if official is None or yards == official:
            continue
        if yards in player_pass.values():
            continue
        if subject and _team_code(subject, aliases) == "KC":
            pass
        elif yards in last_pass.values() or yards in prior_pass.values():
            continue
        issues.append(
            f"team passing {yards} disagrees with ESPN {official} for "
            f"{label} ({match.group(0)!r})"
        )

    for match in _PLAYER_RUSH_YARDS.finditer(text):
        name = match.group(1) or match.group(3) or match.group(5) or ""
        raw = match.group(2) or match.group(4) or match.group(6) or ""
        try:
            yards = int(raw)
        except (TypeError, ValueError):
            continue
        last = _player_last(name)
        official = _lookup_player(player_rush, name)
        if official is None:
            continue
        if yards == official:
            continue
        issues.append(
            f"player rushing {yards} disagrees with ESPN {official} for "
            f"{last} ({match.group(0)!r})"
        )
    def _rushes_from(box: dict | None) -> dict[str, int]:
        """Rush counts keyed by full name; unique last names stay as fallback.

        Two Johnsons in the same box (Josh 2, Emmett 23) used to share the
        `johnson` key, so Emmett's carry line leftovered against Josh.
        """

        def _rushes(row: dict):
            try:
                return int(row.get("rushes"))
            except (TypeError, ValueError):
                return None

        return _index_player_values((box or {}).get("touches") or [], _rushes)

    player_rushes: dict[str, int] = _rushes_from(recap)
    for match in _PLAYER_CARRY_LINE.finditer(text):
        name = match.group("name") or ""
        last = _player_last(name)
        if not last:
            continue
        if _other_club_contest(text, match, recap, last_game, schedule):
            continue
        scope = _bound_claim_scope(
            text, match.start(), recap, last_game, schedule
        )
        if scope == "other":
            scope = ""
        box = recap
        rushes = player_rushes
        rush_yards = player_rush
        if scope in {"prior", "older"}:
            box = _scoped_recap(recap, scope)
            if not box:
                continue
            rushes = _rushes_from(box)
            rush_yards = _leader_stat_yards(box, "rushing")
        raw_carries = (
            match.group("c1")
            or match.group("c2")
            or match.group("c3")
            or match.group("c4")
        )
        raw_yards = (
            match.group("y1")
            or match.group("y2")
            or match.group("y3")
            or match.group("y4")
        )
        try:
            carries = int(raw_carries)
            yards = int(raw_yards)
        except (TypeError, ValueError):
            continue
        official_carries = _lookup_player(rushes, name)
        official_yards = _lookup_player(rush_yards, name)
        if official_carries is not None and carries != official_carries:
            issues.append(
                f"player carries {carries} disagrees with ESPN {official_carries} "
                f"for {last} ({match.group(0)!r})"
            )
            continue
        if official_yards is not None and yards != official_yards:
            issues.append(
                f"player rushing {yards} disagrees with ESPN {official_yards} "
                f"for {last} ({match.group(0)!r})"
            )
    return issues


def _box_int(block: dict | None, key: str):
    raw = (block or {}).get(key) or ""
    match = re.search(r"\d+", str(raw))
    if not match:
        return None
    try:
        return int(match.group(0))
    except (TypeError, ValueError):
        return None


def _box_clocks(recap: dict | None) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {
        "KC": set(),
        "OPP": set(),
        "prior KC": set(),
        "prior OPP": set(),
        "older KC": set(),
        "older OPP": set(),
    }
    kc = (recap or {}).get("kc") or {}
    opp = (recap or {}).get("opp") or {}
    prior_block = (recap or {}).get("prior") or {}
    prior_kc = prior_block.get("kc") or {}
    prior_opp = prior_block.get("opp") or {}
    older_block = (recap or {}).get("older") or {}
    older_kc = older_block.get("kc") or {}
    older_opp = older_block.get("opp") or {}
    if kc.get("possessionTime"):
        out["KC"].add(str(kc["possessionTime"]).strip())
    if opp.get("possessionTime"):
        out["OPP"].add(str(opp["possessionTime"]).strip())
    if prior_kc.get("possessionTime"):
        out["prior KC"].add(str(prior_kc["possessionTime"]).strip())
    if prior_opp.get("possessionTime"):
        out["prior OPP"].add(str(prior_opp["possessionTime"]).strip())
    if older_kc.get("possessionTime"):
        out["older KC"].add(str(older_kc["possessionTime"]).strip())
    if older_opp.get("possessionTime"):
        out["older OPP"].add(str(older_opp["possessionTime"]).strip())
    return out


def _possession_clock_is_game_or_segment(text: str, match: re.Match) -> bool:
    """True for run-of-show ranges and game-clock phrases — never TOP."""
    clock = match.group(1)
    start = match.start(1)
    end = match.end(1)
    if clock == "0:00":
        return True
    around = text[max(0, start - 12) : min(len(text), end + 12)]
    if _SEGMENT_CLOCK_RANGE.search(around):
        return True
    after = text[end : end + 48]
    if _GAME_CLOCK_AFTER.match(after):
        return True
    try:
        minutes, seconds = clock.split(":")
        clock_secs = int(minutes) * 60 + int(seconds)
    except (TypeError, ValueError):
        clock_secs = None
    short_clock = clock_secs is not None and clock_secs <= 15 * 60
    if short_clock and re.match(r"\s*drive\b", after, re.I):
        return True
    if short_clock and re.search(
        r"(?:of\s+)?possession\s+in\s+the\s+"
        r"(?:first|second|third|fourth|opening)\s+quarter\b",
        after,
        re.I,
    ):
        return True
    before = text[max(0, start - 24) : start]
    if re.search(r"\b(?:Q[1-4]|quarter\s+[1-4])\s*$", before, re.I):
        return True
    if re.search(r"\bat\s+the\s*$", before, re.I) and re.match(
        r"^\s*mark\b", after, re.I
    ):
        return True
    if re.search(r"\bwith\s*$", before, re.I) and re.match(
        r"^\s*(?:to\s+go|left|remaining)\b", after, re.I
    ):
        return True
    return False


def _line_at(text: str, index: int) -> str:
    start = text.rfind("\n", 0, index) + 1
    end = text.find("\n", index)
    if end < 0:
        end = len(text)
    return text[start:end]


def _is_own_box_claim(text: str, match: re.Match) -> bool:
    """True for 'posting 28 of its own' — the subject's column, not allowed."""
    window = text[match.start() : min(len(text), match.end() + 24)]
    return bool(re.search(r"\bof (?:its|their|our) own\b", window, re.I))


def _claim_is_allowed_box(text: str, match: re.Match) -> bool:
    """True when allowed/gave up governs this number or clock, not a neighbor.

    'Kansas City just allowed 28 first downs and 35:42' flips. 'Gave up
    35:42 and 18 first downs' flips both tokens. '8-of-16 allowed, which
    handed Miami 34:21' does not — that allowed is third down. 'Posting
    28 of its own' stays on the subject.
    """
    if _is_own_box_claim(text, match):
        return False
    token = match.group(1) if match.lastindex else match.group(0)
    near = text[max(0, match.start() - 56) : min(len(text), match.end() + 24)]
    token_re = re.escape(str(token))
    verb = r"(?:allowed|gave up|yielded|surrendered|spotted)"
    return bool(
        re.search(
            rf"\b{verb}\s+(?:just\s+)?"
            rf"(?:"
            rf"\d{{1,2}}\s+first downs?\s+and\s+"
            rf"|"
            rf"\d{{1,2}}:\d{{2}}\s+and\s+"
            rf")?"
            rf"(?:(?:of\s+)?(?:possession|clock)\s+)?"
            rf"{token_re}\b|"
            rf"\b{token_re}(?:\s+first downs?)?"
            rf"(?:\s+and\s+(?:\d{{1,2}}:\d{{2}}|\d{{1,2}}\s+first downs?))?"
            rf"(?:\s+of\s+(?:possession|clock))?"
            rf"\s+{verb}\b",
            near,
            re.I,
        )
    )


def _flip_allowed_box_team(team: str, sentence: str, opp_abbr: str) -> str:
    """KC allowed X is the opponent box; the opponent allowed X is KC's."""
    opp = (opp_abbr or "").strip().upper()
    named = (team or "").strip().upper()
    if not named and re.search(
        r"\b(?:kansas city|the chiefs|\bkc\b)\b", sentence or "", re.I
    ):
        named = "KC"
    if named == "KC":
        return opp or named
    if opp and named == opp:
        return "KC"
    return team


def _kc_owns_possession_verb(
    text: str, match: re.Match, aliases: dict[str, str]
) -> bool:
    """whatWorked TOP lines and 'sat on the football' with a KC subject."""
    sent = _sentence_at(text, match.start())
    if _claim_is_allowed_box(text, match):
        return False
    line = _line_at(text, match.start()).strip()
    for blob in (sent, line):
        clipped = re.sub(
            r"^\s*against\s+(?:the\s+)?[A-Za-z][A-Za-z'’.-]*(?:\s+[A-Za-z][A-Za-z'’.-]*){0,2}\s+",
            "",
            blob or "",
            flags=re.I,
        )
        lead = re.match(
            r"\s*(?:the\s+)?([A-Z][A-Za-z'’.-]+(?:\s+[A-Z][A-Za-z'’.-]+){0,2})",
            clipped,
        )
        if lead:
            named = _alias_team(lead.group(1), aliases)
            if named and named != "KC":
                return False
    held_subj = re.search(
        r"((?:the\s+)?[A-Z][A-Za-z'’.-]+(?:\s+[A-Z][A-Za-z'’.-]+){0,2})\s+"
        r"(?:held|hold(?:s|ing)?)\s+(?:the ball|it)\b",
        sent,
    )
    if held_subj:
        named = _alias_team(held_subj.group(1), aliases)
        if named and named != "KC":
            return False
    if re.search(r"\band held the ball\b", sent, re.I):
        lead = re.match(
            r"\s*(?:the\s+)?([A-Z][A-Za-z'’.-]+(?:\s+[A-Z][A-Za-z'’.-]+){0,2})",
            sent,
        )
        if lead:
            named = _alias_team(lead.group(1), aliases)
            if named and named != "KC":
                return False
    line = _line_at(text, match.start()).strip()
    if _KC_VOICED_TOP.match(line) or _KC_VOICED_TOP.match("\n" + line):
        return True
    window = _box_clause_at(text, match.start())
    blob = (window or line).strip()
    if re.match(r"against\s+", blob, re.I) and re.search(
        r"\b(?:sat on the (?:ball|football)|held the ball|"
        r"of clock|of possession)\b",
        blob,
        re.I,
    ):
        return True
    if re.search(
        r"\bsat on\s+(?:the\s+)?(?!ball\b|football\b)[A-Za-z]{3,}",
        window or sent,
        re.I,
    ):
        return True
    sat_on_ball = bool(
        _SAT_ON_BALL.search(window or "") or _SAT_ON_BALL.search(sent or "")
    )
    if sat_on_ball or re.search(
        r"\bheld the ball\b|\bheld it\b|\bhold(?:s|ing)? the ball\b",
        window,
        re.I,
    ):
        held_subj = re.search(
            r"((?:the\s+)?[A-Z][A-Za-z'’.-]+(?:\s+[A-Z][A-Za-z'’.-]+){0,2})\s+"
            r"(?:held|hold(?:s|ing)?)\s+(?:the ball|it)\b",
            window,
        )
        if held_subj:
            named = _alias_team(held_subj.group(1), aliases)
            if named and named != "KC":
                return False
        if re.search(
            r"\b(?:kansas city|the chiefs)\b",
            _scrub_box_labels(window),
            re.I,
        ):
            return True
        if re.match(r"against\s+", window.strip(), re.I):
            return True
        if sat_on_ball:
            return True
    if re.match(r"against\s+", (sent or "").strip(), re.I) and re.search(
        r"\b(?:they|of clock|of possession|sat on|held the ball)\b",
        sent,
        re.I,
    ):
        return True
    return False


def _possession_held_by_named_team(text: str, match: re.Match) -> bool:
    """True when the same clause claims TOP with possession wording."""
    start, end = _stat_clause_span(text, match.start())
    sent_start, sent_end = _sentence_span(text, match.start())
    clause_start, clause_end = _box_clause_span(text, match.start())
    left = max(start, sent_start, clause_start)
    # 37:00's colon is a clause break, so keep a short tail after the clock,
    # but never leave this sentence or this box clause.
    right = min(sent_end, clause_end, max(end, match.end() + 48))
    if right <= left:
        return False
    return bool(_POSSESSION_HELD.search(text[left:right]))


def _clock_tied_to_subject(text: str, match: re.Match) -> bool:
    """True when this clock is a team TOP, not a scoring or segment time.

    An M:SS is a possession claim only when possession wording sits in the
    same clause, or when the clock is in a first-downs / yards stat list.
    """
    if _possession_clock_is_game_or_segment(text, match):
        return False
    after = text[match.end() : match.end() + 48]
    if re.match(r"\s*drive\b", after, re.I):
        return True
    if re.search(
        r"(?:of\s+)?possession\s+in\s+the\s+"
        r"(?:first|second|third|fourth|opening)\s+quarter\b",
        after,
        re.I,
    ):
        return True
    if re.search(r"possession|clock", match.group(0), re.I):
        return True
    sent_start, sent_end = _sentence_span(text, match.start())
    clause_start, clause_end = _box_clause_span(text, match.start())
    left = max(sent_start, clause_start, match.start() - 48)
    prefix = text[left : match.start()]
    if _FIRST_DOWNS_AND_CLOCK.search(prefix):
        return True
    if re.search(
        r"(?:rush(?:ing)?(?:\s+yards)?|pass(?:ing)?(?:\s+yards)?|"
        r"total yards)\s+and\s*$",
        prefix,
        re.I,
    ):
        return True
    clause = text[max(clause_start, sent_start) : min(clause_end, sent_end)]
    if _HAD_BOX_LEAD.match(clause.strip()) and (
        _FIRST_DOWNS.search(clause) or _BOX_RUSH.search(clause)
    ):
        return True
    if _possession_held_by_named_team(text, match):
        return True
    # "Miami held the ball 34:21 and Kansas City 28:55" carries TOP.
    prev = text[max(sent_start, 0) : max(clause_start, sent_start)]
    if _POSSESSION_HELD.search(prev) and re.search(
        r"\b(?:the\s+)?[A-Z][A-Za-z. '’-]+\s*$",
        clause[: max(0, match.start() - max(clause_start, sent_start))],
    ):
        return True
    return False


def _stat_phrase_window(text: str, match: re.Match) -> str:
    """Local phrase around this number, split so an average does not
    poison a later 'had N on Sunday'."""
    start = match.start()
    end = match.end()
    left = max(0, start - 56)
    prefix = text[left:start]
    for sep in (
        ";",
        ". ",
        ", and ",
        " and had ",
        " and finished ",
        " but only ",
        " coming in",
    ):
        idx = prefix.rfind(sep)
        if idx >= 0:
            left = left + idx + len(sep)
    right = min(len(text), end + 56)
    suffix = text[end:right]
    for sep in (";", ". ", ", and "):
        idx = suffix.find(sep)
        if idx >= 0:
            right = end + idx
    return text[left:right]


def _against_non_recap_team(
    text: str,
    recap: dict | None,
    last_game: dict | None,
    schedule=None,
) -> bool:
    """True for 'against Denver' when that club is not last or prior."""
    hit = _AGAINST_OTHER_TEAM.search(text or "")
    if not hit:
        return False
    named = _alias_leading_phrase(
        re.sub(r"(?i)^against\s+(?:the\s+)?", "", hit.group(0)),
        _team_aliases(last_game, recap, schedule),
    )
    if not named or named == "KC":
        return False
    return named not in _recap_box_teams(last_game, recap)


def _named_week_average_is_box(
    text: str,
    match: re.Match,
    recap: dict | None,
    last_game: dict | None,
    schedule=None,
) -> bool:
    """True when 'averaged' is the only rate word and Week N is a recap game.

    'Las Vegas averaged 18 first downs in Week 4' is that week's box, not
    a season rate. Per-game / 'a game' / through-N-weeks stay rates.
    """
    window = _stat_phrase_window(text, match)
    if re.search(
        r"per[-\s]?game|(?:first downs?|averaged?)\s+a game|"
        r"through\s+\w+\s+weeks?|coming in\b",
        window,
        re.I,
    ):
        return False
    if not re.search(r"\baveraged?\b", window, re.I):
        return False
    sentence = _sentence_at(text, match.start())
    if not re.search(r"\bweek\s+\d+\b", sentence, re.I):
        return False
    return _claim_game_scope(
        text, match.start(), recap, last_game, schedule
    ) in {"last", "prior"}


def _stat_is_rate_or_other_game(
    text: str,
    match: re.Match,
    recap: dict | None = None,
    last_game: dict | None = None,
    schedule=None,
) -> bool:
    """True for per-game / average rates, or a box from some other club.

    Week N and 'season low' stay checkable when we have that game's box.
    'Against Indianapolis' is a prior-box label, not a skip.
    A named played week plus 'averaged' is still that week's box.
    """
    if _RATE_OR_OTHER_GAME.search(_stat_phrase_window(text, match)):
        if _named_week_average_is_box(
            text, match, recap, last_game, schedule
        ):
            return _against_non_recap_team(
                _sentence_at(text, match.start()), recap, last_game, schedule
            )
        return True
    return _against_non_recap_team(
        _sentence_at(text, match.start()), recap, last_game, schedule
    )


def _apply_prior_box_possession_scope(
    sentence: str,
    recap: dict | None,
    scope: str,
    clock_at: int = 0,
    last_game: dict | None = None,
    schedule=None,
) -> str:
    """'prior box' scopes clocks after it, not a clock with its own last-game cue."""
    if not (recap or {}).get("prior"):
        return scope
    hit = re.search(r"\bprior box\b", sentence or "", re.I)
    if not hit:
        return scope
    if clock_at < hit.start():
        return scope
    suffix = sentence[hit.start() :]
    local = _claim_game_scope(
        suffix,
        max(0, clock_at - hit.start()),
        recap,
        last_game,
        schedule,
    )
    if local in {"last", "other", "older"}:
        return local
    return "prior"


def _possession_owner_after_clock(
    text: str, match: re.Match, aliases: dict[str, str]
) -> str:
    """'37:00 of possession stays on Indianapolis' names the owner after TOP."""
    tail = text[match.end() : match.end() + 64]
    stayed = re.search(
        r"\bstays?\s+on\s+(?:the\s+)?([A-Za-z][A-Za-z '’-]+)",
        tail,
        re.I,
    )
    if not stayed:
        return ""
    return _alias_team(stayed.group(1), aliases)


def _check_box_clocks(
    text: str,
    recap: dict | None,
    last_game: dict | None,
    schedule=None,
) -> list[str]:
    """Possession, first downs, and game-yard totals vs the right box."""
    if not text:
        return []
    issues = []
    clocks = _box_clocks(recap)
    last_clocks = clocks["KC"] | clocks["OPP"]
    prior_clocks = clocks["prior KC"] | clocks["prior OPP"]
    older_clocks = clocks.get("older KC", set()) | clocks.get("older OPP", set())
    allowed_clocks = set(last_clocks)
    aliases = _team_aliases(last_game, recap, schedule)
    prior_labels = _prior_game_labels(recap)
    kc = (recap or {}).get("kc") or {}
    prior = ((recap or {}).get("prior") or {}).get("kc") or {}
    prior_opp = ((recap or {}).get("prior") or {}).get("opp") or {}

    for match in _POSSESSION_CLOCK.finditer(text):
        if _possession_clock_is_game_or_segment(text, match):
            continue
        sentence = _sentence_at(text, match.start())
        if re.search(r"\bchant\b|\bbefore the\b.*\bpossession edge\b", sentence, re.I):
            continue
        clock = match.group(1)
        sent_start, _sent_end = _sentence_span(text, match.start())
        scope = _apply_prior_box_possession_scope(
            sentence,
            recap,
            _claim_game_scope(text, match.start(), recap, last_game, schedule),
            match.start() - sent_start,
            last_game,
            schedule,
        )
        clause = _box_clause_at(text, match.start())
        explicit = _explicit_box_subject(clause, aliases)
        if _kc_owns_possession_verb(text, match, aliases):
            explicit = "KC"
        if scope == "other":
            if (
                explicit == "KC"
                or _kc_owns_possession_verb(text, match, aliases)
            ) and _unbound_week_or_venue(
                text, match.start(), recap, last_game, schedule
            ):
                issues.append(
                    f"possession {clock} cannot be verified against a bound "
                    f"ESPN box ({_clock_quote(text, match)!r})"
                )
            continue
        if scope == "prior":
            bound_clocks = prior_clocks
        elif scope == "older":
            bound_clocks = older_clocks
        else:
            bound_clocks = last_clocks
        if not bound_clocks:
            continue
        if clock not in bound_clocks and clock.replace(":", ".") not in bound_clocks:
            # Bare clock that is nobody's TOP — only flag when it claims possession.
            # Look behind for 'possession 8:42'; the regex already eats
            # '8:42 of possession' after the time. Do not treat kickoff
            # '12:00 PM' plus later 'the clock' as a TOP claim.
            prefix = text[max(0, match.start() - 40) : match.start()]
            if re.search(r"\b(?:AM|PM)\b", text[match.end() : match.end() + 8], re.I):
                continue
            if re.search(r"possession of the\b", prefix, re.I):
                continue
            if (
                re.search(r"possession|clock", match.group(0), re.I)
                or re.search(r"(?:of\s+)?possession\b(?!\s+of\b)", prefix, re.I)
                or _clock_tied_to_subject(text, match)
            ):
                issues.append(
                    f"possession {clock} is not on the ESPN box "
                    f"({match.group(0)!r}; official {sorted(bound_clocks)})"
                )
            continue
        sentence = _sentence_at(text, match.start())
        clause = _box_clause_at(text, match.start())
        explicit = _explicit_box_subject(clause, aliases)
        if _kc_owns_possession_verb(text, match, aliases):
            explicit = "KC"
        if scope == "prior":
            team = explicit or _bound_possession_in_clause(
                text, match, aliases
            ) or (
                _possession_owner_after_clock(text, match, aliases)
            )
            prior_opp_abbr = (
                ((recap or {}).get("prior") or {}).get("oppAbbr") or ""
            ).strip().upper()
            prior_allowed = clocks["prior KC"] | clocks["prior OPP"]
            if clock in prior_allowed or clock.replace(":", ".") in prior_allowed:
                if (
                    team == "KC"
                    and clock not in clocks["prior KC"]
                    and clock in clocks["prior OPP"]
                ):
                    issues.append(
                        f"possession {clock} is prior "
                        f"{prior_opp_abbr or 'OPP'} clock, not KC "
                        f"({_clock_quote(text, match)!r})"
                    )
                elif (
                    team
                    and prior_opp_abbr
                    and team == prior_opp_abbr
                    and clock not in clocks["prior OPP"]
                    and clock in clocks["prior KC"]
                    and _clock_tied_to_subject(text, match)
                ):
                    issues.append(
                        f"possession {clock} is prior KC clock, not "
                        f"{prior_opp_abbr} ({_clock_quote(text, match)!r})"
                    )
                continue
            if prior_allowed and re.search(
                r"possession|clock", match.group(0), re.I
            ):
                issues.append(
                    f"possession {clock} is not on the prior-game ESPN box "
                    f"({match.group(0)!r}; official "
                    f"{sorted(prior_allowed)})"
                )
            continue
        team = explicit or _bound_possession_in_clause(text, match, aliases)
        if _claim_is_allowed_box(text, match):
            team = _flip_allowed_box_team(
                team,
                sentence,
                ((recap or {}).get("oppAbbr") or ""),
            )
        after = text[match.end() : match.end() + 48]
        if (
            team == "KC"
            and clock not in clocks["KC"]
            and _clock_tied_to_subject(text, match)
            and (
                re.match(r"\s*drive\b", after, re.I)
                or re.search(
                    r"(?:(?:of\s+)?possession\s+)?in\s+the\s+"
                    r"(?:first|second|third|fourth|opening)\s+quarter\b",
                    after,
                    re.I,
                )
            )
        ):
            issues.append(
                f"possession {clock} is not a KC game clock "
                f"({_clock_quote(text, match)!r})"
            )
            continue
        owners = [side for side, bag in clocks.items() if clock in bag]
        # A clock that only appears on the opponent box binds to them
        # unless the local subject is explicitly KC.
        if owners == ["OPP"] and team != "KC":
            continue
        opp_label = (
            ((recap or {}).get("oppAbbr") or "OPP").strip() or "OPP"
        )
        quoted = _clock_quote(text, match)
        if team == "KC" and clock not in clocks["KC"] and clock in clocks["OPP"]:
            issues.append(
                f"possession {clock} is {opp_label} clock, not KC "
                f"({quoted!r})"
            )
            continue
        if (
            team
            and team == opp_label.upper()
            and clock in clocks["KC"]
            and clock not in clocks["OPP"]
            and _clock_tied_to_subject(text, match)
        ):
            issues.append(
                f"possession {clock} is KC clock, not {opp_label} "
                f"({quoted!r})"
            )

    def _clock_secs(raw: str):
        try:
            minutes, seconds = raw.split(":")
            return int(minutes) * 60 + int(seconds)
        except (TypeError, ValueError):
            return None

    for match in _DOMINATED_CLOCK.finditer(text):
        left, right = match.group(1), match.group(2)
        left_s, right_s = _clock_secs(left), _clock_secs(right)
        if left_s is None or right_s is None:
            continue
        if left_s < right_s:
            issues.append(
                f"dominated possession {left} to {right} is the losing clock "
                f"({match.group(0)!r})"
            )
    for match in _HALF_CLOCK.finditer(text):
        clock = match.group(1) or match.group(2)
        secs = _clock_secs(clock or "")
        if secs is not None and secs > 30 * 60:
            issues.append(
                f"possession {clock} cannot fit in a half "
                f"({match.group(0)!r})"
            )
    for match in _QUARTER_CLOCK.finditer(text):
        clock = match.group(1) or match.group(2)
        secs = _clock_secs(clock or "")
        if secs is not None and secs > 15 * 60:
            issues.append(
                f"possession {clock} cannot fit in a quarter "
                f"({match.group(0)!r})"
            )

    kc_fd = _box_int(kc, "firstDowns")
    opp_fd = _box_int((recap or {}).get("opp"), "firstDowns")
    prior_fd = _box_int(prior, "firstDowns")
    prior_opp_fd = _box_int(prior_opp, "firstDowns")
    opp_abbr = ((recap or {}).get("oppAbbr") or "").strip().upper()
    prior_abbr = (
        ((recap or {}).get("prior") or {}).get("oppAbbr") or ""
    ).strip().upper()
    fd_hits = list(_FIRST_DOWNS.finditer(text))
    fd_hits.extend(_FIRST_DOWN_VOLUME.finditer(text))
    seen_fd = {(hit.start(), hit.end()) for hit in fd_hits}
    for match in _HAD_ON_GAMEDAY.finditer(text):
        if not _FIRST_DOWNS.search(_sentence_at(text, match.start())):
            continue
        if any(start <= match.start() < end for start, end in seen_fd):
            continue
        fd_hits.append(match)
    for match in _OWN_FIRST_DOWNS.finditer(text):
        if not _FIRST_DOWNS.search(_sentence_at(text, match.start())):
            continue
        if any(start <= match.start() < end for start, end in seen_fd):
            continue
        fd_hits.append(match)
    for match in fd_hits:
        try:
            claimed = int(match.group(1))
        except (TypeError, ValueError):
            continue
        sentence = _sentence_at(text, match.start())
        if re.search(
            rf"\bchas(?:e|ing)\s+(?:the\s+)?{claimed}\b",
            sentence,
            re.I,
        ):
            continue
        if _stat_is_rate_or_other_game(
            text, match, recap, last_game, schedule
        ):
            continue
        clause = _box_clause_at(text, match.start())
        team = _bound_box_team(text, match.start(), aliases)
        explicit = _explicit_box_subject(clause, aliases)
        if _KC_VOICED_TOP.search(_line_at(text, match.start())):
            explicit = "KC"
        if explicit:
            team = explicit
        if _is_own_box_claim(text, match):
            lead = re.match(
                r"\s*(?:the\s+)?([A-Z][A-Za-z'’.-]+(?:\s+[A-Z][A-Za-z'’.-]+){0,2})",
                sentence,
            )
            if lead:
                named = _alias_team(lead.group(1), aliases)
                if named:
                    team = named
                    explicit = named
        elif _claim_is_allowed_box(text, match):
            team = _flip_allowed_box_team(team, sentence, opp_abbr)
        if (
            not explicit
            and team
            and opp_abbr
            and team == opp_abbr
            and kc_fd is not None
            and claimed == kc_fd
            and re.search(r"\bagainst\b", sentence, re.I)
            and not _claim_is_allowed_box(text, match)
        ):
            team = "KC"
        scope = _claim_game_scope(
            text, match.start(), recap, last_game, schedule
        )
        official = None
        label = team or "KC"
        if (
            not explicit
            and _kc_owned_box(clause)
            and not _claim_is_allowed_box(text, match)
        ):
            if scope == "prior" or any(
                re.search(rf"\b{re.escape(lab)}\b", sentence.lower())
                for lab in prior_labels
            ):
                official, label = prior_fd, "prior KC"
            else:
                official, label = kc_fd, "KC"
            if official is None or claimed == official:
                continue
            issues.append(
                f"first downs {claimed} disagrees with ESPN {official} for "
                f"{label} ({_claim_quote(text, match)!r})"
            )
            continue
        if scope == "other":
            if (
                team == "KC"
                or (
                    not team
                    and re.search(
                        r"\b(?:kansas city|the chiefs|\bkc\b)\b",
                        sentence,
                        re.I,
                    )
                )
            ) and _unbound_week_or_venue(
                text, match.start(), recap, last_game, schedule
            ):
                issues.append(
                    f"first downs {claimed} cannot be verified against a bound "
                    f"ESPN box ({_claim_quote(text, match)!r})"
                )
            continue
        if scope == "older":
            continue
        if scope == "prior":
            if team and prior_abbr and team == prior_abbr:
                official, label = prior_opp_fd, f"prior {team}"
            else:
                official, label = prior_fd, "prior KC"
            if official is None:
                continue
        elif team and team == opp_abbr:
            official, label = opp_fd, team
        elif team == "KC":
            official, label = kc_fd, "KC"
        elif any(
            re.search(rf"\b{re.escape(lab)}\b", sentence.lower())
            for lab in prior_labels
        ):
            official, label = prior_fd, "prior KC"
            if official is None:
                continue
        elif claimed in {kc_fd, opp_fd, prior_fd}:
            if (
                explicit
                and explicit not in {"", "KC", opp_abbr, prior_abbr}
                and re.search(
                    r"\bagainst\s+(?:kansas city|the chiefs|\bkc\b)",
                    sentence,
                    re.I,
                )
                and opp_fd is not None
                and claimed != opp_fd
            ):
                official, label = opp_fd, explicit
            else:
                continue
        else:
            official = kc_fd
        if official is None or claimed == official:
            continue
        issues.append(
            f"first downs {claimed} disagrees with ESPN {official} for "
            f"{label} ({_claim_quote(text, match)!r})"
        )

    for hit in _COMPARISON_TAIL.finditer(text):
        if not _FIRST_DOWNS.search(_sentence_at(text, hit.start())):
            continue
        if _claim_game_scope(
            text, hit.start(), recap, last_game, schedule
        ) == "other":
            continue
        team = _alias_team(hit.group(1), aliases)
        if not team:
            continue
        try:
            claimed_fd = int(hit.group(2))
        except (TypeError, ValueError):
            continue
        clock = hit.group(3)
        if team == "KC":
            official_fd, official_clock = kc_fd, clocks.get("KC") or set()
            fd_label, clock_label = "KC", opp_abbr or "OPP"
        elif team == opp_abbr:
            official_fd, official_clock = opp_fd, clocks.get("OPP") or set()
            fd_label, clock_label = team, "KC"
        elif team == prior_abbr:
            official_fd, official_clock = (
                prior_opp_fd,
                clocks.get("prior OPP") or set(),
            )
            fd_label, clock_label = f"prior {team}", "prior KC"
        else:
            continue
        quoted = _sentence_at(text, hit.start()).strip()
        if official_fd is not None and claimed_fd != official_fd:
            issues.append(
                f"first downs {claimed_fd} disagrees with ESPN {official_fd} "
                f"for {fd_label} ({quoted!r})"
            )
        if (
            official_clock
            and clock not in official_clock
            and clock.replace(":", ".") not in official_clock
        ):
            issues.append(
                f"possession {clock} is {clock_label} clock, not {team} "
                f"({quoted!r})"
            )

    kc_total = _box_int(kc, "totalYards")
    prior_total = _box_int(prior, "totalYards")
    prior_pass = _box_int(prior, "netPassingYards")
    kc_pass = _box_int(kc, "netPassingYards")
    for match in _GAME_YARDS.finditer(text):
        try:
            yards = int(match.group(1))
        except (TypeError, ValueError):
            continue
        sentence = _sentence_at(text, match.start()).lower()
        tail = text[match.end() : match.end() + 16].lower()
        if "passing" in sentence or "rush" in sentence or tail.startswith(" rushing"):
            continue
        if re.search(
            r"\b(?:carries|carry|walker|touches|threw for|mahomes|kelce|rice)\b",
            sentence,
        ):
            continue
        scope = _claim_game_scope(
            text, match.start(), recap, last_game, schedule
        )
        if scope == "other":
            continue
        if scope == "prior" or any(
            re.search(rf"\b{re.escape(lab)}\b", sentence) for lab in prior_labels
        ):
            official = prior_total
            label = "prior KC"
            prior_rush = _box_int(prior, "rushingYards")
            # 371 is Indy team net passing; 152 is Indy rushing — not the game total.
            if official and yards != official and yards == prior_pass:
                issues.append(
                    f"game yards {yards} is prior passing, not the "
                    f"{official}-yard Indianapolis total ({match.group(0)!r})"
                )
            elif official and yards != official and yards not in {
                kc_total,
                kc_pass,
                prior_pass,
                prior_rush,
                _box_int(kc, "rushingYards"),
            }:
                issues.append(
                    f"game yards {yards} disagrees with ESPN {official} for "
                    f"{label} ({match.group(0)!r})"
                )
    last_total = official_box_yards_by_team(recap, "total", "last")
    prior_total_map = official_box_yards_by_team(recap, "total", "prior")
    older_total_map = official_box_yards_by_team(recap, "total", "older")
    aliases = _team_aliases(last_game, recap, schedule)
    for match in _TOTAL_YARDS_CLAIM.finditer(text):
        try:
            yards = int(match.group(1))
        except (TypeError, ValueError):
            continue
        scope = _bound_claim_scope(
            text, match.start(), recap, last_game, schedule
        )
        if scope == "other":
            scope = ""
        start, end = _sentence_span(text, match.start())
        nl = text.rfind("\n", start, match.start())
        if nl >= 0:
            start = nl + 1
        window = text[start:end] or _line_at(text, match.start())
        if re.search(
            r"\b(?:first half|second half|opening drive|third drive|"
            r"in the\s+(?:first|second|third|fourth)\s+quarter)\b",
            window,
            re.I,
        ):
            continue
        team = _named_total_yards_team(window, aliases) or "KC"
        if scope == "prior":
            official = prior_total_map.get(team)
            label = f"prior {team}"
        elif scope == "older":
            official = older_total_map.get(team)
            label = f"older {team}"
        else:
            official = last_total.get(team)
            label = team
        if official is None or yards == official:
            continue
        opp_map = {
            "": last_total,
            "last": last_total,
            "prior": prior_total_map,
            "older": older_total_map,
        }.get(scope or "last", last_total)
        opp_hits = [
            abbr
            for abbr, value in (opp_map or {}).items()
            if abbr != "KC" and value == yards
        ]
        skip_names = _total_yards_opponent_names(
            recap, last_game, aliases, opp_hits
        )
        # Location-only opponent names ("in Las Vegas") are not a subject.
        skip_window = _LOCATION_TEAM.sub(" ", window)
        if opp_hits and any(
            re.search(_alias_pattern(name), skip_window, re.I)
            for name in skip_names
        ):
            continue
        issues.append(
            f"total yards {yards} disagrees with ESPN {official} for "
            f"{label} ({match.group(0)!r})"
        )
    return issues


def _box_drive_count(block: dict | None, recap_drives=None, side: str = ""):
    official = _box_int(block, "totalDrives")
    if official is not None:
        return official
    if recap_drives and side:
        raw = recap_drives.get(side)
        try:
            return int(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            return None
    return None


def _check_drive_counts(
    text: str,
    recap: dict | None,
    last_game: dict | None,
    schedule=None,
) -> list[str]:
    """Total Drives from the ESPN team box, if the copy names a count."""
    if not text:
        return []
    kc = (recap or {}).get("kc") or {}
    opp = (recap or {}).get("opp") or {}
    prior_block = (recap or {}).get("prior") or {}
    drives = (recap or {}).get("drives") or {}
    prior_drives = prior_block.get("drives") or {}
    kc_n = _box_drive_count(kc, drives, "KC")
    opp_n = _box_drive_count(opp, drives, "OPP")
    prior_kc_n = _box_drive_count(prior_block.get("kc") or {}, prior_drives, "KC")
    prior_opp_n = _box_drive_count(prior_block.get("opp") or {}, prior_drives, "OPP")
    if kc_n is None and opp_n is None and prior_kc_n is None and prior_opp_n is None:
        return []
    aliases = _team_aliases(last_game, recap, schedule)
    opp_abbr = ((recap or {}).get("oppAbbr") or "").strip().upper()
    prior_abbr = (prior_block.get("oppAbbr") or "").strip().upper()
    issues = []
    for match in _TOTAL_DRIVES.finditer(text):
        claimed = _match_count(match)
        if claimed is None:
            continue
        sentence = _sentence_at(text, match.start())
        if re.search(
            r"\b(?:if the first|when the first|first two|first ten)\b",
            sentence,
            re.I,
        ):
            continue
        team = _bound_box_team(text, match.start(), aliases)
        scope = _claim_game_scope(
            text, match.start(), recap, last_game, schedule
        )
        official = None
        label = team or "KC"
        if scope == "other":
            continue
        if scope == "prior":
            if team and prior_abbr and team == prior_abbr:
                official, label = prior_opp_n, f"prior {team}"
            else:
                official, label = prior_kc_n, "prior KC"
            if official is None:
                continue
        elif team and team == opp_abbr:
            official, label = opp_n, team
        elif team == "KC":
            official, label = kc_n, "KC"
        elif claimed in {n for n in (kc_n, opp_n, prior_kc_n) if n is not None}:
            continue
        else:
            official, label = kc_n, "KC"
        if official is None or claimed == official:
            continue
        issues.append(
            f"total drives {claimed} disagrees with ESPN {official} for "
            f"{label} ({match.group(0)!r})"
        )
    return issues


_PLAYER_AFFIX_SKIP = frozenset({"ii", "iii", "iv", "jr", "sr", "the"})
# Mutant (e) empties this set; suffixes then steal the given-name token.
_PLAYER_FIRST_SKIP = frozenset({"ii", "iii", "iv", "jr", "sr", "the"})


def _player_name_parts(name: str) -> list[str]:
    """Letter tokens. Straight and curly apostrophes both split."""
    token = (name or "").replace(".", " ")
    token = token.replace("\u2019", "'").replace("`", "'")
    return [p for p in re.split(r"[^A-Za-z]+", token) if p]


def _player_last(name: str) -> str:
    parts = [
        p for p in _player_name_parts(name) if p.lower() not in _PLAYER_AFFIX_SKIP
    ]
    return parts[-1].lower() if parts else ""


def _player_first(name: str) -> str:
    """Given-name token immediately before the last name.

    `and Emmett Johnson` must still yield Emmett, not `and`, so a carry
    line that ate a preceding word still binds to Emmett Johnson rather
    than colliding with Josh Johnson (run 45149121946 leftover).
    """
    skip = _PLAYER_FIRST_SKIP
    parts = [p for p in _player_name_parts(name) if p.lower() not in skip]
    if len(parts) < 2:
        return ""
    return parts[-2].lower()


def _player_full_key(name: str) -> str:
    last = _player_last(name)
    first = _player_first(name)
    if first and last:
        return f"{first} {last}"
    return last


def _index_player_values(rows, value_of) -> dict:
    """Map full name → value; unique last names stay as a fallback key.

    Two Johnsons (Josh 2, Emmett 23) must not share `johnson`. Ambiguous
    last-name-only text then misses and skips rather than wrong-binding.
    """
    by_full: dict = {}
    last_to_fulls: dict[str, set[str]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        player = row.get("player") or ""
        value = value_of(row)
        if value is None:
            continue
        full = _player_full_key(player)
        last = _player_last(player)
        if not full:
            continue
        by_full[full] = value
        if last:
            last_to_fulls.setdefault(last, set()).add(full)
    for last, fulls in last_to_fulls.items():
        if len(fulls) == 1:
            by_full.setdefault(last, by_full[next(iter(fulls))])
    return by_full


def _lookup_player(index: dict, name: str):
    """Bind a prose name onto a full-name index.

    Full name wins. Unique last-name keys are the fallback. Initials bind
    only when exactly one indexed first name shares that letter and last
    name. Ambiguous last-name-only text returns None (skip, never a wrong
    bind).
    """
    if not index or not name:
        return None
    full = _player_full_key(name)
    if full and full in index:
        return index[full]
    last = _player_last(name)
    first = _player_first(name)
    if last and last in index:
        return index[last]
    if first and last and len(first) == 1:
        hits = []
        for key in index:
            if " " not in key:
                continue
            given, _, family = key.partition(" ")
            if family == last and given.startswith(first):
                hits.append(key)
        uniq = set(hits)
        if len(uniq) == 1:
            return index[next(iter(uniq))]
    return None


def _player_alias_table(rows) -> dict[str, str]:
    """Search aliases: full keys plus last names (longer names win)."""
    aliases: dict[str, str] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        player = row.get("player") or ""
        full = _player_full_key(player)
        last = _player_last(player)
        if full:
            aliases[full] = full
        if last:
            aliases.setdefault(last, last)
    return aliases


def _bound_touch_row(text: str, claim_at: int, rows: list[dict]) -> dict | None:
    """Bind N touches to the nearest named ESPN player, not recap order.

    collect.parse_player_usage sorts touches alphabetically, so Emmett
    Johnson and Malik Willis land before Kenneth Walker. Scanning rows
    and taking the first last name anywhere in the sentence then treated
    Walker's 20 touches as Johnson's 6 or Willis's 9.
    Prefer the rightmost ESPN last name before the claim. If none, take
    a name in the same clause after it ("20 touches for Walker").
    A closer non-usage name (Kelce's two touches next to Walker's 20)
    is not Walker's game total — do not skip over it to the fixture back.
    """
    aliases: dict[str, str] = {}
    by_last: dict[str, dict] = {}
    by_full: dict[str, dict] = {}
    last_n: dict[str, int] = {}
    for row in rows:
        player = row.get("player") or ""
        last = _player_last(player)
        full = _player_full_key(player)
        if last:
            aliases[last] = last
            by_last[last] = row
            last_n[last] = last_n.get(last, 0) + 1
        if full:
            by_full[full] = row
    if not aliases:
        return rows[0] if len(rows) == 1 else None
    start, end = _stat_clause_span(text, claim_at)
    before = text[start:claim_at]
    after = text[claim_at:end]

    def _row_for_last(last: str) -> dict | None:
        if last_n.get(last, 0) <= 1:
            return by_last.get(last)
        clause = text[start:end]
        clause_lower = clause.lower()
        best = None
        best_dist = None
        for full in by_full:
            if " " not in full or not full.endswith(" " + last):
                continue
            search_from = 0
            while True:
                pos = clause_lower.find(full, search_from)
                if pos < 0:
                    break
                abs_pos = start + pos
                name_end = abs_pos + len(full)
                if name_end <= claim_at:
                    dist = claim_at - name_end
                elif abs_pos >= claim_at:
                    dist = abs_pos - claim_at
                else:
                    dist = 0
                if best_dist is None or dist < best_dist:
                    best_dist = dist
                    best = full
                search_from = pos + 1
        if best is None:
            return None
        return by_full[best]

    usage_pos, last = _last_name_pos(before, aliases)
    other_pos, _ = _rightmost_other_person(before, aliases)
    if other_pos > usage_pos:
        return None
    if last:
        return _row_for_last(last)
    after_pos, last = _last_name_pos(after, aliases)
    first_other, _ = _first_other_person(after, aliases)
    if last and first_other >= 0 and (after_pos < 0 or first_other < after_pos):
        return None
    if last:
        return _row_for_last(last)
    # A named person who is not in the usage table is not the lone listed back.
    # --check-edition's Walker-only fixture used to take '1 touches' / '6
    # touches' on Kelce or Rice and score them against Walker's 20.
    if _clause_names_other_person(text[start:end], aliases):
        return None
    if len(rows) == 1:
        return rows[0]
    return None


_OTHER_PERSON_SKIP = _KC_SCOPE | {
    "miami",
    "dolphins",
    "las",
    "vegas",
    "raiders",
    "indianapolis",
    "colts",
    "denver",
    "broncos",
    "sunday",
    "monday",
    "week",
    "espn",
    "arrowhead",
    "hard",
    "rock",
    "stadium",
}


def _other_person_hits(clause: str, aliases: dict[str, str]):
    """Yield (start, last) for proper names that are not usage last names."""
    for hit in re.finditer(r"\b([A-Z][a-z]{2,})\b", clause or ""):
        token = hit.group(1).lower()
        if token in aliases or token in _OTHER_PERSON_SKIP:
            continue
        yield hit.start(), token


def _rightmost_other_person(clause: str, aliases: dict[str, str]) -> tuple[int, str]:
    best_pos = -1
    best = ""
    for pos, token in _other_person_hits(clause, aliases):
        if pos >= best_pos:
            best_pos = pos
            best = token
    return best_pos, best


def _first_other_person(clause: str, aliases: dict[str, str]) -> tuple[int, str]:
    for pos, token in _other_person_hits(clause, aliases):
        return pos, token
    return -1, ""


def _clause_names_other_person(clause: str, aliases: dict[str, str]) -> bool:
    """True when the clause names someone who is not a usage last name."""
    return _first_other_person(clause, aliases)[0] >= 0


def _touch_claim_is_windowed(text: str, match: re.Match) -> bool:
    """True for red-zone / drive / quarter touch counts, not game totals."""
    start, end = _stat_clause_span(text, match.start())
    clause = text[start:end]
    rel_start = match.start() - start
    rel_end = match.end() - start
    if _count_scope(clause, rel_start, rel_end) is not None:
        return True
    return bool(_TOUCH_WINDOW.search(clause))


def _check_touch_counts(text: str, recap: dict | None) -> list[str]:
    rows = [
        row
        for row in (recap or {}).get("touches") or []
        if isinstance(row, dict) and row.get("touches") is not None
    ]
    if not text or not rows:
        return []
    issues = []
    for match in _TOUCH_COUNT.finditer(text):
        claimed = _match_count(match)
        if claimed is None:
            continue
        if _touch_claim_is_windowed(text, match):
            continue
        sentence = _sentence_at(text, match.start())
        if re.search(
            r"\b(?:cut him over to|if you|do not|don't)\b",
            sentence,
            re.I,
        ):
            continue
        row = _bound_touch_row(text, match.start(), rows)
        if row is None:
            continue
        official = int(row["touches"])
        label = row.get("player") or "player"
        if claimed != official:
            issues.append(
                f"touches {claimed} disagrees with ESPN {official} for "
                f"{label} ({_claim_quote(text, match)!r})"
            )
    return issues


def _attempt_claim_owned_by_team(
    text: str, match: re.Match, team: str, aliases: dict[str, str]
) -> bool:
    """True when this club is the throwing subject, not a nearby mention."""
    if not team or not text:
        return False
    start, _ = _stat_clause_span(text, match.start())
    prefix = (text[start : match.start()] or "").rstrip()
    poss = re.search(
        r"((?:the\s+)?[A-Za-z][A-Za-z .’-]+?)['’]s\s*$",
        prefix,
        re.I,
    )
    if poss and _alias_team(poss.group(1), aliases) == team:
        return True
    throw = re.search(
        r"((?:the\s+)?[A-Za-z][A-Za-z’-]*(?:\s+[A-Za-z][A-Za-z’-]*){0,2})"
        r"\s+(?:threw|attempted)\s*$",
        prefix,
        re.I,
    )
    if throw and _alias_team(throw.group(1), aliases) == team:
        return True
    return False


def _attempt_passer_row(
    passing: list,
    kc: dict,
    by_last: dict,
    owner: str,
    team: str,
    claimed: int,
    match: re.Match,
    text: str = "",
    aliases: dict[str, str] | None = None,
):
    """A passer named in this clause wins over a non-subject team mention.

    Opponent rows bind only when that club is the throwing subject
    (possessive N-attempt or Team threw/attempted). Unnamed adjectival
    'N-attempt' still falls back to the unique matching passer so
    Cousins' 52 is not read as Mahomes' 30. A number nobody threw still
    falls through to KC so a false 40-attempt fails.
    """
    if owner:
        bound = _lookup_player(by_last, owner) if owner else None
        if bound is None:
            bound = by_last.get(owner)
        if bound is None:
            return None
        return bound
    aliases = aliases or {}
    if team and team != "KC" and not _attempt_claim_owned_by_team(
        text, match, team, aliases
    ):
        team = ""
    if team:
        for row in passing:
            if (row.get("team") or "").upper() == team:
                return row
        return kc
    token = match.group(0) or ""
    if re.search(r"\d+[-\s]attempts?\b", token, re.I):
        matches = []
        for cand in passing:
            try:
                att = int(cand["attempts"])
            except (TypeError, ValueError):
                continue
            if att == claimed:
                matches.append(cand)
        if len(matches) == 1:
            return matches[0]
    return kc


def _rushes_by_player(recap: dict | None, *, with_carries: bool = False) -> dict:
    """Rush counts keyed by full name; unique last names stay as fallback."""

    def _rushes(row: dict):
        try:
            value = int(row.get("rushes"))
        except (TypeError, ValueError):
            return None
        if with_carries and value <= 0:
            return None
        return value

    return _index_player_values((recap or {}).get("touches") or [], _rushes)


def _remainder_parts(tail: str) -> list[tuple[str, int]]:
    """Contiguous name+count list immediately after the remainder phrase."""
    rest = tail or ""
    rest = re.sub(r"^[ \t]*[—–\-:,]+[ \t]*", "", rest)
    rest = re.sub(r"^\s*(?:were|was|are|is)\s+", "", rest, flags=re.I)
    rest = re.sub(r"^\s*\(\s*", "", rest)
    for _ in range(6):
        if _REMAINDER_ITEM.match(rest or ""):
            break
        skip = re.match(
            r"^\s*(?:went|came|belonged|split|taken|to|from|by|"
            r"between|among|of)\b\s*",
            rest or "",
            re.I,
        )
        if not skip:
            break
        rest = rest[skip.end() :]
    parts: list[tuple[str, int]] = []
    while rest:
        rest = re.sub(r"^\s*(?:,|/|;|and\b|—|–|-)\s*", "", rest, flags=re.I)
        if not rest:
            break
        hit = _REMAINDER_ITEM.match(rest)
        if not hit:
            break
        name = (
            hit.group("n1") or hit.group("n2") or hit.group("n3") or hit.group("n4") or ""
        ).strip()
        raw = hit.group("c1") or hit.group("c2") or hit.group("c3") or hit.group("c4")
        claimed = _parse_count(raw)
        rest = rest[hit.end() :]
        if not name or claimed is None:
            continue
        if _alias_team(name, {"kc": "KC", "chiefs": "KC", "kansas city": "KC"}):
            continue
        parts.append((name, int(claimed)))
    return parts


def _rushing_remainder_issues(
    text: str, match: re.Match, recap: dict | None
) -> list[str] | None:
    """Rushing remainder issues, or None when this match is not a remainder.

    A remainder needs a rushing cue and a listed name+count tail. Walker's
    carry count before 'the other N attempts' is not a listed part.
    """
    if _explicit_pass_attempt(match):
        return None
    sentence = _sentence_at(text, match.start())
    if not _RUSH_ATTEMPT_NEAR.search(sentence):
        return None
    sent_start, sent_end = _sentence_span(text, match.start())
    for rem in _RUSH_REMAINDER.finditer(text[sent_start:sent_end]):
        abs_start = sent_start + rem.start()
        abs_end = sent_start + rem.end()
        if match.end() < abs_start or match.start() > abs_end:
            continue
        claimed = _parse_count(rem.group(1))
        if claimed is None:
            continue
        tail = text[abs_end:sent_end]
        parts = _remainder_parts(tail)
        if not parts:
            return None
        issues: list[str] = []
        total = sum(count for _name, count in parts)
        if total != claimed:
            issues.append(
                f"rushing remainder {claimed} disagrees with listed carries "
                f"{total} ({match.group(0)!r})"
            )
        full_idx = _rushes_by_player(recap)
        rusher_idx = _rushes_by_player(recap, with_carries=True)
        for name, count in parts:
            official = _lookup_player(full_idx, name)
            if official is None:
                official = _lookup_player(rusher_idx, name)
            if official is None:
                continue
            if count != official:
                issues.append(
                    f"rush attempts {count} disagrees with ESPN {official} for "
                    f"{name} ({name} {count})"
                )
        return issues
    return None


def _check_attempt_counts(
    text: str, recap: dict | None, last_game: dict | None = None
) -> list[str]:
    passing = [
        row
        for row in (recap or {}).get("passing") or []
        if isinstance(row, dict) and row.get("attempts") is not None
    ]
    if not text or not passing:
        return []
    kc = next((row for row in passing if (row.get("team") or "").upper() == "KC"), None)
    if not kc:
        return []
    by_last = _index_player_values(passing, lambda row: row)
    aliases = _team_aliases(last_game, recap)
    opp_abbr = ((recap or {}).get("oppAbbr") or "").strip().upper()
    rush_att = {
        "KC": _box_int((recap or {}).get("kc"), "rushingAttempts"),
    }
    if opp_abbr:
        rush_att[opp_abbr] = _box_int((recap or {}).get("opp"), "rushingAttempts")
    issues = []
    for match in _DROP_ATTEMPT.finditer(text):
        claimed = _match_count(match)
        if claimed is None:
            continue
        remainder = _rushing_remainder_issues(text, match, recap)
        if remainder is not None:
            issues.extend(remainder)
            continue
        kind = _attempt_kind(text, match)
        sentence = _sentence_at(text, match.start())
        if re.search(
            r"\b(?:first\s+two|first\s+ten|if the first|when the first|"
            r"pass-set for|instead of \d+|need \d+ attempts|"
            r"will need \d+|dropback script|dropback game|"
            r"not a\s+\d+-?dropback|dropback scramble)\b",
            sentence,
            re.I,
        ):
            continue
        if (
            re.search(
                r"\b(?:walker|feature back|a pop|carries)\b",
                sentence,
                re.I,
            )
            and "drop" not in (match.group(0) or "").lower()
        ):
            def _rush_att(row: dict):
                try:
                    return int(row.get("rushes"))
                except (TypeError, ValueError):
                    return None

            player_att = _index_player_values(
                (recap or {}).get("touches") or [], _rush_att
            )
            passer = _last_name_in(
                text[_stat_clause_span(text, match.start())[0] : match.start()],
                {last: last for last in by_last},
            )
            if passer and passer in by_last:
                pass
            else:
                owner = _last_name_in(sentence, {name: name for name in player_att})
                if owner and player_att.get(owner) == claimed:
                    continue
                if claimed in player_att.values() and re.search(
                    r"\b(?:carries|feature back|walker)\b",
                    sentence,
                    re.I,
                ):
                    continue
        owner = _last_name_in(
            text[_stat_clause_span(text, match.start())[0] : match.start()],
            {last: last for last in by_last},
        )
        team = _bound_box_team(text, match.start(), aliases)
        row = _attempt_passer_row(
            passing,
            kc,
            by_last,
            owner,
            team,
            claimed,
            match,
            text=text,
            aliases=aliases,
        )
        if row is None:
            continue
        if kind == "pass" and not _explicit_pass_attempt(match):
            try:
                completions = int(row.get("completions"))
            except (TypeError, ValueError):
                completions = None
            if completions is not None and claimed == completions:
                continue
            bound = _bound_box_team(text, match.start(), aliases)
            if bound and rush_att.get(bound) == claimed:
                kind = "rush"
            elif claimed in {n for n in rush_att.values() if n is not None}:
                kind = "rush"
        if kind == "rush":
            team = _bound_box_team(text, match.start(), aliases) or "KC"
            official = rush_att.get(team)
            if official != claimed:
                owners = [t for t, n in rush_att.items() if n == claimed]
                if not _bound_box_team(text, match.start(), aliases) and owners:
                    team = owners[0]
                    official = rush_att.get(team)
            if official is None:
                continue
            if claimed == official:
                continue
            issues.append(
                f"rush attempts {claimed} disagrees with ESPN {official} for "
                f"{team} ({match.group(0)!r})"
            )
            continue
        official = int(row["attempts"])
        if claimed == official:
            continue
        issues.append(
            f"pass attempts {claimed} disagrees with ESPN {official} for "
            f"{row.get('player') or 'KC'} ({match.group(0)!r})"
        )
    return issues


# A comma starts the next flag only when the next item is a penalty type.
# "Karlaftis, not Sneed" stays one clause.
_PENALTY_LIST_BREAK = re.compile(
    r"[,;]\s*(?=(?:and\s+)?(?:"
    r"defensive|offensive|illegal|holding|offside|ineligible|"
    r"roughing|unnecessary|face\s+mask|neutral\s+zone|"
    r"pass\s+interference|illegal\s+contact|illegal\s+block"
    r"))",
    re.IGNORECASE,
)


def _penalty_item_span(text: str, index: int) -> tuple[int, int]:
    """List-item span so 'holding on Sneed' does not own a nearby illegal-use."""
    sent_start, sent_end = _sentence_span(text, index)
    local = text[sent_start:sent_end]
    rel = index - sent_start
    item_start = 0
    item_end = len(local)
    for hit in _PENALTY_LIST_BREAK.finditer(local):
        if hit.end() <= rel:
            item_start = hit.end()
        elif hit.start() >= rel:
            item_end = hit.start()
            break
    return sent_start + item_start, sent_start + item_end


def _check_penalty_attribution(text: str, recap: dict | None) -> list[str]:
    penalties = [
        row
        for row in (recap or {}).get("penalties") or []
        if isinstance(row, dict)
    ]
    if not text or not penalties:
        return []
    issues = []
    for match in _ILLEGAL_USE.finditer(text):
        item_start, item_end = _penalty_item_span(text, match.start())
        low = text[item_start:item_end].lower()
        sentence = _sentence_at(text, match.start())
        official = [
            row
            for row in penalties
            if "illegal use" in (row.get("type") or "").lower()
        ]
        if not official:
            continue
        players = {_player_last(row.get("player") or "") for row in official}
        players.discard("")
        wiped = {(row.get("wiped") or "").lower() for row in official}
        credited = any(
            name and re.search(rf"\b{re.escape(name)}\b", low) for name in players
        )
        if (
            not credited
            and re.search(r"\bsneed\b", low)
            and "sneed" not in players
            and not re.search(r"\bnot sneed\b", low)
        ):
            who = ", ".join(sorted(players)) or "the flagged player"
            issues.append(
                f"illegal-use flag was on {who}, not sneed ({sentence!r})"
            )
        if re.search(r"\bmiami interception\b", low) and any(
            "roland" in item or "interception" in item for item in wiped
        ):
            issues.append(
                f"illegal-use flag wiped a KC interception, not a Miami one "
                f"({sentence!r})"
            )
    return issues


def _check_same_look_snaps(text: str, recap: dict | None) -> list[str]:
    eligible = [
        row
        for row in (recap or {}).get("eligible") or []
        if isinstance(row, dict)
    ]
    if not text or not eligible:
        return []
    nourzad_clocks = {
        (row.get("quarter"), row.get("clock"))
        for row in eligible
        if "nourzad" in (row.get("player") or "").lower()
    }
    issues = []
    for match in _SAME_LOOK.finditer(text):
        sentence = _sentence_at(text, match.start())
        low = sentence.lower()
        if "nourzad" not in low and "eligible" not in low and "jumbo" not in low:
            continue
        # The two Walker stuffs at the Miami 12 were Q2 6:58 (no report)
        # and Q2 6:15 (Nourzad). Same-look / both-snaps claims are false.
        if (2, "6:58") not in nourzad_clocks and (
            "both" in low or "same" in low or "each" in low
        ):
            issues.append(
                "Nourzad was reported eligible only on the Q2 6:15 snap, "
                f"not on 6:58 ({sentence!r})"
            )
    return issues


def _first_score_elapsed(recap: dict | None):
    plays = (recap or {}).get("scoringPlays") or []
    if not plays:
        return None
    first = plays[0]
    if int(first.get("quarter") or 0) != 1:
        return None
    remaining = _clock_seconds(first.get("clock"))
    return 15 * 60 - remaining


def _clause_at(text: str, start: int, end: int) -> str:
    """One claim: stop at newlines and sentence punctuation so later fields
    cannot turn a kickoff-clock note into an opening-score claim."""
    left_start = 0
    for idx in range(start - 1, -1, -1):
        char = text[idx]
        if char in "\n!?;" or (
            char == "."
            and not _is_initial_dot(text, idx)
            and not _is_decimal_dot(text, idx)
        ):
            left_start = idx + 1
            break
    right_end = len(text)
    for idx in range(end, len(text)):
        char = text[idx]
        if char in "\n!?;" or (
            char == "."
            and not _is_initial_dot(text, idx)
            and not _is_decimal_dot(text, idx)
        ):
            right_end = idx
            break
    return text[left_start:right_end]


def _check_first_minutes(text: str, recap: dict | None) -> list[str]:
    elapsed = _first_score_elapsed(recap)
    if not text or elapsed is None:
        return []
    issues = []
    for match in _FIRST_MINUTES.finditer(text):
        phrase = match.group(0)
        clause = _clause_at(text, match.start(), match.end())
        if not _SCORE_CLAIM.search(clause):
            continue
        claimed = _match_count(match)
        if claimed is None:
            continue
        window = claimed
        unit = "minutes"
        if re.search(r"\bseconds?\b", phrase, re.I):
            unit = "seconds"
        else:
            window = claimed * 60
        if elapsed > window:
            mm, ss = divmod(elapsed, 60)
            issues.append(
                f"opening score came at {mm}:{ss:02d}, not in the first "
                f"{claimed} {unit} ({phrase!r})"
            )
    return issues


def _pressure_owner_name(sentence: str, match) -> str:
    groups = match.groupdict() if getattr(match, "re", None) and match.re.groupindex else {}
    named = (groups.get("sack_owner") or groups.get("hit_owner") or "").strip()
    if named:
        return named
    token = match.group(0) or ""
    rel = sentence.lower().rfind(token.lower()) if token else -1
    prefix = sentence[:rel] if rel >= 0 else sentence
    # Possessive owners sit on the stat token itself ("Crosby's two sacks").
    poss_window = prefix + token
    poss = list(_POSSESSIVE_PRESSURE.finditer(poss_window))
    if poss:
        return poss[-1].group(1).strip()
    others = list(_PRESSURE_OWNER.finditer(prefix))
    if others:
        return (others[-1].group(1) or "").strip()
    return ""


def _owner_tokens(owner: str) -> set[str]:
    return {part.lower() for part in re.split(r"[^A-Za-z]+", owner) if part}


def _percent_sack_rate_skip(clause: str, match) -> bool:
    """Skip only when this match's number is the percent sack rate.

    'Mahomes took zero sacks and a 2.6 percent sack rate' still checks
    the zero. The rate phrase itself is not a game sack count.
    """
    token = match.group(0) or ""
    rel = (clause or "").lower().rfind(token.lower()) if token else -1
    if rel < 0:
        return False
    tok_end = rel + len(token)
    for rate in _PERCENT_SACK_RATE.finditer(clause or ""):
        if rel < rate.end() and tok_end > rate.start():
            return True
    return False


def _season_rate_companion_skip(clause: str) -> bool:
    """'4 sacks and a 2.6 percent sack rate' is a season line.

    A named QB taking or being sacked in the same clause is a game claim.
    """
    if not _PERCENT_SACK_RATE.search(clause or ""):
        return False
    if re.search(
        r"\b(?:mahomes|patrick|cousins|kirk|willis|malik)\b",
        clause or "",
        re.I,
    ) and re.search(
        r"\b(?:took|taken|absorbed|was\s+sacked|sacked|allowed)\b",
        clause or "",
        re.I,
    ):
        return False
    return True


def _skip_pressure_claim(sentence: str, match, recap: dict | None = None) -> bool:
    clause = _local_pressure_clause(sentence, match)
    if _SEASON_SPAN.search(clause):
        return True
    if _percent_sack_rate_skip(clause, match):
        return True
    token = (match.group(0) or "").lower()
    if "sack" in token and _season_rate_companion_skip(clause):
        return True
    if _PRESSURE_WINDOW.search(sentence):
        return True
    owner = _pressure_owner_name(clause, match)
    if not owner:
        return False
    tokens = _owner_tokens(owner)
    if tokens.intersection(_TEAM_SIDES) or tokens.intersection(_QB_ALIASES):
        return False
    if _recap_opponent_named_in(owner, recap):
        return False
    sides = _passer_sides(recap)
    if _lookup_player(sides, owner) is not None:
        return False
    groups = match.groupdict() if getattr(match, "re", None) and match.re.groupindex else {}
    qb = (groups.get("sack_qb") or groups.get("hit_qb") or "").strip()
    if qb and _lookup_player(sides, qb) is not None:
        return False
    return True


def _passer_sides(recap: dict | None) -> dict[str, str]:
    """Full-name and unique last-name → kc_qb / opp_qb from the passing table."""
    rows = [
        row
        for row in (recap or {}).get("passing") or []
        if isinstance(row, dict) and (row.get("player") or "").strip()
    ]
    indexed = _index_player_values(
        rows,
        lambda row: "kc_qb"
        if (row.get("team") or "").strip().upper() == "KC"
        else "opp_qb",
    )
    out: dict[str, str] = dict(indexed)
    for row in rows:
        low = (row.get("player") or "").strip().lower()
        if low:
            out.setdefault(low, indexed.get(_player_full_key(row.get("player") or "")) or "")
    return {key: side for key, side in out.items() if side}


def _passer_side_name(name: str, recap: dict | None) -> str:
    """Bind a named passer to kc_qb / opp_qb, or '' when unknown."""
    low = (name or "").strip().lower()
    if not low:
        return ""
    if low in _QB_ALIASES:
        return _QB_ALIASES[low]
    sides = _passer_sides(recap)
    bound = _lookup_player(sides, name)
    if bound:
        return bound
    if low in sides:
        return sides[low]
    last = _player_last(name)
    if last in _QB_ALIASES:
        return _QB_ALIASES[last]
    return ""


_PRESSURE_CLAUSE_SPLIT = re.compile(
    r";\s+|,\s+and\s+|\n|\s+while\s+|\s+whereas\s+",
    re.IGNORECASE,
)


def _local_pressure_clause(sentence: str, match) -> str:
    """Clause holding this sack/hit token, not an earlier comma-and subject.

    'Patrick Mahomes at 15-of-30, and a Las Vegas offense … with zero
    sacks allowed' binds the sack to Las Vegas, not Mahomes. 'Zero sacks
    on Cousins' keeps the object after the token.
    """
    token = match.group(0) or ""
    rel = sentence.lower().rfind(token.lower()) if token else -1
    prefix = sentence[:rel] if rel >= 0 else sentence
    after = sentence[rel + len(token) :] if rel >= 0 else ""
    chunks = _PRESSURE_CLAUSE_SPLIT.split(prefix)
    head = chunks[-1] if chunks else prefix
    tail = _PRESSURE_CLAUSE_SPLIT.split(after, maxsplit=1)[0]
    return (head + token + tail).strip()


def _opponent_club_regex(recap: dict | None) -> str:
    """Recap oppAbbr / aliases / opposing passer names, not a hardcoded LV list."""
    opp = ((recap or {}).get("oppAbbr") or "").strip().upper()
    if not opp:
        return ""
    parts: list[str] = []
    aliases = _team_aliases(None, recap)
    for key, team in aliases.items():
        if team != opp or not key or key in _WEAK_ALIAS_TOKENS:
            continue
        parts.append(_alias_pattern(key))
    for row in (recap or {}).get("passing") or []:
        if not isinstance(row, dict):
            continue
        if (row.get("team") or "").strip().upper() == "KC":
            continue
        last = _player_last(row.get("player") or "")
        first = _player_first(row.get("player") or "")
        if last and len(last) >= 4:
            parts.append(rf"\b{re.escape(last)}\b")
        if first and len(first) >= 4:
            parts.append(rf"\b{re.escape(first)}\b")
    seen: set[str] = set()
    unique: list[str] = []
    for part in parts:
        if part in seen:
            continue
        seen.add(part)
        unique.append(part)
    return "|".join(unique)


def _pressure_pass_line_side(clause: str, recap: dict | None) -> str:
    """Bind a unique N-of-M / N/M passer line in this clause to that QB's side."""
    passing = [
        row
        for row in (recap or {}).get("passing") or []
        if isinstance(row, dict)
    ]
    if not clause or not passing:
        return ""
    for hit in _PASS_LINE.finditer(clause):
        try:
            comp = int(hit.group(1))
            att = int(hit.group(2))
        except (TypeError, ValueError):
            continue
        matched = []
        for row in passing:
            try:
                if int(row.get("completions")) == comp and int(
                    row.get("attempts")
                ) == att:
                    matched.append(row)
            except (TypeError, ValueError):
                continue
        if len(matched) != 1:
            continue
        team = (matched[0].get("team") or "").strip().upper()
        return "kc_qb" if team == "KC" else "opp_qb"
    return ""


def _allowed_sack_subject_side(clause: str, recap: dict | None = None) -> str:
    """Bind 'sacks allowed' / protection / line to the named subject.

    KC / Mahomes / the KC line / KC protection → kc_qb. The recap opponent
    or their passer → opp_qb. Ambiguous allowed-sacks hold on Mahomes so a
    false zero cannot publish.
    """
    low = (clause or "").lower()
    if not re.search(
        r"\bsacks?\s+allowed\b|\ballowed\b.{0,40}\bsacks?\b|"
        r"\b(?:protection|(?:offensive\s+)?line)\b.{0,40}\bsacks?\b",
        low,
    ):
        return ""
    kc_pat = r"kansas city|the chiefs|\bkc\b|mahomes|patrick"
    opp_pat = _opponent_club_regex(recap)
    if opp_pat:
        subj = re.search(
            rf"\b(?:({kc_pat})|({opp_pat}))\s+allowed\b",
            low,
        )
        if subj and subj.group(2):
            return "opp_qb"
        if subj and subj.group(1):
            return "kc_qb"
    else:
        if re.search(rf"\b(?:{kc_pat})\s+allowed\b", low):
            return "kc_qb"
    kc = bool(re.search(rf"\b(?:{kc_pat})\b", low))
    opp = bool(opp_pat and re.search(opp_pat, low))
    if kc and not opp:
        return "kc_qb"
    if opp and not kc:
        return "opp_qb"
    if re.search(r"\b(?:protection|(?:offensive\s+)?line)\b", low) and not opp:
        return "kc_qb"
    return "kc_qb"


def _pressure_side(sentence: str, match, recap: dict | None = None) -> str:
    groups = match.groupdict() if getattr(match, "re", None) and match.re.groupindex else {}
    qb = (groups.get("sack_qb") or groups.get("hit_qb") or "").strip().lower()
    bound = _passer_side_name(qb, recap)
    if bound:
        return bound
    owner = _pressure_owner_name(sentence, match)
    for token in _owner_tokens(owner):
        if token in _TEAM_SIDES:
            return _TEAM_SIDES[token]
    clause = _local_pressure_clause(sentence, match)
    allowed = _allowed_sack_subject_side(clause, recap)
    if allowed:
        return allowed
    low = clause.lower()
    named = [
        side
        for token, side in _passer_sides(recap).items()
        if len(token) >= 4 and re.search(rf"\b{re.escape(token)}\b", low)
    ]
    if "opp_qb" in named and "kc_qb" not in named:
        return "opp_qb"
    if "kc_qb" in named and "opp_qb" not in named:
        return "kc_qb"
    line_side = _pressure_pass_line_side(clause, recap)
    if line_side:
        return line_side
    for token, side in _passer_sides(recap).items():
        if side != "opp_qb" or len(token) < 4:
            continue
        if re.search(
            rf"\b(?:sacked|hit)\s+{re.escape(token)}\b|"
            rf"\b(?:sacks?|hits?)\s+(?:of|on)\s+{re.escape(token)}\b",
            low,
        ):
            return "opp_qb"
    if re.search(
        r"\b(?:sacked|hit)\s+willis\b|\b(?:sacks?|hits?)\s+(?:of|on)\s+willis\b",
        low,
    ):
        return "opp_qb"
    if "willis" in low and "mahomes" not in low:
        return "opp_qb"
    return "kc_qb"


def _claimed_hit_total(sentence: str) -> int | None:
    match = re.search(
        rf"\b({_COUNT_NUM})\s+(?:quarterback\s+|QB\s+)?hits?\b",
        sentence or "",
        re.I,
    )
    return _parse_count(match.group(1)) if match else None


def _kc_allowed_sacks_subject(sentence: str) -> bool:
    return bool(
        re.search(
            r"\b(?:kansas city|the chiefs|\bkc\b|mahomes|patrick)\b.{0,48}"
            r"(?:allowed|protection|line)\b|"
            r"\b(?:protection|(?:offensive\s+)?line|offense)\b.{0,40}"
            r"\ballowed\b",
            sentence or "",
            re.I,
        )
    )


def _recap_opponent_named_in(text: str, recap: dict | None) -> bool:
    """True when text names the recap opponent (city, nickname, possessive)."""
    opp = ((recap or {}).get("oppAbbr") or "").strip().upper()
    if not opp or not (text or "").strip():
        return False
    aliases = _team_aliases(None, recap)
    for key, team in aliases.items():
        if team != opp or not key or key in _WEAK_ALIAS_TOKENS:
            continue
        if re.search(_alias_pattern(key), text, re.I):
            return True
    return False


def _recorded_subject_names_opponent(sentence: str, recap: dict | None) -> bool:
    """True when the recorded-sacks subject is the recap opponent."""
    opp = ((recap or {}).get("oppAbbr") or "").strip().upper()
    if not opp or not (sentence or "").strip():
        return False
    parts: list[str] = []
    aliases = _team_aliases(None, recap)
    for key, team in aliases.items():
        if team != opp or not key or key in _WEAK_ALIAS_TOKENS:
            continue
        parts.append(_alias_pattern(key))
    if not parts:
        return False
    opp_pat = "|".join(parts)
    return bool(
        re.search(
            rf"(?:{opp_pat})(?:['’]s)?(?:\s+(?:defense|defence|front))?\s+recorded\b",
            sentence,
            re.I,
        )
    )


def _defense_recorded_sack_skip(
    sentence: str,
    claimed: int | None,
    side: str,
    other: int | None,
    recap: dict | None,
) -> bool:
    """True when a bare zero is the rush, not sacks Mahomes took."""
    if (
        claimed is None
        or other is None
        or claimed != other
        or side != "kc_qb"
        or re.search(r"\b(?:mahomes|patrick)\b", sentence or "", re.I)
        or _kc_allowed_sacks_subject(sentence)
        or _allowed_sack_subject_side(sentence, recap) == "kc_qb"
        or _recorded_subject_names_opponent(sentence, recap)
    ):
        return False
    if re.search(
        r"\b(?:recorded|four-man|coverage|rush that|the rush|front)\b",
        sentence or "",
        re.I,
    ):
        return True
    defense_hits = _official_qb_hits(recap, "opp_qb")
    return (
        defense_hits is not None
        and _claimed_hit_total(sentence) == defense_hits
    )


def _official_sacks(recap: dict | None, side: str):
    passing = [
        row
        for row in (recap or {}).get("passing") or []
        if isinstance(row, dict) and row.get("sacks") is not None
    ]
    if side == "kc_qb":
        row = next(
            (item for item in passing if (item.get("team") or "").upper() == "KC"),
            None,
        )
        return None if row is None else int(row["sacks"])
    row = next(
        (item for item in passing if (item.get("team") or "").upper() != "KC"),
        None,
    )
    return None if row is None else int(row["sacks"])


def _official_qb_hits(recap: dict | None, side: str):
    hits = (recap or {}).get("qbHits") or {}
    key = "OPP" if side == "kc_qb" else "KC"
    value = hits.get(key)
    return None if value is None else int(value)


def _sacks_taken_by_player(recap: dict | None) -> dict:
    def _sacks(row: dict):
        if row.get("sacks") is None:
            return None
        try:
            return int(row["sacks"])
        except (TypeError, ValueError):
            return None

    return _index_player_values((recap or {}).get("passing") or [], _sacks)


def _fmt_sacks(value):
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return value
    if num.is_integer():
        return int(num)
    return num


def _sacks_equal(claimed, official) -> bool:
    if claimed is None or official is None:
        return False
    try:
        return abs(float(claimed) - float(official)) < 1e-9
    except (TypeError, ValueError):
        return claimed == official


def _defender_table(recap: dict | None) -> list[dict]:
    rows = (recap or {}).get("defensiveSacks")
    if not isinstance(rows, list) or not rows:
        return []
    return [row for row in rows if isinstance(row, dict)]


def _sack_leader_entry(recap: dict | None) -> tuple[str, float | None]:
    for row in (recap or {}).get("leaders") or []:
        if not isinstance(row, dict):
            continue
        category = (row.get("category") or "").lower()
        if "sack" not in category:
            continue
        player = (row.get("player") or "").strip()
        raw = str(row.get("value") or "").strip()
        hit = re.search(r"\d+(?:\.\d+)?", raw)
        if not player or not hit:
            continue
        try:
            return player, float(hit.group(0))
        except (TypeError, ValueError):
            return player, None
    return "", None


def _peel_team_prefix(name: str, recap: dict | None) -> str:
    """Strip a leading club token. 'KC Gillotte' → Gillotte; 'Kansas City' → ''."""
    raw = re.sub(r"\s+", " ", (name or "").strip())
    if not raw:
        return ""
    aliases = _team_aliases(None, recap)
    low = raw.lower()
    opp = ((recap or {}).get("oppAbbr") or "").strip()
    team_heads = {"kc", "chiefs"} | {opp.lower()} if opp else {"kc", "chiefs"}
    for alias, team in aliases.items():
        if team and alias:
            team_heads.add(alias.lower())
    parts = raw.split()
    if low in aliases or (opp and low == opp.lower()):
        if len(parts) >= 2 and parts[0].lower().rstrip(".,") in {"kc"} | (
            {opp.lower()} if opp else set()
        ):
            rest = " ".join(parts[1:])
            if rest.lower() not in aliases and rest.lower() not in {"city"}:
                return rest
        return ""
    if len(parts) >= 2 and parts[0].lower().rstrip(".,") in team_heads:
        rest = " ".join(parts[1:])
        if rest.lower() not in aliases and rest.lower() not in {"city"}:
            return rest
    return raw


def _same_defender(prose: str, official: str) -> bool:
    if not prose or not official:
        return False
    p_full = _player_full_key(prose)
    o_full = _player_full_key(official)
    if p_full and o_full and p_full == o_full:
        return True
    p_last, o_last = _player_last(prose), _player_last(official)
    if not p_last or p_last != o_last:
        return False
    p_first, o_first = _player_first(prose), _player_first(official)
    if p_first and o_first:
        return p_first == o_first
    return True


_SACK_NONCREDIT_VERB = re.compile(
    r"\b(?:allowed|took|taken|given\s+up|gave\s+up|missed|avoided|"
    r"needed|watched|surrendered|yielded|permitted)\b",
    re.I,
)
_SACK_CREDIT_CORE = (
    r"(?:posted|recorded|logged|registered|tallied|notched|got|gotten|"
    r"collected|produced|delivered|added|contributed|supplied|amassed|"
    r"totaled|totalled|"
    r"racked\s+up|picked\s+up|chipped\s+in|put\s+up|piled\s+up|"
    r"accounted\s+for|"
    r"(?:was|were)\s+credited\s+with|"
    r"finished(?:\s+the\s+game)?\s+with|"
    r"came\s+away\s+with|"
    r"ended(?:\s+the\s+game)?\s+with|"
    r"left\s+with|"
    r"led\s+the\s+(?:club|team)\s+with|"
    r"(?:had|has)(?!\s+to\b))"
)
_SACK_CREDIT_ING = (
    r"(?:posting|recording|logging|registering|tallying|notching|getting|"
    r"collecting|producing|delivering|adding|contributing|supplying|"
    r"amassing|totaling|totalling|"
    r"racking\s+up|picking\s+up|chipping\s+in|putting\s+up|piling\s+up|"
    r"accounting\s+for|"
    r"being\s+credited\s+with|"
    r"finishing(?:\s+the\s+game)?\s+with|"
    r"coming\s+away\s+with|"
    r"ending(?:\s+the\s+game)?\s+with|"
    r"leaving\s+with|"
    r"leading\s+the\s+(?:club|team)\s+with|"
    r"having)"
)
_SACK_CREDIT_ANY = rf"(?:{_SACK_CREDIT_CORE}|{_SACK_CREDIT_ING})"
_SACK_FUNC_WORDS = re.compile(
    rf"^(?:{_SACK_FUNC_CAP})\s+",
    re.I,
)
_SACK_SPAN_MARK = re.compile(
    r"\b(?:seasons?|years?|career|rookie|college|playoffs?|"
    r"games?|weeks?|counting|20\d{2})\b",
    re.I,
)
_SACK_RANK_MARK = re.compile(
    r"\b(?:in\s+the\s+(?:league|NFL|AFC|NFC)|"
    r"NFL|league|rank(?:ed|ing)?s?|"
    r"(?:second|third|fourth|fifth)\s+in\s+the|"
    r"the\s+(?:most|least|best|worst)|"
    r"career\s+high|season\s+high)\b",
    re.I,
)
_SACK_PRESENT_CONT = re.compile(
    r"\b(?:is|are|has|have|leads?|lead|leading|"
    r"ranks?|ranking|sits?|sitting|remains?|remaining)\b",
    re.I,
)
_SACK_PAST_VERB = re.compile(
    r"^(?:[A-Za-z]+ed|got|led|left|came|won|hit|put|took|made|did|"
    r"set|held|forced)\b",
    re.I,
)
_SACK_WEEKDAY = (
    r"sunday|monday|tuesday|wednesday|thursday|friday|saturday"
)
_SACK_APPROX = re.compile(
    r"\b(?:nearly|about|around|roughly|almost|close\s+to|"
    r"fewer\s+than|less\s+than|at\s+least|more\s+than|"
    r"up\s+to|another)\s+$",
    re.I,
)
_SACK_TEAM_HIGH = re.compile(
    r"(?:a\s+)?(?:team|game|club|season)[- ]high\s+$",
    re.I,
)
_SACK_SCOPE_PREP = re.compile(
    r"^(?:in|during|on|at|against|versus|vs\.?|over|for|as|since|"
    r"from|inside|per|through|across|of|after|before|under|by|"
    r"into|onto|with|without|each|allowed|taken)\b",
    re.I,
)
_SACK_STAT_NOUN = (
    r"(?:(?:quarterback|QB)\s+)?(?:tackles?(?:\s+for\s+loss)?|hits?|"
    r"pressures?|hurries?|tfls?|ints?|interceptions?|fumbles?|"
    r"forced\s+fumbles?|passes?\s+defended|hurries)"
)
_SACK_COORD_STAT = re.compile(
    rf"(?:{_SACK_NUM}|{_COUNT_NUM}|\ba\b|\ban\b|once|twice)\s+"
    rf"(?:\w+\s+){{0,3}}and\s+$",
    re.I,
)
_SACK_AND_NEXT_COUNT = re.compile(
    rf"\band\s+(?!them\b)(?:{_SACK_NUM}|{_COUNT_NUM})\s+sacks?\b",
    re.I,
)
_SACK_UNIT = r"(?:defense|defence|unit|front)"


def _sack_match_windows(text: str, match) -> tuple[str, str, str]:
    """Prefix after any earlier sack count, attached after-window, token."""
    sent_start, sent_end = _sack_clause_span(text, match.start())
    prefix = text[sent_start : match.start()]
    after = text[match.end() : sent_end]
    token = match.group(0) or ""
    local = prefix
    search_from = 0
    while True:
        prev = _SACK_COUNT.search(prefix, search_from)
        if not prev or prev.start() >= len(prefix):
            break
        local = prefix[prev.end() :]
        search_from = prev.end()
        if prev.end() >= len(prefix):
            break
    stop = _SACK_AND_NEXT_COUNT.search(after)
    if stop:
        after = after[: stop.start()]
    return local, after, token


def _sack_this_game_labels(recap: dict | None) -> set[str]:
    labels = set(_last_game_labels(None, recap))
    opp = ((recap or {}).get("oppAbbr") or "").strip().upper()
    if opp:
        labels.add(opp.lower())
    aliases = _team_aliases(None, recap)
    for key, team in aliases.items():
        if team == opp and key:
            labels.add(key.lower())
    for row in (recap or {}).get("passing") or []:
        if not isinstance(row, dict):
            continue
        player = (row.get("player") or "").strip()
        if player:
            labels.add(player.lower())
        last = _player_last(player)
        first = _player_first(player)
        if last and len(last) >= 4:
            labels.add(last)
        if first and last:
            labels.add(f"{first} {last}")
    return {lab for lab in labels if lab and len(lab) >= 2}


def _sack_name_is_this_game(name: str, recap: dict | None) -> bool:
    named = re.sub(r"^the\s+", "", (name or "").strip().lower())
    if not named:
        return False
    return any(
        named == lab or named.endswith(lab) or lab.endswith(named)
        for lab in _sack_this_game_labels(recap)
    )


def _sack_consume_labeled_entity(rest: str, labels: set[str]):
    body = re.sub(r"^(?:the\s+)", "", (rest or "").lstrip(), flags=re.I)
    skipped = len(rest or "") - len(body)
    for lab in sorted(labels, key=len, reverse=True):
        if not lab:
            continue
        hit = re.match(rf"{re.escape(lab)}\b", body, re.I)
        if hit:
            return rest[skipped + hit.end() :]
    two = re.match(
        r"([A-Za-z][A-Za-z''-]+)\s+([A-Za-z][A-Za-z''-]+)",
        body,
    )
    if two and any(
        two.group(2).lower() == lab or two.group(2).lower().endswith(lab)
        for lab in labels
        if lab
    ):
        return rest[skipped + two.end() :]
    return None


def _sack_kc_labels(recap: dict | None) -> set[str]:
    labels = {"kansas city", "chiefs", "kc", "kansas"}
    for key, team in _team_aliases(None, recap).items():
        if team == "KC" and key:
            labels.add(key.lower())
    return {lab for lab in labels if lab and len(lab) >= 2}


def _sack_consume_this_game_entity(rest: str, recap: dict | None):
    return _sack_consume_labeled_entity(rest, _sack_this_game_labels(recap))


def _sack_consume_this_game_mod(rest: str, recap: dict | None):
    """Consume one this-game modifier from the left, or None."""
    text = rest or ""
    lead = re.match(r"\s*", text)
    start = text[lead.end() :] if lead else text
    game = re.match(r"(?:in|during)\s+(?:this|the)\s+game\b", start, re.I)
    if game:
        return start[game.end() :]
    win = re.match(r"in\s+the\s+(?:win|victory|loss|defeat)\b", start, re.I)
    if win:
        rest = start[win.end() :]
        over = re.match(r"\s+(?:over|to|against)\s+", rest, re.I)
        if over:
            consumed = _sack_consume_this_game_entity(rest[over.end() :], recap)
            if consumed is None:
                return None
            return consumed
        return rest
    day_win = re.match(
        rf"in\s+(?:{_SACK_WEEKDAY})['’]s\s+(?:win|victory|loss|defeat)\b",
        start,
        re.I,
    )
    if day_win:
        return start[day_win.end() :]
    score_win = re.match(
        r"in\s+the\s+\d{1,2}\s*[-–]\s*\d{1,2}\s+(?:win|victory|loss|defeat)\b",
        start,
        re.I,
    )
    if score_win:
        return start[score_win.end() :]
    own = re.match(r"for\s+", start, re.I)
    if own:
        consumed = _sack_consume_labeled_entity(
            start[own.end() :], _sack_kc_labels(recap)
        )
        if consumed is None:
            return None
        return consumed
    day = re.match(rf"(?:on\s+)?(?:{_SACK_WEEKDAY})\b", start, re.I)
    if day:
        return start[day.end() :]
    vs = re.match(r"(?:against|versus|vs\.?|on|of|at)\s+", start, re.I)
    if vs:
        rest_ent = start[vs.end() :]
        consumed = _sack_consume_this_game_entity(rest_ent, recap)
        if consumed is None:
            return None
        return consumed
    inside = re.match(rf"inside\s+a\s+(?:{_SACK_UNIT})\b", start, re.I)
    if inside:
        return start[inside.end() :]
    return None


def _sack_skip_coord_stat(rest: str):
    hit = re.match(
        rf"and\s+(?:a|an|once|twice|{_SACK_NUM}|{_COUNT_NUM})\s+"
        rf"{_SACK_STAT_NOUN}\b",
        rest or "",
        re.I,
    )
    if not hit:
        return None
    return rest[hit.end() :]


def _sack_continuation_skips(rest: str) -> bool:
    """True when a continuation is present/rank/span — keep develop."""
    text = rest or ""
    return bool(
        _SACK_SPAN_MARK.search(text)
        or _SACK_RANK_MARK.search(text)
        or _SACK_PRESENT_CONT.search(text)
    )


def _sack_unrecognized_continuation_is_this_game() -> bool:
    """Unrecognized comma/semicolon asides keep develop (not the table)."""
    return False


_SACK_ORDINAL = (
    r"(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
    r"\d+(?:st|nd|rd|th))"
)
_SACK_DOWN = r"(?:first|second|third|fourth)\s+down"
_SACK_QUARTER_NAME = r"(?:first|second|third|fourth|q[1-4])\s+quarter"


def _sack_ranking_scope(text: str) -> bool:
    """Ranking language tied to a group/scope, not down-and-distance or plays."""
    work = text or ""
    work = re.sub(rf"\b{_SACK_DOWN}\b", " ", work, flags=re.I)
    work = re.sub(rf"\b{_SACK_QUARTER_NAME}\b", " ", work, flags=re.I)
    work = re.sub(r"\bled\s+to\b", " ", work, flags=re.I)
    if re.search(r"\ba\s+(?:team|game|season)[- ]high\b", work, re.I):
        return True
    if re.search(r"\btied\s+for\b", work, re.I):
        return True
    rank = (
        r"most|least|best|worst|tops?|high(?:est|er)?|lowest|"
        r"tied\s+for|led|leading|ranked|ranks?|"
        rf"{_SACK_ORDINAL}"
    )
    scope = (
        r"team|club|defense|unit|league|NFL|AFC|NFC|Chiefs|roster|among"
    )
    return bool(
        re.search(rf"\b(?:{rank})\b", work, re.I)
        and re.search(rf"\b(?:{scope})\b", work, re.I)
    )


def _sack_2b_continuations_enabled() -> bool:
    """N1/N2 asides and `and <past VP>` are this-game. Mutant G10 returns False."""
    return True


def _sack_play_detail_rest(rest: str):
    """Leftover after a recognized play-detail aside, or None."""
    text = (rest or "").lstrip(" ,")
    if not text:
        return None
    if re.match(r"including\s+(?:the|one|a)\b", text, re.I):
        return ""
    of_them = rf"(?:one|{_SACK_NUM}|{_COUNT_NUM}|both|two)\s+of them"
    if re.match(
        rf"{of_them}\s+(?:the\b|in\s+the\s+{_SACK_QUARTER_NAME}\b|"
        rf"on\s+{_SACK_DOWN}\b)",
        text,
        re.I,
    ):
        return ""
    if re.match(rf"(?:the\s+)?{_SACK_ORDINAL}\s+on\s+{_SACK_DOWN}\b", text, re.I):
        return ""
    if _sack_2b_continuations_enabled() and re.match(
        r"both\s+in\s+the\s+(?:first|second)\s+half\b", text, re.I
    ):
        return ""
    if _sack_2b_continuations_enabled():
        which = re.match(r"(?:which|that)\s+", text, re.I)
        if which:
            vp = text[which.end() :]
            if _SACK_PAST_VERB.match(vp) and not re.match(
                r"^(?:tied|led|ranked)\b", vp, re.I
            ):
                return ""
    clock = re.match(r"at\s+Q[1-4]\s+\d{1,2}:\d{2},\s+", text, re.I)
    if clock and _SACK_PAST_VERB.match(text[clock.end() :]):
        return ""
    return None


def _sack_strip_function_owner(name: str) -> str:
    work = (name or "").strip()
    while True:
        nxt = _SACK_FUNC_WORDS.sub("", work, count=1)
        if nxt == work:
            return work.strip()
        work = nxt


def _sack_is_prior_clause(front: str) -> bool:
    """True for an earlier independent clause, not a leading adverbial."""
    text = (front or "").strip().rstrip(",")
    if re.search(r",\s+with$", text, re.I):
        return True
    return bool(re.search(rf"{_SACK_CREDIT_ANY}\b[\s\S]*\band$", text, re.I))


def _sack_after_has_this_game(after: str, recap: dict | None) -> bool:
    rest = after or ""
    while rest.strip() and rest.strip()[0] in ",;:—–-.":
        rest = rest.strip()[1:]
    return _sack_consume_this_game_mod(rest, recap) is not None


def _sack_after_allowed(
    after: str, recap: dict | None, *, possessive: bool = False
) -> bool:
    """True when every modifier on this count is a this-game allowlist item."""
    rest = after or ""
    while True:
        if re.match(r"^[ \t]*[\n\r]", rest or ""):
            return True
        rest = rest.strip()
        if not rest:
            return True
        if rest[0] in ".!?":
            return True
        if rest[0] in ",;:—–-":
            rest = rest[1:].lstrip()
            if not rest:
                return True
            if re.match(r"and\b", rest, re.I):
                continue
            if rest and _SACK_SCOPE_PREP.match(rest):
                continue
            play = _sack_play_detail_rest(rest)
            if play is not None:
                rest = play
                continue
            if _sack_ranking_scope(rest) or _sack_continuation_skips(rest):
                return False
            if _SACK_PAST_VERB.match(rest) and not re.match(
                r"^(?:tied|led|ranked)\b", rest, re.I
            ):
                rest = ""
                continue
            return _sack_unrecognized_continuation_is_this_game()
        if re.match(r"and\b", rest, re.I):
            after_stat = _sack_skip_coord_stat(rest)
            if after_stat is not None:
                rest = after_stat
                continue
            tail = re.sub(r"^and\s*", "", rest, flags=re.I)
            tail = tail.lstrip(" ,")
            play = _sack_play_detail_rest(tail)
            if play is not None:
                rest = play
                continue
            if re.match(rf"(?:{_SACK_NUM}|{_COUNT_NUM})\b", tail, re.I):
                return True
            if re.match(r"(?:the|a|an)\b", tail, re.I):
                return True
            if re.match(rf"{_PROPER_NAME}\s+\w+", tail):
                return True
            if _sack_2b_continuations_enabled():
                then = re.match(r"then\s+", tail, re.I)
                vp = tail[then.end() :] if then else tail
                if (
                    _SACK_PAST_VERB.match(vp)
                    and not re.match(r"^(?:tied|led|ranked)\b", vp, re.I)
                    and not _sack_ranking_scope(vp)
                    and not _sack_continuation_skips(vp)
                ):
                    rest = ""
                    continue
            return False
        if possessive and not _SACK_SCOPE_PREP.match(rest):
            if _sack_ranking_scope(rest) or _sack_continuation_skips(rest):
                return False
            past = _SACK_PAST_VERB.match(rest)
            if not past:
                return False
            rest = rest[past.end() :]
            if _sack_ranking_scope(rest) or _sack_continuation_skips(rest):
                return False
            rest = rest.strip()
            if rest and rest[0] in ",;:—–-":
                return False
            return True
        consumed = _sack_consume_this_game_mod(rest, recap)
        if consumed is not None:
            rest = consumed
            continue
        if re.match(r"(?:that|which|who)\b", rest, re.I):
            nxt = re.search(r"\band\b", rest)
            rest = rest[nxt.start() :] if nxt else ""
            continue
        return False


def _sack_front_allowed(prefix: str, recap: dict | None, owner: str = "") -> bool:
    owner = _sack_strip_function_owner(owner)
    people = list(re.finditer(_DEFENDER_PERSON, prefix or ""))
    if owner:
        front = (prefix or "").strip()
    elif people:
        front = (prefix or "")[: people[-1].start()].strip()
    else:
        front = (prefix or "").strip()
    front = re.sub(r"^(?:the|a|an)\s+\w+\s*", "", front, flags=re.I).strip(" ,")
    if not front:
        return True
    if _sack_is_prior_clause(front):
        return True
    return _sack_after_allowed(front, recap)


def _sack_count_is_bare(prefix: str, token: str) -> bool:
    """Approximate/bounded counts keep develop; team-high adjectives stay."""
    head = prefix or ""
    if _SACK_TEAM_HIGH.search(head):
        return True
    if _SACK_APPROX.search(head):
        return False
    if re.search(
        r"\b(?:nearly|about|around|roughly|almost|close\s+to|"
        r"fewer\s+than|less\s+than|at\s+least|more\s+than|"
        r"up\s+to|another)\b",
        token or "",
        re.I,
    ):
        return False
    return True


def _sack_present_tense(prefix: str, token: str) -> bool:
    return bool(
        re.search(r"\b(?:has|have|leads)\b", token or "", re.I)
        or re.search(
            r"\b(?:has|have|leads)\b(?!\s+to\b)(?:\s+\w+){0,6}\s+$",
            prefix or "",
            re.I,
        )
    )


def _sack_modal_or_negated(prefix: str, token: str) -> bool:
    window = (prefix or "")[-48:] + " " + (token or "")
    if re.search(
        r"\b(?:will|would|could|should|might|may|needs?\s+to)\b",
        window,
        re.I,
    ):
        return True
    return bool(
        re.search(
            r"\b(?:did not|didn't|does not|doesn't|never|no longer)\b",
            (prefix or "")[-40:],
            re.I,
        )
    )


def _sack_strip_coord_stats(prefix: str) -> str:
    work = prefix
    while True:
        stripped = _SACK_COORD_STAT.sub("", work)
        if stripped == work:
            return work
        work = stripped


def _sack_shared_subject(prefix: str) -> bool:
    """Coordinated names sharing one verb, or combined/between-them.

    The last name is often *in* the sack match (``Nwankpa had three sacks``),
    so the prefix ends at ``and ``.
    """
    work = _sack_strip_coord_stats(prefix)
    if re.search(
        r"\b(?:combined|together|shared|split)\s+(?:for\s+)?$",
        work,
        re.I,
    ):
        return True
    if re.search(r"\bbetween them\b", work, re.I):
        return True
    if re.search(
        rf"{_DEFENDER_PERSON}(?:\s*,\s*{_DEFENDER_PERSON})*\s*,?\s+and\s+"
        rf"(?:{_DEFENDER_PERSON}\s+)?$",
        work,
    ):
        return True
    if re.search(
        rf"{_DEFENDER_PERSON}(?:\s*,\s*{_DEFENDER_PERSON})*\s*,?\s+and\s+"
        rf"{_DEFENDER_PERSON}\s+",
        work,
    ):
        return True
    return False


def _sack_coordinated_names(prefix: str) -> list[str]:
    work = _sack_strip_coord_stats(prefix)
    hit = re.search(
        rf"({_PROPER_NAME}{_NAME_SUFFIX}(?:\s*,\s*{_PROPER_NAME}{_NAME_SUFFIX})*"
        rf"\s*,?\s+and\s+(?:{_PROPER_NAME}{_NAME_SUFFIX})?)",
        work,
    )
    if not hit:
        return []
    return [name.strip() for name in re.findall(_DEFENDER_PERSON, hit.group(1))]


def _sack_shared_sum_matches(text: str, match, recap: dict | None, claimed) -> bool:
    """True when every named defender binds and claimed == sum of their sacks."""
    if claimed is None:
        return False
    prefix, _after, _token = _sack_match_windows(text, match)
    if not _sack_shared_subject(prefix):
        return False
    names = _sack_coordinated_names(prefix)
    groups = match.groupdict() if getattr(match, "re", None) and match.re.groupindex else {}
    owner = (groups.get("sack_owner") or "").strip()
    if owner and _player_last(owner) not in {_player_last(n) for n in names}:
        names.append(owner)
    if len(names) < 2:
        return False
    table = _defender_table(recap)
    if not table:
        return False
    index = _index_player_values(
        table,
        lambda row: None if row.get("sacks") is None else float(row["sacks"]),
    )
    total = 0.0
    for name in names:
        bound = _lookup_player(index, name)
        if bound is None:
            return False
        total += float(bound)
    return _sacks_equal(claimed, total)


def _sack_claim_beyond_last_game(text: str, match, recap: dict | None) -> bool:
    """True → skip the defender table (keep develop). Allowlist, not denylist."""
    prefix, after, token = _sack_match_windows(text, match)
    sent_start, sent_end = _sack_clause_span(text, match.start())
    full_after = text[match.end() : sent_end]
    if _percent_sack_rate_skip(prefix + token + full_after, match):
        return True
    if _season_rate_companion_skip(f"{token} {full_after}"):
        return True
    if _sack_modal_or_negated(prefix, token):
        return True
    if not _sack_count_is_bare(prefix, token):
        return True
    possessive = bool(_POSSESSIVE_PRESSURE.search(prefix + token))
    if not _sack_after_allowed(full_after, recap, possessive=possessive):
        return True
    groups = match.groupdict() if getattr(match, "re", None) and match.re.groupindex else {}
    owner = _sack_strip_function_owner((groups.get("sack_owner") or "").strip())
    sent_prefix = text[sent_start : match.start()]
    if not _sack_front_allowed(sent_prefix, recap, owner):
        return True
    if _sack_present_tense(prefix, token) and not _sack_after_has_this_game(
        full_after, recap
    ):
        return True
    return False


def _sack_named_defender(text: str, match, recap: dict | None) -> str:
    """Named defender that owns this sack count, or ''."""
    groups = match.groupdict() if getattr(match, "re", None) and match.re.groupindex else {}
    if (groups.get("sack_qb") or "").strip():
        return ""
    prefix, after, token = _sack_match_windows(text, match)
    if re.search(
        r"\b(?:was\s+)?sacked\b|\bwent down\b|\btaken down\b",
        token,
        re.I,
    ):
        return ""
    if re.search(r"\bof\s+the\s+$", prefix, re.I):
        return ""
    if _sack_shared_subject(prefix):
        return ""
    work = _sack_strip_coord_stats(prefix)
    if _SACK_NONCREDIT_VERB.search(work[-48:] if len(work) > 48 else work):
        return ""
    if re.search(
        rf"\b(?:the\s+)?{_SACK_UNIT}\b",
        work,
        re.I,
    ) and not re.search(
        r"\bled\s+the\s+(?:club|team)\s+with\s+$",
        work,
        re.I,
    ):
        return ""
    hits: list[tuple[int, str]] = []
    for poss in _POSSESSIVE_PRESSURE.finditer(prefix + token):
        if poss.end() <= len(prefix):
            continue
        hits.append((poss.start(), poss.group(1).strip()))
    person = _DEFENDER_PERSON
    credit = _SACK_CREDIT_ANY
    for pat in (
        rf"{person},?\s+who\s+{_OWNER_ADVERB}{credit}\b.{{0,72}}$",
        rf"{person}\s+{_OWNER_ADVERB}{credit}\s+"
        rf"(?:(?:a\s+)?(?:team|game|club|season)[- ]high\s+)?$",
    ):
        found = re.search(pat, work)
        if not found:
            continue
        between = work[found.end(1) :]
        if re.search(rf"\b(?:the\s+)?{_SACK_UNIT}\b", between, re.I) and not re.search(
            r"\bled\s+the\s+(?:club|team)\s+with\s+$",
            work,
            re.I,
        ):
            continue
        if _SACK_NONCREDIT_VERB.search(between):
            continue
        hits.append((found.start(), found.group(1).strip()))
    named = _sack_strip_function_owner((groups.get("sack_owner") or "").strip())
    if named:
        hits.append((len(work), named))
    if not hits:
        return ""
    raw = max(hits, key=lambda item: item[0])[1]
    peeled = _peel_team_prefix(raw, recap)
    if not peeled:
        return ""
    if _lookup_player(_passer_sides(recap), peeled) is not None:
        return ""
    last = _player_last(peeled)
    if last in _QB_ALIASES:
        return ""
    return peeled


def _defender_sacks_for_claim(text: str, match, recap: dict | None):
    """Official last-game sacks for this defender count, or None to skip.

    None means keep today's path. 0 is a real table value and must flag.
    """
    if _sack_claim_beyond_last_game(text, match, recap):
        return None
    name = _sack_named_defender(text, match, recap)
    if not name:
        return None
    table = _defender_table(recap)
    if table:
        index = _index_player_values(
            table,
            lambda row: None if row.get("sacks") is None else float(row["sacks"]),
        )
        bound = _lookup_player(index, name)
        if bound is None:
            return None
        return bound
    leader, value = _sack_leader_entry(recap)
    if leader and value is not None and _same_defender(name, leader):
        return value
    return None


_SCRAMBLE_COUNT = re.compile(
    rf"\bscrambled(?:\s+(?:up the middle|right end|left end))?"
    rf"\s+(?P<verb_n>once|twice|{_COUNT_NUM})(?:\s+times)?"
    rf"(?!\s+yards?|\s+yds?\b)\b"
    rf"|\b(?P<noun_n>once|twice|{_COUNT_NUM})\s+scrambles?\b",
    re.I,
)
_SCRAMBLE_PRIOR = re.compile(
    r"\b(?:prior game|previous game|prior-game|last week)\b",
    re.I,
)


def _scramble_use_rush_attempts() -> bool:
    """Mutant G5: compare scramble counts with the QB's rushing attempts."""
    return False


def _scramble_qb_names(recap: dict | None) -> list[str]:
    names = []
    seen: set[str] = set()
    for row in (recap or {}).get("passing") or []:
        if not isinstance(row, dict):
            continue
        player = (row.get("player") or "").strip()
        if not player:
            continue
        key = _player_full_key(player)
        if key and key not in seen:
            seen.add(key)
            names.append(player)
    return names


def _scramble_name_in_text(text: str, qb_name: str) -> bool:
    last = _player_last(qb_name)
    if last and re.search(rf"\b{re.escape(last)}\b", text or "", re.I):
        return True
    first = _player_first(qb_name)
    if first and last:
        init = re.escape(first[0])
        if re.search(rf"\b{init}\.{re.escape(last)}\b", text or "", re.I):
            return True
    return False


def _official_scrambles(recap: dict | None, qb_name: str):
    if not qb_name:
        return None
    if _scramble_use_rush_attempts():
        index = _index_player_values(
            (recap or {}).get("touches") or [],
            lambda row: None if row.get("rushes") is None else int(row["rushes"]),
        )
        bound = _lookup_player(index, qb_name)
        return None if bound is None else int(bound)
    last = _player_last(qb_name)
    if not last:
        return None
    n = 0
    for play in _plays(recap):
        text = play.get("text") or ""
        low = text.lower()
        if "kneel" in low or "scrambl" not in low:
            continue
        if re.search(rf"\b{re.escape(last)}\b", text, re.I):
            n += 1
    return n


def _scramble_claim_out_of_scope(sentence: str, recap: dict | None) -> bool:
    if _SEASON_SPAN.search(sentence or ""):
        return True
    if _SCRAMBLE_PRIOR.search(sentence or ""):
        return True
    prior = _prior_game_labels(recap)
    low = (sentence or "").lower()
    return any(lab and lab in low for lab in prior if len(lab) >= 4)


def _check_scramble_counts(field: str, recap: dict | None) -> list[str]:
    if not field or not _plays(recap):
        return []
    issues = []
    last_qb = ""
    qbs = _scramble_qb_names(recap)
    for sentence in _split_sentences(field):
        for qb in qbs:
            if _scramble_name_in_text(sentence, qb):
                last_qb = qb
        for match in _SCRAMBLE_COUNT.finditer(sentence):
            if _scramble_claim_out_of_scope(sentence, recap):
                continue
            claimed = _match_count(match)
            if claimed is None:
                continue
            prefix = sentence[: match.start()]
            named = [
                qb
                for qb in qbs
                if _scramble_name_in_text(prefix, qb)
                or _scramble_name_in_text(sentence[: match.end()], qb)
            ]
            if named:
                owner = named[-1]
            elif re.match(r"^(?:he|his)\b", sentence.strip(), re.I) or re.search(
                r"\b(?:he|his)\b", prefix[-16:], re.I
            ):
                owner = last_qb
            else:
                owner = ""
            if not owner:
                continue
            official = _official_scrambles(recap, owner)
            if official is None or claimed == official:
                continue
            issues.append(
                f"scrambles {claimed} disagrees with ESPN {official} "
                f"({match.group(0)!r})"
            )
    return issues


def _check_sack_counts(text: str, recap: dict | None) -> list[str]:
    if not text:
        return []
    issues = []
    by_player = _sacks_taken_by_player(recap)
    for match in _SACK_COUNT.finditer(text):
        sentence = _sentence_at(text, match.start())
        defender_official = _defender_sacks_for_claim(text, match, recap)
        if defender_official is not None:
            claimed = _match_count(match)
            if claimed is None or _sacks_equal(claimed, defender_official):
                continue
            official = _fmt_sacks(defender_official)
            issues.append(
                f"sacks {claimed} disagrees with ESPN {official} "
                f"({match.group(0)!r})"
            )
            continue
        claimed = _match_count(match)
        if _sack_shared_sum_matches(text, match, recap, claimed):
            continue
        if re.search(r"\d+\.\d+", match.group(0) or ""):
            continue
        if _skip_pressure_claim(sentence, match, recap):
            continue
        groups = match.groupdict() if match.re.groupindex else {}
        named = (
            (groups.get("sack_owner") or groups.get("sack_qb") or "")
        ).strip()
        player_official = _lookup_player(by_player, named) if named else None
        side = _pressure_side(sentence, match, recap)
        official = (
            player_official
            if player_official is not None
            else _official_sacks(recap, side)
        )
        if claimed is None or official is None or claimed == official:
            continue
        other = _official_sacks(
            recap, "opp_qb" if side == "kc_qb" else "kc_qb"
        )
        # Bare rush/coverage "zero sacks" next to the defense's hit total
        # is recorded pressure, not Mahomes' sacks-taken. KC / protection
        # / line subjects and a Mahomes hit count (8, not 10) still fail.
        if _defense_recorded_sack_skip(sentence, claimed, side, other, recap):
            continue
        issues.append(
            f"sacks {claimed} disagrees with ESPN {official} "
            f"({match.group(0)!r})"
        )
    return issues


def _check_qb_hit_counts(text: str, recap: dict | None) -> list[str]:
    if not text:
        return []
    issues = []
    for match in _QB_HIT_COUNT.finditer(text):
        sentence = _sentence_at(text, match.start())
        if _skip_pressure_claim(sentence, match, recap):
            continue
        claimed = _match_count(match)
        side = _pressure_side(sentence, match, recap)
        official = _official_qb_hits(recap, side)
        if claimed is None or official is None or claimed == official:
            continue
        other = _official_qb_hits(
            recap, "opp_qb" if side == "kc_qb" else "kc_qb"
        )
        # Bare "10 hits" that matches KC's recorded total is the defense, not
        # an invented Mahomes-hit line. Name Mahomes and the other total fails.
        # Use the while-split clause so a later Mahomes clause cannot hide a
        # false hit count on Cousins.
        clause = _local_pressure_clause(sentence, match)
        if (
            other is not None
            and claimed == other
            and side == "kc_qb"
            and not re.search(r"\b(?:mahomes|patrick)\b", clause, re.I)
        ):
            continue
        issues.append(
            f"QB hits {claimed} disagrees with ESPN {official} "
            f"({match.group(0)!r})"
        )
    return issues


def _parse_elapsed_claim(raw: str):
    text = (raw or "").strip().lower()
    if re.match(r"\d{1,2}:\d{2}$", text):
        return _clock_seconds(text)
    match = re.search(rf"({_NUM_TOKEN})\s+minutes?", text, re.I)
    if not match:
        return None
    minutes = _parse_count(match.group(1))
    return None if minutes is None else minutes * 60


def _check_opening_drive(text: str, recap: dict | None) -> list[str]:
    elapsed = _first_score_elapsed(recap)
    if not text or elapsed is None:
        return []
    issues = []
    for match in _OPENING_DRIVE.finditer(text):
        claimed = _parse_elapsed_claim(match.group(1))
        if claimed is None or claimed == elapsed:
            continue
        mm, ss = divmod(elapsed, 60)
        issues.append(
            f"opening drive lasted {mm}:{ss:02d}, not {match.group(1)} "
            f"({match.group(0)!r})"
        )
    return issues


def _check_eligible_on_score(text: str, recap: dict | None) -> list[str]:
    eligible = [
        row
        for row in (recap or {}).get("eligible") or []
        if isinstance(row, dict)
    ]
    scores = [
        play
        for play in (recap or {}).get("scoringPlays") or []
        if isinstance(play, dict)
    ]
    if not text or not eligible or not scores:
        return []
    score_clocks = {
        (int(play.get("quarter") or 0), str(play.get("clock") or ""))
        for play in scores
    }
    issues = []
    for match in re.finditer(r"\beligible\b", text, re.I):
        clause = _clause_at(text, match.start(), match.end())
        low = clause.lower()
        if not re.search(
            r"\b(?:touchdown|td|score)\b.{0,48}\bwith\b.{0,40}\beligible\b",
            low,
        ):
            continue
        if re.search(r"\bbut\b.{0,80}\beligible\b", low):
            continue
        for row in eligible:
            last = _player_last(row.get("player") or "")
            if not last or not re.search(rf"\b{re.escape(last)}\b", low):
                continue
            clock = (int(row.get("quarter") or 0), str(row.get("clock") or ""))
            if clock not in score_clocks:
                issues.append(
                    f"{row.get('player') or last} was not eligible on that "
                    f"scoring play ({clause!r})"
                )
    return issues


def _official_int_clocks(recap: dict | None) -> set[tuple[str, int, str]]:
    out = set()
    for play in _plays(recap):
        if play.get("kind") != "int" and "intercept" not in (play.get("text") or "").lower():
            continue
        last = _player_last(play.get("interceptedBy") or "")
        if not last:
            continue
        out.add((last, int(play.get("quarter") or 0), str(play.get("clock") or "")))
    for row in (recap or {}).get("driveResults") or []:
        if not isinstance(row, dict):
            continue
        if (row.get("result") or "").upper() != "INT":
            continue
        detail = row.get("detail") or ""
        who = re.search(r"\b([A-Z]\.[A-Za-z''-]+)\s+intercept", detail, re.I)
        last = _player_last(who.group(1) if who else "")
        if last:
            out.add((last, int(row.get("quarter") or 0), str(row.get("clock") or "")))
    return out


def _check_int_clocks(text: str, recap: dict | None) -> list[str]:
    official = _official_int_clocks(recap)
    if not text or not official:
        return []
    issues = []
    official_names = {name for name, _, _ in official}
    for match in _INT_AT_CLOCK.finditer(text):
        raw = match.group(1) or ""
        if not raw[:1].isupper():
            continue
        last = _player_last(raw)
        quarter = int(match.group(2))
        clock = match.group(3)
        if not last or last not in official_names:
            continue
        if (last, quarter, clock) in official:
            continue
        issues.append(
            f"{match.group(1)} interception was not at Q{quarter} {clock} "
            f"({match.group(0)!r})"
        )
    return issues


def _official_pass_tds(recap: dict | None):
    passing = [
        row
        for row in (recap or {}).get("passing") or []
        if isinstance(row, dict) and (row.get("team") or "").upper() == "KC"
    ]
    if not passing:
        return None
    row = passing[0]
    if row.get("touchdowns") is None:
        return None
    return int(row["touchdowns"])


def _check_pass_touchdowns(text: str, recap: dict | None) -> list[str]:
    official = _official_pass_tds(recap)
    if not text or official is None:
        return []
    issues = []
    for match in _PASS_TD_COUNT.finditer(text):
        sentence = _sentence_at(text, match.start())
        low = sentence.lower()
        if (
            "mahomes" not in low
            and "touchdown passes" not in low
            and not re.search(r"\d{1,2}-of-\d{1,2}", low)
        ):
            continue
        claimed = _match_count(match)
        if claimed is None or claimed == official:
            continue
        issues.append(
            f"passing touchdowns {claimed} disagrees with ESPN {official} "
            f"({match.group(0)!r})"
        )
    return issues


# In-season offline editions from the Grok path have been 3,929–4,726 words.
# The 2026-09-29 fallback was ~1,925 and must not auto-publish.
OFFLINE_WORD_FLOOR = 3000
_MIN_DUP_CHARS = 80
_RECORD_TOKEN = re.compile(r"\b(\d+)-(\d+)(?:-(\d+))?\b")
_STALE_AUGUST = re.compile(r"\bAugust\b", re.IGNORECASE)
_STALE_PRESEASON = re.compile(r"\bpreseason\b", re.IGNORECASE)
# Contrast with the preseason, not "this edition is preseason".
_PRESEASON_COMPARE = re.compile(
    r"(?:ahead of|better than|worse than|more than|less than|than|"
    r"before|after|versus|vs\.?)\s+(?:the\s+)?preseason"
    r"|preseason\s+(?:forecast|script|expectation|expectations)"
    r"|preseason\s+did\s+not"
    r"|problem\s+the\s+preseason",
    re.IGNORECASE,
)
_STALE_CURRENT_SEASON = re.compile(
    r"\blooks?\s+most\s+2025\b"
    r"|\bthe\s+2025\s+Chiefs\s+are\b"
    r"|\bKC\s+2025\s+record\b"
    r"|\bthis\s+2025\s+season\b"
    r"|\bcurrent\s+2025\b",
    re.IGNORECASE,
)


def edition_word_count(narrative: dict | None) -> int:
    """Whitespace-separated words across generated edition sections."""
    return len(edition_text(narrative).split())


def _desk_section_empty(value) -> bool:
    """True for missing/empty desk-section shapes, including ``[{}]``."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, dict):
        if not value:
            return True
        return all(_desk_section_empty(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        if not value:
            return True
        return all(_desk_section_empty(item) for item in value)
    return False


def missing_desk_sections(narrative: dict | None) -> list[str]:
    """Required desk sections that are missing, empty, or only empty rows."""
    payload = narrative or {}
    missing = []
    for key in REQUIRED_DESK_SECTIONS:
        if key not in payload or _desk_section_empty(payload.get(key)):
            missing.append(key)
    return missing


def needs_length_expansion(narrative: dict | None) -> bool:
    """True when words are under the publish floor or a required desk is empty.

    N-1 (3899) triggers. N (3900) with zero missing desks does not.
    One missing desk triggers even at or above the floor.
    """
    if missing_desk_sections(narrative):
        return True
    return edition_word_count(narrative) < PUBLISH_WORD_FLOOR


def section_word_counts(narrative: dict | None) -> dict[str, int]:
    """Whitespace-separated words per generated section, including desk keys."""
    payload = narrative or {}
    keys = list(_EDITION_KEYS) + [
        key for key in REQUIRED_DESK_SECTIONS if key not in _EDITION_KEYS
    ]
    counts: dict[str, int] = {}
    for key in keys:
        parts: list[str] = []
        _walk_prose(payload.get(key), parts)
        counts[key] = len(" ".join(parts).split()) if parts else 0
    return counts


def record_token(value: str) -> str:
    """Normalize '3-0', '3-0-0', or 'Preseason 0-1' for comparison."""
    text = (value or "").strip()
    text = re.sub(r"^preseason\s+", "", text, flags=re.IGNORECASE)
    match = _RECORD_TOKEN.search(text)
    if not match:
        return text.lower()
    wins, losses, ties = match.group(1), match.group(2), match.group(3) or "0"
    if ties == "0":
        return f"{wins}-{losses}"
    return f"{wins}-{losses}-{ties}"


def _check_record_match(narrative: dict | None, schedule) -> list[str]:
    if schedule is None:
        return []
    phase = (narrative or {}).get("phase") or {}
    expected = phase_mod.current_record(schedule, phase)
    actual = ((narrative or {}).get("record") or "").strip()
    ptype = phase.get("type") or ""
    if ptype in ("regular", "postseason") and not expected:
        return [
            "in-season record missing from the schedule; refusing last-season fallback"
        ]
    if not expected:
        return []
    if record_token(actual) != record_token(expected):
        return [
            f"record {actual or '(empty)'} disagrees with schedule record {expected}"
        ]
    return []


def _in_season_phase(narrative: dict | None) -> bool:
    ptype = ((narrative or {}).get("phase") or {}).get("type") or ""
    return ptype in ("regular", "postseason")


def _stale_preseason_claim(text: str) -> bool:
    """True when in-season copy treats now as preseason, not a comparison."""
    if not _STALE_PRESEASON.search(text or ""):
        return False
    for match in _STALE_PRESEASON.finditer(text or ""):
        window = (text or "")[max(0, match.start() - 48) : match.end() + 32]
        if not _PRESEASON_COMPARE.search(window):
            return True
    return False


def _check_stale_season_copy(narrative: dict | None) -> list[str]:
    if not _in_season_phase(narrative):
        return []
    text = edition_text(narrative)
    if not text.strip():
        return []
    issues = []
    if _STALE_AUGUST.search(text):
        issues.append("in-season edition contains 'August'")
    if _stale_preseason_claim(text):
        issues.append("in-season edition contains 'preseason'")
    for match in _STALE_CURRENT_SEASON.finditer(text):
        issues.append(
            f"in-season edition treats 2025 as the current season ({match.group(0)!r})"
        )
        break
    return issues


def _section_paragraphs(narrative: dict | None) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    for key in (
        "storyline",
        "lastGameReview",
        "currentState",
        "gamePlan",
        "spotlight",
    ):
        parts: list[str] = []
        _walk_prose((narrative or {}).get(key), parts)
        paras = []
        for part in parts:
            text = " ".join(str(part).lower().split())
            if len(text) >= _MIN_DUP_CHARS:
                paras.append(text)
        sections[key] = paras
    return sections


def _check_duplicate_copy(narrative: dict | None) -> list[str]:
    seen: dict[str, list[str]] = {}
    for section, paras in _section_paragraphs(narrative).items():
        for para in paras:
            seen.setdefault(para, []).append(section)
    issues = []
    reported = set()
    for _text, sections in seen.items():
        key = tuple(sorted(set(sections)))
        if len(set(sections)) >= 2 and key not in reported:
            reported.add(key)
            issues.append(
                "duplicated paragraph across " + ", ".join(sorted(set(sections)))
            )
        elif len(sections) >= 3 and "repeat" not in reported:
            reported.add("repeat")
            issues.append("duplicated paragraph repeated 3+ times")
    return issues


def _check_offline_word_floor(narrative: dict | None) -> list[str]:
    generator = ((narrative or {}).get("generator") or "").lower()
    if not generator.startswith("offline"):
        return []
    if not _in_season_phase(narrative):
        return []
    count = edition_word_count(narrative)
    if count < OFFLINE_WORD_FLOOR:
        return [
            f"offline edition is {count} words; floor is {OFFLINE_WORD_FLOOR} "
            "(refusing auto-publish)"
        ]
    return []


def _upcoming_reg_post(schedule) -> bool:
    for game in schedule or []:
        if not isinstance(game, dict):
            continue
        if game.get("seasonType") not in ("reg", "post"):
            continue
        if game.get("completed"):
            continue
        return True
    return False


def _offseason_while_slate_open(narrative: dict | None, schedule=None) -> bool:
    ptype = ((narrative or {}).get("phase") or {}).get("type")
    return ptype == "offseason" and _upcoming_reg_post(schedule)


def _check_offseason_slate(narrative: dict | None, schedule=None) -> list[str]:
    """Hold offseason editions while regular/post games are still ahead."""
    if _offseason_while_slate_open(narrative, schedule):
        return [
            "offseason phase while the slate still has upcoming "
            "regular/postseason games"
        ]
    return []


def _playoff_last_game(narrative: dict | None) -> dict | None:
    phase = ((narrative or {}).get("phase") or {})
    last = phase.get("lastGame") or (narrative or {}).get("lastGame")
    return last if isinstance(last, dict) else None


def _playoff_next_unknown(narrative: dict | None, schedule=None) -> bool:
    """True after a playoff win when ESPN has not posted the next row."""
    last = _playoff_last_game(narrative)
    if not last or last.get("seasonType") != "post":
        return False
    if not phase_mod.is_final(last):
        return False
    kc, opp = last.get("kcScore"), last.get("oppScore")
    if kc is None or opp is None or kc <= opp:
        return False
    for game in schedule or []:
        if not isinstance(game, dict):
            continue
        if game.get("seasonType") not in ("reg", "post"):
            continue
        if phase_mod.is_upcoming(game):
            return False
    return True


def _check_playoff_next_unknown(
    narrative: dict | None, schedule=None
) -> list[str]:
    """Hold a playoff bye / unposted opponent instead of treating it as over."""
    if _playoff_next_unknown(narrative, schedule):
        return ["playoff next game is unknown; holding"]
    return []


def check_copy_gates(narrative: dict | None, schedule=None) -> list[str]:
    """Record, stale-season, duplication, and offline word-count gates."""
    issues = _check_record_match(narrative, schedule)
    issues.extend(_check_stale_season_copy(narrative))
    issues.extend(_check_duplicate_copy(narrative))
    issues.extend(_check_offline_word_floor(narrative))
    return issues


def check_diagram_captions(narrative: dict | None) -> list[str]:
    """Visible SVG footer text must come from the card's why."""
    issues = []
    for xo in (narrative or {}).get("xsandos") or []:
        if not isinstance(xo, dict):
            continue
        rel = (xo.get("diagram") or "").strip()
        why = (xo.get("why") or "").strip()
        if not rel or not why:
            continue
        path = config.PUBLIC_DIR / rel
        if not path.is_file():
            issues.append(
                f"XO diagram missing for {xo.get('concept') or rel}: {rel}"
            )
            continue
        visible = diagrams.visible_caption(path.read_text(encoding="utf-8"))
        if not diagrams.caption_matches_why(visible, why):
            issues.append(
                f"XO caption does not match why for "
                f"{xo.get('concept') or rel}"
            )
    return issues


_PLAY_DOWN_DISTANCE = re.compile(
    r"\b(?P<down>1st|2nd|3rd|4th|first|second|third|fourth)-and-"
    r"(?P<dist>\d{1,2}|short|medium|long)\b",
    re.IGNORECASE,
)
_DOWN_ORDINAL = {
    "1st": 1,
    "first": 1,
    "2nd": 2,
    "second": 2,
    "3rd": 3,
    "third": 3,
    "4th": 4,
    "fourth": 4,
}
_LED_RECEIVERS_OR_TEAM = re.compile(
    r"\b(?P<player>[A-Z][A-Za-z.'’\-]+(?:\s+[A-Z][A-Za-z.'’\-]+){0,3})\s+"
    r"(?:still\s+|also\s+|alone\s+)?led the (?P<group>receivers|team)\s+"
    r"(?P<link>with|in)\s+(?P<rest>[^.]+)",
)
_PREDICTION_VENUES = re.compile(
    r"\b(?:polymarket|kalshi|predictit|predict\.it|metaculus|manifold|"
    r"prediction markets?)\b",
    re.IGNORECASE,
)
_CHAMPIONSHIP_PRICE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:percent|%)\s+to win the\s+"
    r"(?:championship|super bowl|afc)\b",
    re.IGNORECASE,
)
_MARKET_CUTOVER = "2026-10-27"
_BLOCKED_FUTURES = frozenset(
    {"polymarket", "kalshi", "predictit", "metaculus", "manifold"}
)


def _has_blocked_market_copy(text: str) -> bool:
    blob = text or ""
    return bool(
        _PREDICTION_VENUES.search(blob) or _CHAMPIONSHIP_PRICE.search(blob)
    )


def _distance_bucket(distance: int) -> str:
    if distance <= 3:
        return "short"
    if distance <= 6:
        return "medium"
    return "long"


def _claimed_play_yards(sentence: str) -> int | None:
    hyphen = re.search(
        rf"\b({_COUNT_NUM})\s*-yard\b",
        sentence or "",
        re.IGNORECASE,
    )
    if hyphen:
        return _parse_count(hyphen.group(1))
    for_yards = re.search(
        rf"\bfor\s+({_COUNT_NUM})\s+yards?\b",
        sentence or "",
        re.IGNORECASE,
    )
    if for_yards:
        return _parse_count(for_yards.group(1))
    return None


def _down_claim_matches(play: dict, claimed_down: int, claimed_dist: str) -> bool:
    down = play.get("down")
    distance = play.get("distance")
    try:
        down_i = int(down)
        dist_i = int(distance)
    except (TypeError, ValueError):
        return False
    if down_i != claimed_down:
        return False
    token = (claimed_dist or "").lower()
    if token.isdigit():
        return dist_i == int(token)
    return _distance_bucket(dist_i) == token


def _check_down_and_distance(text: str, recap: dict | None) -> list[str]:
    """Play-bound down-and-distance must match ESPN PBP, not scheme talk."""
    if not text:
        return []
    plays = [
        play
        for play in _plays(recap)
        + _plays((recap or {}).get("prior") if isinstance(recap, dict) else None)
        if isinstance(play, dict)
    ]
    if not plays:
        return []
    issues: list[str] = []
    seen: set[str] = set()
    for match in _PLAY_DOWN_DISTANCE.finditer(text):
        sentence = _claim_window(text, match.start())
        yards = _claimed_play_yards(sentence)
        if yards is None:
            continue
        player = ""
        for play in plays:
            last = _player_last(play.get("target") or "")
            if last and re.search(rf"\b{re.escape(last)}\b", sentence, re.I):
                player = last
                break
        if not player:
            continue
        claimed_down = _DOWN_ORDINAL.get(match.group("down").lower())
        claimed_dist = match.group("dist")
        if not claimed_down:
            continue
        bound = [
            play
            for play in plays
            if _player_last(play.get("target") or "") == player
            and play.get("yards") == yards
            and "no play" not in (play.get("text") or "").lower()
        ]
        annotated = [play for play in bound if play.get("down") is not None]
        if not annotated:
            continue
        if any(
            _down_claim_matches(play, claimed_down, claimed_dist)
            for play in annotated
        ):
            continue
        key = sentence.lower()
        if key in seen:
            continue
        seen.add(key)
        official = annotated[0]
        names = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th"}
        try:
            label = names[int(official.get("down"))]
        except (TypeError, ValueError, KeyError):
            label = str(official.get("down"))
        issues.append(
            f"down-and-distance {match.group(0)} disagrees with ESPN "
            f"{label}-and-{official.get('distance')} "
            f"({sentence!r})"
        )
    return issues


def _on_player_side(row_team: str, player_team: str) -> bool:
    row = (row_team or "").upper()
    mine = (player_team or "").upper()
    if not mine:
        return True
    if mine == "KC":
        return row in {"", "KC"}
    return row not in {"KC"}


def _receiving_yards_by_last(
    recap: dict | None, player_team: str = ""
) -> dict[str, int]:
    def _recv(row: dict):
        if not _on_player_side(str(row.get("team") or ""), player_team):
            return None
        value = row.get("receivingYards")
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    yards = _index_player_values((recap or {}).get("touches") or [], _recv)
    if yards:
        return yards
    play_rows = []
    for play in _plays(recap):
        if (play.get("kind") or "") != "completion":
            continue
        if "no play" in (play.get("text") or "").lower():
            continue
        if not _on_player_side(str(play.get("team") or ""), player_team):
            continue
        value = play.get("yards")
        target = play.get("target") or ""
        if not target or value in (None, ""):
            continue
        try:
            play_rows.append({"player": target, "yards": int(value)})
        except (TypeError, ValueError):
            continue
    summed: dict[str, int] = {}
    for row in play_rows:
        key = _player_full_key(row["player"])
        if not key:
            continue
        summed[key] = summed.get(key, 0) + row["yards"]
    as_rows = [{"player": name, "yards": value} for name, value in summed.items()]
    return _index_player_values(as_rows, lambda item: item.get("yards"))


def _stat_rows_for_lead(
    recap: dict | None, stat: str, player_team: str = ""
) -> dict[str, int]:
    if stat == "receiving_yards":
        return _receiving_yards_by_last(recap, player_team)
    field = {
        "catches": "catches",
        "touches": "touches",
        "rushes": "rushes",
    }.get(stat)
    if not field:
        return {}

    def _field(row: dict):
        if not _on_player_side(str(row.get("team") or ""), player_team):
            return None
        value = row.get(field)
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    return _index_player_values((recap or {}).get("touches") or [], _field)


def _lead_stats_from_rest(group: str, rest: str) -> list[str]:
    low = f"{group} {rest}".lower()
    stats: list[str] = []
    if re.search(r"\b(?:catch|catches|receptions?)\b", low):
        stats.append("catches")
    if re.search(r"\breceiving yards\b", low) or (
        group == "receivers" and re.search(r"\byards\b", low)
    ):
        stats.append("receiving_yards")
    elif re.search(r"\brushing yards\b", low):
        stats.append("rushes")
    if re.search(r"\btouches\b", low):
        stats.append("touches")
    if re.search(r"\b(?:carries|rushes)\b", low):
        stats.append("rushes")
    return stats


def _claimed_lead_values(rest: str) -> dict[str, int]:
    out: dict[str, int] = {}
    catches = re.search(
        rf"\b({_COUNT_NUM})\s+(?:catches|receptions?)\b",
        rest or "",
        re.IGNORECASE,
    )
    if catches:
        value = _parse_count(catches.group(1))
        if value is not None:
            out["catches"] = value
    yards = re.search(
        rf"\b({_COUNT_NUM})\s+(?:receiving\s+)?yards\b",
        rest or "",
        re.IGNORECASE,
    )
    if yards:
        value = _parse_count(yards.group(1))
        if value is not None:
            out["receiving_yards"] = value
    touches = re.search(
        rf"\b({_COUNT_NUM})\s+touches\b",
        rest or "",
        re.IGNORECASE,
    )
    if touches:
        value = _parse_count(touches.group(1))
        if value is not None:
            out["touches"] = value
    rushes = re.search(
        rf"\b({_COUNT_NUM})\s+(?:carries|rushes)\b",
        rest or "",
        re.IGNORECASE,
    )
    if rushes:
        value = _parse_count(rushes.group(1))
        if value is not None:
            out["rushes"] = value
    return out


def _solo_leaders(rows: dict[str, int]) -> list[str]:
    if not rows:
        return []
    full = {name: value for name, value in rows.items() if " " in name}
    pool = full or rows
    top = max(pool.values())
    return [name for name, value in pool.items() if value == top]


def _check_box_leaders(text: str, recap: dict | None) -> list[str]:
    """Solo 'led the receivers/team' fails when the box has a tie."""
    if not text:
        return []
    boxes = [recap or {}]
    prior = (recap or {}).get("prior")
    if isinstance(prior, dict) and prior:
        boxes.append(prior)
    issues: list[str] = []
    seen: set[str] = set()
    for match in _LED_RECEIVERS_OR_TEAM.finditer(text):
        sentence = _sentence_at(text, match.start())
        named = match.group("player") or ""
        player = _player_full_key(named) or _player_last(named)
        rest = match.group("rest") or ""
        stats = _lead_stats_from_rest(match.group("group"), rest)
        claimed_vals = _claimed_lead_values(rest)
        if not player or not stats:
            continue
        found = False
        tied = False
        solo = False
        for box in boxes:
            player_team = ""
            touch_yards: dict[str, int] = {}
            for row in box.get("touches") or []:
                if not isinstance(row, dict):
                    continue
                key = _player_full_key(row.get("player") or "")
                last = _player_last(row.get("player") or "")
                if key == player or last == player:
                    player_team = str(row.get("team") or "")
                value = row.get("receivingYards")
                if key and value not in (None, ""):
                    try:
                        touch_yards[key] = int(value)
                    except (TypeError, ValueError):
                        pass
            for stat in stats:
                rows = _stat_rows_for_lead(box, stat, player_team)
                bound = _lookup_player(rows, named)
                if bound is None:
                    continue
                claimed = claimed_vals.get(stat)
                if claimed is not None and bound != claimed:
                    continue
                if (
                    stat == "receiving_yards"
                    and _lookup_player(touch_yards, named) is None
                    and (claimed is None or bound != claimed)
                ):
                    continue
                found = True
                leaders = _solo_leaders(rows)
                if leaders and bound == rows[leaders[0]]:
                    if len(leaders) == 1:
                        solo = True
                    else:
                        tied = True
        if not found:
            continue
        if solo and not tied:
            continue
        key = sentence.lower()
        if key in seen:
            continue
        seen.add(key)
        issues.append(
            f"led the {match.group('group')} is not a solo box-score lead "
            f"({sentence!r})"
        )
    return issues


def _prediction_market_policy_applies(narrative: dict | None) -> bool:
    stamp = str((narrative or {}).get("generatedAt") or "")
    if not stamp:
        return False
    return stamp[:10] >= _MARKET_CUTOVER


def _check_prediction_markets(narrative: dict | None) -> list[str]:
    """Block Polymarket/Kalshi-style prices after the #269 cutover."""
    if not _prediction_market_policy_applies(narrative):
        return []
    issues: list[str] = []
    text = edition_text(narrative)
    if _has_blocked_market_copy(text):
        for match in _PREDICTION_VENUES.finditer(text):
            issues.append(
                f"prediction-market odds are blocked from editions "
                f"({_sentence_at(text, match.start())!r})"
            )
        for match in _CHAMPIONSHIP_PRICE.finditer(text):
            issues.append(
                f"prediction-market odds are blocked from editions "
                f"({_sentence_at(text, match.start())!r})"
            )
    markets = (narrative or {}).get("markets") or {}
    futures = markets.get("futures") if isinstance(markets, dict) else None
    blob = str(futures or "").lower()
    if any(name in blob for name in _BLOCKED_FUTURES):
        issues.append(
            "prediction-market odds are blocked from editions "
            "('markets.futures')"
        )
    return issues


# Explicit nicknames keyed by roster first name. "Christian" is not a
# nickname for Chris Roland-Wallace.
ROSTER_NICKNAMES = {
    "patrick": frozenset({"pat"}),
    "mike": frozenset({"michael"}),
    "chris": frozenset(),
    "christopher": frozenset({"chris"}),
    "william": frozenset({"will", "bill"}),
    "robert": frozenset({"rob", "bob"}),
    "joshua": frozenset({"josh"}),
    "joseph": frozenset({"joe"}),
    "thomas": frozenset({"tom"}),
    "anthony": frozenset({"tony"}),
    "richard": frozenset({"rick", "rich"}),
    "james": frozenset({"jim", "jimmy", "jack"}),
    "cameron": frozenset({"cam"}),
    "kahlil": frozenset({"khalil"}),
    "khalil": frozenset({"kahlil"}),
    "alexander": frozenset({"alex"}),
    "nicholas": frozenset({"nick"}),
    "benjamin": frozenset({"ben"}),
    "samuel": frozenset({"sam"}),
    "daniel": frozenset({"dan", "danny"}),
    "matthew": frozenset({"matt"}),
    "jonathan": frozenset({"jon", "john"}),
    "john": frozenset({"jon"}),
    "michael": frozenset({"mike"}),
    "charles": frozenset({"chuck", "charlie"}),
    "kenneth": frozenset({"ken"}),
    "edward": frozenset({"ed", "eddie"}),
    "andrew": frozenset({"andy"}),
    "george": frozenset(),
    "mansoor": frozenset(),
    "travis": frozenset(),
}
# Historical / venue / event names that share last names with live players
# or are non-player proper nouns the desk is allowed to keep.
_HISTORICAL_FULL_NAMES = frozenset(
    {
        "len dawson",
        "derrick thomas",
        "tony gonzalez",
        "priest holmes",
        "jamaal charles",
        "joe montana",
        "marcus allen",
        "willie lanier",
        "bobby bell",
        "hank stram",
        "lamar hunt",
        "arrowhead stadium",
        "kansas city chiefs",
        "super bowl",
        "andy reid",
        "steve spagnuolo",
        "matt nagy",
        "brett veach",
        "clark hunt",
        "dave toub",
        "eric bieniemy",
        "tom melvin",
        "joe bleymaier",
    }
)
_PLAYER_ROLE_WORDS = (
    "linebacker",
    "cornerback",
    "corner",
    "safety",
    "quarterback",
    "running back",
    "wide receiver",
    "receiver",
    "tight end",
    "tackle",
    "guard",
    "center",
    "edge",
    "defensive end",
    "defensive tackle",
    "nose tackle",
    "kicker",
    "punter",
    "long snapper",
    "returner",
    "pass rusher",
    "defensive back",
    "nickel",
    "slot",
    "fullback",
    "offensive lineman",
    "defensive lineman",
    "rusher",
    "blitzer",
    "coverage man",
    "cover man",
)
_CHIEFS_ROLE_PLAYER = re.compile(
    r"\b(?:the\s+)?(?:Kansas City|Chiefs|KC)\s+"
    r"(?P<role>"
    + "|".join(re.escape(role) for role in sorted(_PLAYER_ROLE_WORDS, key=len, reverse=True))
    + r")s?\s+"
    r"(?P<name>[A-Z][A-Za-z'.\-]+(?:\s+[A-Z][A-Za-z'.\-]+){0,2})\b"
)
_NFL_TEAM_CUE = re.compile(
    r"\b(?:Patriots|Bengals|Broncos|Raiders|Chargers|Dolphins|Bills|Jets|"
    r"Dolphins|Steelers|Ravens|Browns|Texans|Colts|Jaguars|Titans|"
    r"Chiefs\s+opponent|opponent|opposing|New England|Cincinnati|"
    r"Denver|Las Vegas|Los Angeles|Miami|Buffalo|Pittsburgh|Baltimore|"
    r"Cleveland|Houston|Indianapolis|Jacksonville|Tennessee|Seattle|"
    r"Seahawks|49ers|Niners|Rams|Cardinals|Packers|Vikings|Bears|Lions|"
    r"Cowboys|Giants|Eagles|Commanders|Saints|Falcons|Panthers|Buccaneers|"
    r"Bucs|Falcons|Cowboys|Eagles)\b",
    re.IGNORECASE,
)
_NFL_OPPONENT_TEAM_SRC = (
    r"Patriots|Bengals|Broncos|Raiders|Chargers|Dolphins|Bills|Jets|"
    r"Steelers|Ravens|Browns|Texans|Colts|Jaguars|Titans|"
    r"New\s+England|Cincinnati|Denver|Las\s+Vegas|Los\s+Angeles|Miami|"
    r"Buffalo|Pittsburgh|Baltimore|Cleveland|Houston|Indianapolis|"
    r"Jacksonville|Tennessee|Seattle|Seahawks|49ers|Niners|Rams|"
    r"Cardinals|Packers|Vikings|Bears|Lions|Cowboys|Giants|Eagles|"
    r"Commanders|Saints|Falcons|Panthers|Buccaneers|Bucs|"
    r"ARI|ATL|BAL|BUF|CAR|CHI|CIN|CLE|DAL|DEN|DET|GB|HOU|IND|JAX|"
    r"JAC|LV|LAC|LAR|MIA|MIN|NE|NO|NYG|NYJ|PHI|PIT|SEA|SF|TB|TEN|"
    r"WAS|WSH"
)
_OPPONENT_ROLE_SRC = (
    "|".join(
        re.escape(role) for role in sorted(_PLAYER_ROLE_WORDS, key=len, reverse=True)
    )
    + r"|QB|RB|WR|TE|OL|DL|LB|DB|CB|FS|SS|LS|OT|OG|DE|DT|NT|ILB|OLB|"
    r"EDGE|FB|KR|PR|NB|PK"
)
_NAME_GAP = r"[ \t]+"
_RECAP_FULL_NAME = re.compile(
    r"\b[A-Z][a-zA-Z']+(?:[ \t]+[A-Z][a-zA-Z'\-]+){1,2}\b"
)
_RECAP_PBP_INITIAL = re.compile(
    r"(?<![A-Za-z])(?:(?P<prefix>KC)-)?\(?(?P<initial>[A-Z])\."
    r"(?P<last>[A-Za-z][A-Za-z'\-]{1,})\)?"
)
_PLAYER_NAME_FIELD_KEYS = frozenset(
    {
        "player",
        "fullName",
        "displayName",
        "name",
        "target",
        "interceptedBy",
        "forcedBy",
        "recoveredBy",
        "tackler",
        "receiver",
        "passer",
        "rusher",
        "kicker",
        "punter",
        "returner",
    }
)


def _roster_rows(roster) -> list[dict]:
    if not isinstance(roster, list):
        return []
    return [row for row in roster if isinstance(row, dict) and row.get("fullName")]


def _resolve_roster(narrative: dict | None, recap: dict | None, roster) -> list[dict]:
    if roster:
        return _roster_rows(roster)
    recap = recap or {}
    payload = narrative or {}
    for candidate in (
        recap.get("kcRoster"),
        payload.get("kcRoster"),
        recap.get("roster"),
        payload.get("roster"),
    ):
        rows = _roster_rows(candidate)
        if rows:
            return rows
    return []


def _unique_last_index(rows: list[dict]) -> dict[str, dict]:
    buckets: dict[str, list[dict]] = {}
    for row in rows:
        _first, last = collect.split_player_full_name(row.get("fullName") or "")
        if not last:
            continue
        buckets.setdefault(last.lower(), []).append(row)
    return {key: vals[0] for key, vals in buckets.items() if len(vals) == 1}


def _strip_apostrophe_prefix(token: str) -> str:
    """L'Jarius -> Jarius. Leading ``X'`` given-name particles are optional."""
    text = (token or "").strip()
    if len(text) >= 3 and text[1] == "'" and text[0].isalpha() and text[2].isalpha():
        return text[2:]
    return text


def _allowed_first_names(row: dict) -> set[str]:
    first, _last = collect.split_player_full_name(row.get("fullName") or "")
    allowed = {first.lower()} if first else set()
    if first:
        allowed.update(ROSTER_NICKNAMES.get(first.lower()) or ())
        # Multi-word given names ("R Mason"): last token is also allowed.
        tokens = first.split()
        if len(tokens) > 1:
            allowed.add(tokens[-1].lower())
            if tokens[0].endswith("."):
                allowed.add(tokens[0].rstrip(".").lower())
        stripped = _strip_apostrophe_prefix(first)
        if stripped != first:
            allowed.add(stripped.lower())
            allowed.update(ROSTER_NICKNAMES.get(stripped.lower()) or ())
    return {token for token in allowed if token}


def _matches_kc_player(first: str, last: str, rows: list[dict]) -> bool:
    """True when (first/initial, last) is a Chiefs rostered person."""
    last_l = (last or "").strip().lower()
    if not last_l:
        return False
    for row in rows:
        _rf, roster_last = collect.split_player_full_name(row.get("fullName") or "")
        if roster_last.lower() != last_l:
            continue
        if _first_matches_roster(first, row):
            return True
    return False


def _first_matches_roster(first: str, row: dict) -> bool:
    token = (first or "").strip().rstrip(".")
    if not token:
        return False
    allowed = _allowed_first_names(row)
    roster_first, _last = collect.split_player_full_name(row.get("fullName") or "")
    token_l = token.lower()
    token_stripped = _strip_apostrophe_prefix(token).lower()
    if len(token) == 1:
        return bool(roster_first) and token_l == roster_first[0].lower()
    if token_l in allowed or token_stripped in allowed:
        return True
    roster_stripped = _strip_apostrophe_prefix(roster_first).lower()
    return bool(roster_stripped) and token_l == roster_stripped


# Closed-class / sentence-start words that are not given names. "With Mahomes"
# and "But Kelce" are last-name-only mentions, not "With"/"But" as first names.
_NON_GIVEN_NAME_WORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "but",
        "or",
        "nor",
        "so",
        "yet",
        "for",
        "with",
        "without",
        "after",
        "before",
        "when",
        "while",
        "if",
        "as",
        "then",
        "than",
        "that",
        "this",
        "these",
        "those",
        "there",
        "here",
        "now",
        "still",
        "also",
        "even",
        "once",
        "though",
        "although",
        "because",
        "until",
        "unless",
        "since",
        "during",
        "from",
        "into",
        "over",
        "under",
        "about",
        "like",
        "just",
        "only",
        "not",
        "no",
        "all",
        "both",
        "each",
        "every",
        "our",
        "their",
        "his",
        "her",
        "its",
        "my",
        "your",
        "we",
        "they",
        "he",
        "she",
        "it",
        "to",
        "of",
        "in",
        "on",
        "at",
        "by",
        "up",
        "out",
        "off",
        "will",
        "would",
        "can",
        "could",
        "should",
        "shall",
        "may",
        "might",
        "must",
        "do",
        "does",
        "did",
        "have",
        "has",
        "had",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "what",
        "which",
        "who",
        "whom",
        "whose",
        "where",
        "why",
        "how",
        "next",
        "last",
        "ask",
        "let",
        "kc",
        "chiefs",
        # Imperatives / common verbs / nouns / adjectives / titles that
        # capitalize at a sentence or card start before a roster last name.
        "give",
        "sell",
        "feature",
        "use",
        "keep",
        "boot",
        "put",
        "make",
        "take",
        "run",
        "pass",
        "throw",
        "cover",
        "track",
        "move",
        "play",
        "start",
        "sit",
        "bench",
        "cut",
        "sign",
        "draft",
        "trade",
        "feed",
        "find",
        "force",
        "attack",
        "target",
        "protect",
        "limit",
        "stop",
        "hold",
        "check",
        "watch",
        "trust",
        "test",
        "tell",
        "show",
        "see",
        "look",
        "go",
        "come",
        "stay",
        "leave",
        "win",
        "lose",
        "beat",
        "build",
        "fix",
        "add",
        "drop",
        "turn",
        "bring",
        "send",
        "pull",
        "push",
        "set",
        "call",
        "pick",
        "read",
        "break",
        "hit",
        "rush",
        "blitz",
        "pressure",
        "contain",
        "shadow",
        "double",
        "bracket",
        "chip",
        "block",
        "free",
        "help",
        "save",
        "need",
        "want",
        "expect",
        "remember",
        "note",
        "notice",
        "focus",
        "shift",
        "lean",
        "ride",
        "count",
        "back",
        "match",
        "mirror",
        "challenge",
        "deny",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "january",
        "february",
        "march",
        "april",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "offense",
        "defense",
        "secondary",
        "nickel",
        "dime",
        "slot",
        "special",
        "coverage",
        "front",
        "unit",
        "line",
        "edge",
        "personnel",
        "formation",
        "package",
        "scheme",
        "motion",
        "route",
        "concept",
        "drive",
        "series",
        "down",
        "quarter",
        "half",
        "game",
        "week",
        "season",
        "camp",
        "practice",
        "film",
        "tape",
        "card",
        "snap",
        "corner",
        "safety",
        "linebacker",
        "quarterback",
        "receiver",
        "tight",
        "tackle",
        "guard",
        "center",
        "kicker",
        "punter",
        "returner",
        "rusher",
        "blitzer",
        "coach",
        "coordinator",
        "owner",
        "scout",
        "team",
        "club",
        "kansas",
        "script",
        "three",
        "two",
        "one",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "moving",
        "treat",
        "name",
        "indoor",
        "replace",
        "protecting",
        "cap",
        "credit",
        "selling",
        "hand",
        "mesh",
        "rub",
        "dl",
        "ol",
        "lb",
        "db",
        "wr",
        "te",
        "qb",
        "rb",
        "st",
        "oc",
        "dc",
        "gm",
        "giving",
        "reassign",
        "walk",
        "clean",
        "tease",
        "pairing",
        "deploy",
        "beside",
        "introduce",
        "manage",
        "detail",
        "keeping",
        "behind",
        "honor",
        "managed",
        "sitting",
        "booting",
        "get",
        "getting",
        "establish",
        "unrestricted",
        "city",
        "rotate",
        "birthday",
        "abandoning",
        "explain",
        "mix",
        "manufacture",
        "ramp",
        "install",
        "redistribute",
        "rally",
        "carry",
        "cross",
        "define",
        "whether",
        "decide",
        "hunt",
        "replace",
        "later",
        "earlier",
        "twice",
        "again",
        "instead",
        "meanwhile",
        "however",
        "otherwise",
        "therefore",
        "finally",
        "soon",
        "first",
        "second",
        "third",
        "fourth",
    }
)


def _is_closed_class_first(first: str) -> bool:
    token = (first or "").strip().rstrip(".")
    if not token or len(token) == 1:
        return False
    # "Reid's Walker" / "Spagnuolo's Delane": possessive, not a given name.
    # Apostrophe-prefixed names (L'Jarius) have the quote as the second char.
    if token.endswith("'s") and not (len(token) >= 3 and token[1] == "'"):
        return True
    return token.lower() in _NON_GIVEN_NAME_WORDS


def _is_historical_or_staff(first: str, last: str) -> bool:
    full = f"{(first or '').rstrip('.')} {last}".strip().lower()
    if full in _HISTORICAL_FULL_NAMES:
        return True
    staff = {
        (config.TEAM.get("head_coach") or "").lower(),
        (config.TEAM.get("offensive_coordinator") or "").lower(),
        (config.TEAM.get("defensive_coordinator") or "").lower(),
    }
    return full in staff


def _sentence_has_opponent_cue(sentence: str) -> bool:
    return bool(_NFL_TEAM_CUE.search(sentence or "")) and not re.search(
        r"\b(?:Kansas City|Chiefs|KC)\b", sentence or "", re.IGNORECASE
    )


def _roster_scan_units(text: str, narrative: dict | None) -> list[str]:
    """Scan one narrative field / line at a time. Never join across newlines."""
    fields = _edition_fields(narrative) if narrative else []
    if not fields:
        fields = [text] if text else []
    units: list[str] = []
    for field in fields:
        for line in str(field).splitlines():
            stripped = line.strip()
            if stripped:
                units.append(stripped)
    return units


def _person_keys(first: str, last: str) -> set[str]:
    token = (first or "").strip().rstrip(".")
    last_l = (last or "").strip().lower()
    if not token or not last_l:
        return set()
    keys = {
        f"{token.lower()} {last_l}",
        f"{_strip_apostrophe_prefix(token).lower()} {last_l}",
    }
    if token:
        keys.add(f"{token[0].lower()} {last_l}")
    return {key for key in keys if key}


def _is_direct_opponent_attribution(first: str, last: str, unit: str) -> bool:
    """Exempt only when this exact person is tagged as the other club's.

    Team mention elsewhere in the sentence is not enough (F2).
    """
    if not first or not last or not unit:
        return False
    name = rf"{re.escape(first)}{_NAME_GAP}{re.escape(last)}"
    team = rf"(?:{_NFL_OPPONENT_TEAM_SRC})"
    role = rf"(?:{_OPPONENT_ROLE_SRC})"
    titled = re.compile(
        rf"\b{team}(?:\s+{role}){{0,3}}{_NAME_GAP}{name}\b",
        re.IGNORECASE,
    )
    possessive = re.compile(
        rf"\b{team}'s?{_NAME_GAP}{name}\b",
        re.IGNORECASE,
    )
    paren = re.compile(
        rf"\b{name}[ \t]*\(\s*{team}\s*\)",
        re.IGNORECASE,
    )
    return bool(
        titled.search(unit) or possessive.search(unit) or paren.search(unit)
    )


def _opponent_person_keys(recap: dict | None, kc_rows: list[dict]) -> set[str]:
    """Known non-KC people from recap/box/scoring/PBP/wire/injury context."""
    kc_full = {
        (row.get("fullName") or "").strip().lower()
        for row in kc_rows
        if row.get("fullName")
    }
    kc_initial_last: set[tuple[str, str]] = set()
    for row in kc_rows:
        first, last = collect.split_player_full_name(row.get("fullName") or "")
        if first and last:
            kc_initial_last.add((first[0].lower(), last.lower()))
    keys: set[str] = set()

    def _add_full(raw: str) -> None:
        full = " ".join((raw or "").split())
        if not full or full.lower() in kc_full:
            return
        first, last = collect.split_player_full_name(full)
        if not first or not last:
            return
        if _is_closed_class_first(first):
            return
        keys.update(_person_keys(first, last))

    def _add_pbp_initial(prefix: str, initial: str, last: str) -> None:
        if (prefix or "") == "KC":
            return
        init = (initial or "").strip()
        last_l = (last or "").strip().lower()
        if not init or not last_l:
            return
        if (init[0].lower(), last_l) in kc_initial_last:
            return
        keys.add(f"{init[0].lower()} {last_l}")

    def _walk(value) -> None:
        if isinstance(value, str):
            for match in _RECAP_FULL_NAME.finditer(value):
                _add_full(match.group(0))
            for match in _RECAP_PBP_INITIAL.finditer(value):
                _add_pbp_initial(
                    match.group("prefix") or "",
                    match.group("initial") or "",
                    match.group("last") or "",
                )
            return
        if isinstance(value, list):
            for item in value:
                _walk(item)
            return
        if not isinstance(value, dict):
            return
        team = str(value.get("team") or value.get("teamAbbr") or "").strip().upper()
        if team not in {"KC", "KAN"}:
            for field in _PLAYER_NAME_FIELD_KEYS:
                raw = value.get(field)
                if not isinstance(raw, str):
                    continue
                if " " in raw.strip():
                    _add_full(raw)
                else:
                    for match in _RECAP_PBP_INITIAL.finditer(raw):
                        _add_pbp_initial(
                            match.group("prefix") or "",
                            match.group("initial") or "",
                            match.group("last") or "",
                        )
        for nested in value.values():
            _walk(nested)

    _walk(recap or {})
    for name in collect.opponent_box_full_names(recap):
        _add_full(name)
    return keys


def _roster_full_lookup(rows: list[dict]) -> dict[str, dict]:
    out = {}
    for row in rows:
        full = (row.get("fullName") or "").strip().lower()
        if full:
            out[full] = row
    return out


def _check_roster_identity(
    text: str,
    narrative: dict | None,
    recap: dict | None,
    roster=None,
) -> list[str]:
    """Flag wrong first names / unrostered Chiefs-attributed players.

    Gate-only: never rewrites copy. Empty/absent roster skips with no flags.
    """
    rows = _resolve_roster(narrative, recap, roster)
    if not rows:
        return []
    blob = text or edition_text(narrative)
    if not blob.strip():
        return []
    units = _roster_scan_units(blob, narrative)
    if not units:
        return []
    issues: list[str] = []
    unique_last = _unique_last_index(rows)
    full_lookup = _roster_full_lookup(rows)
    opp_rows = [
        {"fullName": name}
        for name in collect.opponent_box_full_names(recap)
        if name and " " in name.strip()
    ]
    unique_opp = _unique_last_index(opp_rows)
    opp_keys = _opponent_person_keys(recap, rows)

    last_names_by_len = sorted(unique_last.keys(), key=len, reverse=True)
    for last in last_names_by_len:
        row = unique_last[last]
        roster_last = collect.split_player_full_name(row.get("fullName") or "")[1]
        if not roster_last:
            continue
        pattern = re.compile(
            rf"\b(?P<first>[A-Z][a-zA-Z']+|[A-Z]\.){_NAME_GAP}{re.escape(roster_last)}\b"
        )
        for unit in units:
            for match in pattern.finditer(unit):
                first = match.group("first")
                if _is_closed_class_first(first):
                    continue
                if _is_historical_or_staff(first, roster_last):
                    continue
                if (row.get("fullName") or "").strip().lower() == (
                    f"{first.rstrip('.')} {roster_last}"
                ).strip().lower():
                    continue
                if _first_matches_roster(first, row):
                    continue
                if _person_keys(first, roster_last) & opp_keys:
                    continue
                if _is_direct_opponent_attribution(first, roster_last, unit):
                    continue
                kind = "initial" if len(first.rstrip(".")) == 1 else "first name"
                issues.append(
                    f"roster identity {kind} disagrees with {row.get('fullName')} "
                    f"({match.group(0)!r})"
                )

    for unit in units:
        for match in _CHIEFS_ROLE_PLAYER.finditer(unit):
            name = (match.group("name") or "").strip()
            if not name:
                continue
            if name.lower() in _HISTORICAL_FULL_NAMES:
                continue
            if name.lower() in full_lookup:
                continue
            first, last = collect.split_player_full_name(name)
            if last.lower() in unique_last and _first_matches_roster(
                first, unique_last[last.lower()]
            ):
                continue
            if not first:
                continue
            issues.append(
                f"roster identity unrostered Chiefs player ({match.group(0)!r})"
            )

    for last, opp_row in unique_opp.items():
        if last in unique_last:
            continue
        roster_last = collect.split_player_full_name(opp_row.get("fullName") or "")[1]
        if not roster_last:
            continue
        pattern = re.compile(
            rf"\b(?P<first>[A-Z][a-zA-Z']+|[A-Z]\.){_NAME_GAP}{re.escape(roster_last)}\b"
        )
        for unit in units:
            for match in pattern.finditer(unit):
                first = match.group("first")
                if _is_closed_class_first(first):
                    continue
                if _matches_kc_player(first, roster_last, rows):
                    continue
                if _first_matches_roster(first, opp_row):
                    continue
                if _is_historical_or_staff(first, roster_last):
                    continue
                if _is_direct_opponent_attribution(first, roster_last, unit):
                    continue
                issues.append(
                    f"roster identity opponent first name disagrees with "
                    f"{opp_row.get('fullName')} ({match.group(0)!r})"
                )
    return issues


def check_review(
    narrative: dict | None,
    last_game: dict | None,
    recap: dict | None,
    *,
    schedule=None,
    copy_gates: bool = False,
    changed: bool | None = None,
    roster=None,
) -> list[str]:
    """Return human-readable violations, or an empty list when the edition is clean.

    Scans every generated section (review, story, currentState, gamePlan,
    xsandos, matchups, strategies, …). If the recap is empty, only
    final-score contexts are checked against ``lastGame`` scores.
    Completions (3-of-7), records (6-11, 3-0), and similar non-score
    numbers are ignored unless ``copy_gates`` is on — then the top-level
    record must match the slate, in-season copy cannot say August /
    preseason / 2025-as-current, offline editions must clear the word
    floor, and heavy duplicated paragraphs fail.
    """
    issues: list[str] = []
    if last_game and phase_mod.is_final(last_game):
        text = edition_text(narrative)
        if not text.strip():
            text = review_text(narrative)
        if text.strip():
            recap = recap or {}
            issues.extend(_check_scores(text, last_game, recap, schedule))
            issues.extend(_check_win_margin(text, last_game, recap, schedule))
            issues.extend(_check_halftime_scores(text, last_game, recap, schedule))
            issues.extend(
                _check_window_scoring_counts(text, last_game, recap, schedule)
            )
            issues.extend(_check_part_of_day(text, last_game, recap))
            issues.extend(_check_echoed_instructions(text))
            issues.extend(
                _check_fact_checker_notes(text, narrative, changed=changed)
            )
            issues.extend(_check_record_phrasing(text))
            if recap.get("scoringPlays") or recap.get("leaders") or recap.get("kc") or recap.get("plays"):
                issues.extend(_check_td_yards(text, recap, last_game, schedule))
                issues.extend(_check_entire_score_claim(text, last_game, recap))
                issues.extend(_check_fg_claims(text, recap, last_game))
                issues.extend(_check_stat_lines(text, recap, last_game))
                issues.extend(_check_first_lead(text, recap, last_game))
                issues.extend(_check_play_sequence(text, recap))
                issues.extend(_check_score_progression(text, recap, last_game))
                issues.extend(_check_turnover_credit(text, recap))
                issues.extend(
                    _check_absolute_claims(
                        prose_text(narrative), recap, last_game, schedule
                    )
                )
                issues.extend(_check_team_yards(text, recap, last_game, schedule))
                issues.extend(_check_garbled_initials(text, recap))
                issues.extend(_check_scheme_claims(text, recap))
                issues.extend(_check_box_clocks(text, recap, last_game, schedule))
                issues.extend(_check_unknown_was_box(text, last_game, recap, schedule))
                issues.extend(_check_drive_counts(text, recap, last_game, schedule))
                issues.extend(_check_touch_counts(text, recap))
                issues.extend(_check_attempt_counts(text, recap, last_game))
                issues.extend(_check_sack_counts(text, recap))
                issues.extend(_check_qb_hit_counts(text, recap))
                issues.extend(_check_penalty_attribution(text, recap))
                issues.extend(_check_same_look_snaps(text, recap))
                issues.extend(_check_first_minutes(text, recap))
                issues.extend(_check_opening_drive(text, recap))
                issues.extend(_check_eligible_on_score(text, recap))
                issues.extend(_check_int_clocks(text, recap))
                issues.extend(_check_pass_touchdowns(text, recap))
                issues.extend(
                    _check_unknown_scorer(narrative, recap, changed=changed)
                )
                for field in _edition_fields(narrative):
                    issues.extend(_check_down_and_distance(field, recap))
                    issues.extend(_check_scramble_counts(field, recap))
                issues.extend(_check_box_leaders(text, recap))
    else:
        issues.extend(
            _check_fact_checker_notes(
                edition_text(narrative), narrative, changed=changed
            )
        )
    issues.extend(_check_prediction_markets(narrative))
    issues.extend(_check_offseason_slate(narrative, schedule))
    issues.extend(_check_playoff_next_unknown(narrative, schedule))
    issues.extend(known_errors.check_payload(narrative, recap or {}))
    issues.extend(
        _check_roster_identity(
            edition_text(narrative),
            narrative,
            recap,
            roster=roster,
        )
    )
    if copy_gates:
        issues.extend(check_copy_gates(narrative, schedule))
    # Dedup while keeping order.
    out = []
    seen = set()
    for item in issues:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _retry_stat_table(recap: dict | None) -> str:
    recap = recap or {}
    kc = recap.get("kc") or {}
    opp = recap.get("opp") or {}
    prior = recap.get("prior") or {}
    lines = [
        "PER-GAME STAT TABLE (do not blend last-game and prior-game numbers):",
        "  LAST vs "
        + (recap.get("oppAbbr") or "OPP")
        + f": KC rush={kc.get('rushingYards') or '—'} pass={kc.get('netPassingYards') or '—'} "
        f"total={kc.get('totalYards') or '—'} firstDowns={kc.get('firstDowns') or '—'} "
        f"thirdDown={kc.get('thirdDownEff') or '—'} poss={kc.get('possessionTime') or '—'} "
        f"drives={kc.get('totalDrives') or '—'}; "
        f"OPP rush={opp.get('rushingYards') or '—'} poss={opp.get('possessionTime') or '—'} "
        f"drives={opp.get('totalDrives') or '—'}.",
    ]
    if prior.get("kc"):
        pk = prior["kc"]
        po = prior.get("opp") or {}
        lines.append(
            "  PRIOR vs "
            + (prior.get("oppAbbr") or "prior")
            + f": KC rush={pk.get('rushingYards') or '—'} pass={pk.get('netPassingYards') or '—'} "
            f"total={pk.get('totalYards') or '—'} firstDowns={pk.get('firstDowns') or '—'} "
            f"thirdDown={pk.get('thirdDownEff') or '—'} poss={pk.get('possessionTime') or '—'} "
            f"drives={pk.get('totalDrives') or '—'}; "
            f"OPP poss={po.get('possessionTime') or '—'} "
            f"drives={po.get('totalDrives') or '—'}."
        )
    return "\n".join(lines)


def retry_instruction(
    violations: list[str],
    recap: dict | None = None,
    roster: list | None = None,
) -> str:
    bullets = "\n".join(f"- {v}" for v in violations)
    roster_rows = _roster_rows(roster) or _roster_rows((recap or {}).get("kcRoster"))
    full_names = ", ".join(
        row["fullName"] for row in roster_rows if row.get("fullName")
    )
    name_rule = (
        "On first mention use the exact KC roster full names"
        + (f" ({full_names})" if full_names else "")
        + "."
    )
    desk = ", ".join(RETRY_DESK_SECTIONS)
    return (
        "FACT CHECK RETRY: the generated edition disagrees with the ESPN box "
        "and scoring plays we supplied. Each bullet is a specific rejection "
        "you must fix before rewriting — do not repeat the flagged wording:\n"
        f"{bullets}\n"
        f"{_retry_stat_table(recap)}\n"
        "LENGTH TARGET: 4,200–4,800 prose words before drops, comfortably "
        "above the 3,900-word publish floor. Required desk sections: "
        f"{desk}. "
        "Rewrite every section (lastGameReview, storyline, currentState, "
        "gamePlan, xsandos, matchups, strategies) so every final score, "
        "in-game score, player stat line, TD/FG yardage, and FG/TD count "
        "matches those ESPN facts by team. Credit the kicking team. Do not "
        "call a morning/midday/afternoon kickoff a night unless you are "
        "writing about a prior night game by name. Credit only the "
        "player ESPN lists as forcing or recovering a fumble. Team rushing "
        "is 88 in Miami, not 18. "
        f"{name_rule} "
        "Do not write only/first/never/lone play claims the play-by-play "
        "cannot support. A score 'after' or 'following' a play must bind "
        "to the play that clause actually names. Possession clocks stay "
        "with the team on that box line — do not give the opponent TOP "
        "to Kansas City or mix last-game and prior-game clocks. "
        "If a bullet is a leaked fact-checker note or echoed instruction, "
        "omit that aside from published fields (editorNotes only) and "
        "state only the tape. Do not paraphrase the rejection into the copy."
    )


def sentence_repair_instruction(violations: list[str]) -> str:
    bullets = "\n".join(f"- {v}" for v in violations)
    return (
        "SENTENCE REPAIR: do not rewrite the edition. Replace only the "
        "sentences that triggered these violations. Drop a sentence if you "
        "cannot make it agree with the ESPN scoring table.\n"
        f"{bullets}"
    )


def violation_snippets(violations: list[str]) -> list[str]:
    """Quoted match text from a violation, e.g. 'lost 18-19'.

    Scheme leftovers used to ship with no quotes, so the drop pass could
    not find 'between the tackles' / 'zone blitz'. Parenthetical quotes
    from check_review come first. ASCII possessives like Miami's used to
    swallow ('34:21') and leave the clock sentence in the edition.
    """
    out: list[str] = []
    seen: set[str] = set()

    def _add(snippet: str) -> None:
        token = (snippet or "").strip()
        if not token or token in seen:
            return
        # Miami's clock ('34:21') → leftover 's clock, not KC ('
        if token.startswith("s ") or token.endswith("("):
            return
        token = token.replace("\\n", "\n")
        seen.add(token)
        out.append(token)
        if "\n" in token:
            _add(token.split("\n")[-1])
        # left.strip()+after used to emit 'nobodyafter' (run 37030574826).
        unglued = re.sub(
            r"(?<=[A-Za-z])(?=(?:after|following)\b)",
            " ",
            token,
            flags=re.I,
        )
        if unglued != token:
            _add(unglued)

    for item in violations or []:
        # official ['25:39', '34:21'] is the allowed set, not the claim.
        cleaned = re.sub(r";\s*official\s*\[[^\]]*\]", "", item or "")
        for hit in re.findall(r"\('([^']+)'\)", cleaned):
            _add(hit)
        for hit in re.findall(r"'([^']+)'", cleaned):
            _add(hit)
        for hit in re.findall(r'"([^"]+)"', cleaned):
            _add(hit)
        claimed = re.match(r"possession (\d{1,2}:\d{2})\b", cleaned, re.I)
        if claimed:
            clock = claimed.group(1)
            # A sentence-length quote already identifies the offending
            # line. Do not also add the bare clock — that used to drop
            # every correct 34:21 attribution in the edition.
            if not any(clock in token and token != clock for token in out):
                _add(clock)
    return out


def _split_sentences(text: str) -> list[str]:
    """Split on sentence punctuation, but keep initials like 'J. Rodriguez'."""
    chunks = []
    for block in re.split(r"\n+", (text or "").strip()):
        protected = re.sub(r"\b([A-Z])\.\s+", r"\1.<INI> ", block.strip())
        parts = re.split(r"(?<=[.!?])\s+", protected)
        chunks.extend(p.replace(".<INI> ", ". ") for p in parts if p.strip())
    return chunks


def analysis_sentences(narrative: dict | None) -> list[str]:
    review = (narrative or {}).get("lastGameReview") or {}
    out: list[str] = []
    for para in review.get("analysis") or []:
        if isinstance(para, dict):
            out.extend(_split_sentences(str(para.get("body") or "")))
        elif para:
            out.extend(_split_sentences(str(para)))
    return [s for s in out if s]


def _review_prose(narrative: dict | None) -> str:
    review = (narrative or {}).get("lastGameReview") or {}
    parts = [
        review.get("lede") or "",
    ]
    for para in review.get("analysis") or []:
        parts.append(para.get("body") if isinstance(para, dict) else str(para or ""))
    for key in ("whatWorked", "whatDidnt"):
        for item in review.get(key) or []:
            parts.append(str(item or ""))
    return "\n".join(p for p in parts if p)


def _orphan_issue(sentence: str) -> str | None:
    words = sentence.split()
    if not words:
        return None
    if re.search(r"\bcomplementary football\b", sentence, re.I):
        return None
    if re.search(r"\bas noted\b", sentence, re.I):
        return f"dangling as-noted after repair ({sentence!r})"
    if _ORPHAN_OPENER.match(sentence):
        opener_tokens = _finite_tokens(sentence)
        short_negated = len(words) <= 4 and any(
            _FINITE_NEGATED.fullmatch(tok.lower()) for tok, _paren in opener_tokens
        )
        if not short_negated:
            return f"orphan opener after repair ({sentence!r})"
    if _DANGLING_NAME.match(sentence):
        return f"dangling name after repair ({sentence!r})"
    if len(words) <= 4 and not _has_finite_verb(sentence):
        return f"fragment after repair ({sentence!r})"
    return None


def _is_repair_orphan(sentence: str) -> bool:
    """True when a leftover sentence cannot stand after its antecedent dropped."""
    return _orphan_issue(sentence) is not None


def _live_heading_sentences(value) -> set[str]:
    """Headings that still have body copy — not salvage fragments."""
    out: set[str] = set()
    if isinstance(value, dict):
        head = _card_heading(value)
        if head and _card_body_sentences(value):
            out.add(head)
        for item in value.values():
            out.update(_live_heading_sentences(item))
    elif isinstance(value, list):
        for item in value:
            out.update(_live_heading_sentences(item))
    return out


def _correction_antecedents(corrections: list[str] | None) -> list[str]:
    """R4: only a DROPPED claim (new is None) orphans dependents.

    A claim fixed in place (`old → new`) keeps its antecedent, so following
    It/He/As noted copy still ships (R1).
    """
    out: list[str] = []
    for log in corrections or []:
        old, new = correction_old_and_new(str(log))
        if not old or new is not None:
            continue
        out.extend(sent.strip() for sent in _split_sentences(old) if sent.strip())
    return out


# Non-prose leaves that must not be treated as orphan followers. Exact
# (nearest enclosing dict key, leaf key) pairs; list indices are
# transparent. Matching is case-sensitive with no normalization.
# xsandos[].labels is skipped as a subtree, not via this set.
_ORPHAN_SKIP_PAIRS = frozenset(
    {
        ("xsandos", "concept"),
        ("xsandos", "side"),
        ("xsandos", "diagram"),
        ("playmakers", "name"),
        ("playmakers", "role"),
        ("pressConferences", "url"),
        ("pressConferences", "speaker"),
        ("pressConferences", "videoId"),
        ("pressConferences", "channel"),
        ("pressConferences", "date"),
        ("pressConferences", "dateLabel"),
        ("nextGame", "id"),
        ("lockerRoom", "handle"),
        ("lockerRoom", "statusId"),
        ("lockerRoom", "url"),
        ("lockerRoom", "team"),
        ("injuries", "image"),
        ("injuries", "imageSource"),
        ("injuries", "source"),
        ("injuries", "status"),
        ("injuries", "player"),
        ("lastGameReview", "label"),
        ("lastGameReview", "result"),
        ("lastGameReview", "score"),
        ("runOfShow", "length"),
        ("matchups", "edge"),
        ("spotlight", "tag"),
    }
)


def _orphan_personnel_move_label(
    top_key: str, parent_key: str, key: str, value: str
) -> bool:
    """True for a one-sentence verbless ``personnel[].move`` card label.

    Those labels are not the next prose follower. A multi-sentence ``move``
    field is walked so an in-field fragment (A12) still flags. Opener and
    dangling-name leftovers still count as followers.
    """
    if top_key != "personnel" or parent_key != "personnel" or key != "move":
        return False
    sents = [sent for sent in _split_sentences(value) if sent.strip()]
    if len(sents) != 1:
        return False
    note = _orphan_issue(sents[0])
    return bool(note) and note.startswith("fragment after repair")


def _walk_orphan_followers(
    value,
    parts: list[str],
    *,
    top_key: str,
    parent_key: str,
    in_xsandos_labels: bool = False,
) -> None:
    """Same order as ``_walk_prose``, skipping structured orphan followers.

    Used only by ``check_repair_orphans``. ``new_sents`` still uses the
    full walk. A labels dict is skipped only when it is the ``labels``
    key of an xsandos list item (``top_key == parent_key == "xsandos"``).
    """
    if value is None or isinstance(value, (int, float, bool)):
        return
    if isinstance(value, str):
        if value.strip() and not in_xsandos_labels:
            parts.append(value)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            next_labels = in_xsandos_labels or (
                top_key == "xsandos" and parent_key == "xsandos" and key == "labels"
            )
            if isinstance(item, str):
                if not item.strip():
                    continue
                if next_labels:
                    continue
                if (parent_key, key) in _ORPHAN_SKIP_PAIRS:
                    continue
                if _orphan_personnel_move_label(top_key, parent_key, key, item):
                    continue
                parts.append(item)
                continue
            _walk_orphan_followers(
                item,
                parts,
                top_key=top_key,
                parent_key=key,
                in_xsandos_labels=next_labels,
            )
        return
    if isinstance(value, list):
        for item in value:
            if (
                isinstance(item, str)
                and top_key == "personnel"
                and parent_key == "players"
            ):
                continue
            _walk_orphan_followers(
                item,
                parts,
                top_key=top_key,
                parent_key=parent_key,
                in_xsandos_labels=in_xsandos_labels,
            )


def _orphan_follower_sentences(value, top_key: str) -> list[str]:
    """Sentence walk for orphan-follower lookup. Skips structured leaves."""
    parts: list[str] = []
    _walk_orphan_followers(
        value, parts, top_key=top_key, parent_key=top_key
    )
    out: list[str] = []
    for part in parts:
        out.extend(_split_sentences(part))
    return [s for s in out if s]


def check_repair_orphans(
    narrative: dict | None,
    dropped: list[str],
    before: dict | None = None,
    corrections: list[str] | None = None,
) -> list[str]:
    """Fail leftovers that lost their antecedent in a salvage drop or correction."""
    dropped = [str(row) for row in (dropped or []) if str(row).strip()]
    dropped.extend(_correction_antecedents(corrections))
    if not dropped:
        return []
    dropped_set = {s.strip() for s in dropped if s and s.strip()}
    issues = []
    if before is None:
        for sentence in _split_sentences(_review_prose(narrative)):
            note = _orphan_issue(sentence)
            if note:
                issues.append(note)
        return issues
    for key in _EDITION_KEYS:
        old_sents = _orphan_follower_sentences(before.get(key), key)
        new_sents = {s.strip() for s in _prose_sentences((narrative or {}).get(key))}
        live_heads = _live_heading_sentences((narrative or {}).get(key))
        for i, sent in enumerate(old_sents):
            if sent.strip() not in dropped_set:
                continue
            for nxt in old_sents[i + 1 :]:
                if nxt.strip() not in new_sents:
                    continue
                if nxt.strip() in live_heads:
                    break
                note = _orphan_issue(nxt)
                if note:
                    issues.append(note)
                break
    return issues


def _drop_orphan_text(text: str) -> str:
    sentences = _split_sentences(text)
    if not sentences:
        return text
    kept = [item for item in sentences if not _is_repair_orphan(item)]
    if len(kept) == len(sentences):
        return text
    return " ".join(kept).strip()


def _prose_sentences(value) -> list[str]:
    parts: list[str] = []
    _walk_prose(value, parts)
    out: list[str] = []
    for part in parts:
        out.extend(_split_sentences(part))
    return [s for s in out if s]


def _card_heading(card: dict) -> str:
    for key in _CARD_HEADING_KEYS:
        if key in card:
            return str(card.get(key) or "").strip()
    return ""


def _drop_orphan_text_aware(before: str, after: str) -> str:
    """Drop leftover openers whose previous sentence was salvaged."""
    if not after:
        return after
    old = _split_sentences(before or "")
    new = _split_sentences(after)
    if not old or not new or old == new:
        return after
    dropped = {s.strip() for s in old} - {s.strip() for s in new}
    if not dropped:
        return after
    kept = []
    for sent in new:
        if not _is_repair_orphan(sent):
            kept.append(sent)
            continue
        orig_i = next(
            (j for j, item in enumerate(old) if item.strip() == sent.strip()),
            -1,
        )
        prev_dropped = orig_i > 0 and old[orig_i - 1].strip() in dropped
        next_dropped = (
            orig_i >= 0
            and orig_i + 1 < len(old)
            and old[orig_i + 1].strip() in dropped
        )
        heading_left = next_dropped and _is_heading_leftover(sent)
        if prev_dropped or heading_left:
            continue
        kept.append(sent)
    if len(kept) == len(new):
        return after
    return " ".join(kept).strip()


def _drop_script_leftover(before: str, after: str) -> str:
    """A script line that lost its down-and-distance opener is an orphan."""
    if not after or not before:
        return after
    if _SCRIPT_OPENER.match(before.strip()) and not _SCRIPT_OPENER.match(
        after.strip()
    ):
        return ""
    return after


def _is_heading_leftover(sentence: str) -> bool:
    """True for a short title/heading that cannot stand as leftover copy."""
    words = (sentence or "").split()
    if not words:
        return True
    return len(words) <= 4 and not _has_finite_verb(sentence)


def _card_body_sentences(card: dict) -> list[str]:
    """Prose left on a card after headings (title/topic/unit/segment)."""
    if not isinstance(card, dict):
        return []
    out: list[str] = []
    for key, val in card.items():
        if key in _CARD_HEADING_KEYS:
            continue
        out.extend(_prose_sentences(val))
    return out


def _should_drop_thinned_card(before, after) -> bool:
    """Drop a card only when salvage emptied it to a heading (or no heading).

    A card that still has one correct sentence must stay. Run 37042175518
    dropped ~25 good lines because after_n <= 1 treated the leftover
    body as a thinned card.
    """
    if not isinstance(after, dict):
        return False
    if isinstance(before, dict):
        for key in _CARD_HEADING_KEYS:
            if (
                key in before
                and str(before.get(key) or "").strip()
                and not str(after.get(key) or "").strip()
            ):
                return True
    heading = _card_heading(after)
    if heading and not _card_body_sentences(after):
        return True
    return False


def _prune_salvage_value(before, after):
    """Strip leftover fragments and cards emptied by salvage, in every section."""
    if isinstance(after, list) and isinstance(before, list):
        out = []
        used: set[int] = set()
        for i, item in enumerate(after):
            prev = before[i] if i < len(before) else None
            if isinstance(item, dict):
                head = _card_heading(item)
                if head:
                    for j, cand in enumerate(before):
                        if j in used or not isinstance(cand, dict):
                            continue
                        if _card_heading(cand) == head:
                            prev = cand
                            used.add(j)
                            break
                if prev is not None:
                    item = _prune_salvage_value(prev, item)
                if _should_drop_thinned_card(prev, item):
                    continue
            elif isinstance(item, str):
                if isinstance(prev, str):
                    item = _drop_orphan_text_aware(prev, item)
                    item = _drop_script_leftover(prev, item)
                if not item:
                    continue
            if item not in (None, "", [], {}):
                out.append(item)
        return out
    if isinstance(after, dict) and isinstance(before, dict):
        out = {}
        for key, item in after.items():
            kept = _prune_salvage_value(before.get(key), item)
            if kept not in (None, "", [], {}):
                out[key] = kept
        return out
    if isinstance(after, str) and isinstance(before, str):
        kept = _drop_orphan_text_aware(before, after)
        return _drop_script_leftover(before, kept)
    return after


def _strip_empty_review_cards(review: dict) -> dict:
    """Drop lastGameReview cards whose body was emptied, leaving a heading.

    Do not strip standalone fragments or 'That…' sentences that still
    have no flagged snippet — run 37042175518 dropped 'No invented
    window.' and 'That split is the film…' that way.
    """
    analysis = []
    for para in review.get("analysis") or []:
        if isinstance(para, dict):
            body = str(para.get("body") or "").strip()
            if not body:
                continue
            analysis.append(para)
        elif str(para or "").strip():
            analysis.append(para)
    review["analysis"] = analysis
    takeaways = []
    for item in review.get("takeaways") or []:
        if isinstance(item, dict):
            if not str(item.get("body") or "").strip():
                continue
            takeaways.append(item)
        elif str(item or "").strip():
            takeaways.append(item)
    if "takeaways" in review:
        review["takeaways"] = takeaways
    return review


def drop_repair_orphans(narrative: dict | None) -> dict:
    """Remove review sentences that check_repair_orphans would veto."""
    payload = copy.deepcopy(narrative or {})
    review = payload.get("lastGameReview")
    if isinstance(review, dict):
        payload["lastGameReview"] = _strip_empty_review_cards(review)
    return payload


def _check_garbled_initials(text: str, recap: dict | None) -> list[str]:
    """'L’Sneed' is a broken initial; 'L. Sneed' / 'L'Jarius Sneed' are fine."""
    if not text:
        return []
    last_names = set()
    for play in _plays(recap):
        for field in ("forcedBy", "recoveredBy", "interceptedBy", "target"):
            token = _last_name_token(play.get(field) or "")
            if token:
                last_names.add(token)
    if not last_names:
        return []
    issues = []
    for match in _GARBLED_INITIAL.finditer(text):
        last = match.group(2).lower()
        if last in last_names:
            issues.append(
                f"garbled player initial ({match.group(0)!r}; use "
                f"{match.group(1)}. {match.group(2)} or the full first name)"
            )
    return issues


def _check_scheme_claims(text: str, recap: dict | None) -> list[str]:
    """Unverifiable scheme color must be rewritten, not salvaged later.

    Repair notes and FACT CHECK RETRY echoes are not edition claims — the
    leftover veto on run 36619750276 was the checker re-flagging those
    notes after drop, which could not see them because they had no quotes.
    """
    if not text:
        return []
    issues = []
    rushes = [
        p
        for p in _plays(recap)
        if "end" in ((p.get("direction") or "") + " " + (p.get("text") or "")).lower()
        and "walker" in (p.get("text") or "").lower()
    ]
    if rushes:
        for match in _BETWEEN_TACKLES.finditer(text):
            sentence = _sentence_at(text, match.start())
            if _SCHEME_NOTE.search(sentence):
                continue
            issues.append(
                "Walker also had end runs; do not write that the 70 were "
                f"between the tackles ({match.group(0)!r})"
            )
    int_texts = " ".join(
        (p.get("text") or "")
        for p in _plays(recap)
        if p.get("kind") == "int" or "intercept" in (p.get("text") or "").lower()
    ).lower()
    if "blitz" not in int_texts:
        for match in _ZONE_BLITZ_INT.finditer(text):
            sentence = _sentence_at(text, match.start())
            if _SCHEME_NOTE.search(sentence):
                continue
            # "not by last week's interception" / "not a claim that … INT"
            # is a refusal, not a producing-the-takeaway claim.
            if re.search(r"\bnot\b", match.group(0) or "", re.I):
                continue
            issues.append(
                "play-by-play does not back a zone blitz producing the "
                f"interception ({match.group(0)!r})"
            )
    for match in _SNAP_LATER.finditer(text):
        sentence = _sentence_at(text, match.start())
        if _SCHEME_NOTE.search(sentence):
            continue
        issues.append(
            "snap-count later-claim cannot be verified against the "
            f"play-by-play ({match.group(0)!r})"
        )
    return issues


def _sentence_has_snippet(sentence: str, snip: str) -> bool:
    """True when this sentence contains the quoted violation match.

    Clock snippets such as 34:21 must still drop even when the colon
    sits against punctuation that a word-boundary search can miss.
    """
    if not snip:
        return False
    if re.search(rf"(?<!\w){re.escape(snip)}(?!\w)", sentence, re.I):
        return True
    return bool(_CLOCK_SNIPPET.match(snip) and snip in sentence)


def sentence_fails_review(
    sentence: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
    phase: dict | None = None,
) -> bool:
    """True when this sentence, alone, still disagrees with ESPN.

    Hold-only leaks are not ESPN salvage drops. ``strip_leaked_notes``
    removes them from published copy after salvage so drop-count limits
    stay tied to box-score leftovers.
    """
    text = (sentence or "").strip()
    if not text:
        return False
    probe = {
        "phase": phase or {"type": "regular"},
        "lastGameReview": {
            "lede": text,
            "opponent": (last_game or {}).get("opponent") or "",
            "result": (last_game or {}).get("result") or "W",
            "score": "",
        },
    }
    issues = [
        item
        for item in check_review(probe, last_game, recap, schedule=schedule)
        if not known_errors.is_hold_only_issue(item)
    ]
    if issues:
        return True
    return _in_season_phase(probe) and _stale_preseason_claim(text)


def _salvage_blocks_market(text: str, generated_at: str = "") -> bool:
    """Drop Polymarket copy only on post-#269 editions."""
    if not _has_blocked_market_copy(text):
        return False
    return _prediction_market_policy_applies({"generatedAt": generated_at})


def _cross_field_snippet_tails(snippets: list[str]) -> list[str]:
    """Last line of a quoted join such as ``Butker\\nTwo misses from 58``.

    Archive replay flattens title + body with newlines, so a kicker
    heading plus a yardage line only fails as a join. Isolated
    ``sentence_fails_review`` of the body is clean; salvage must still
    drop that completing line — and only that line.
    """
    tails: list[str] = []
    seen: set[str] = set()
    for snip in snippets or []:
        if "\n" not in (snip or ""):
            continue
        tail = snip.split("\n")[-1].strip()
        if not tail or tail in seen:
            continue
        seen.add(tail)
        tails.append(tail)
    return tails


def _completes_failing_title_join(
    sentence: str,
    snippets: list[str],
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> bool:
    """True when this line is only dirty as the body after a title join.

    A last line of some other multi-line quote must not delete a clean
    neighbor. Re-check title + this sentence the way archive replay
    flattens adjacent fields.
    """
    if recap is None or not sentence:
        return False
    for snip in snippets or []:
        if "\n" not in (snip or ""):
            continue
        parts = [part.strip() for part in snip.split("\n") if part.strip()]
        if len(parts) < 2:
            continue
        tail = parts[-1]
        title = parts[-2]
        if not _sentence_has_snippet(sentence, tail):
            continue
        joined = f"{title}\n{sentence}"
        if sentence_fails_review(joined, last_game, recap, schedule):
            return True
    return False


def _is_flatten_down_distance_line(
    sentence: str,
    snippets: list[str],
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> bool:
    """True when this line is the down-and-distance half of a field flatten.

    Archive replay joins xsandos labels / playmakers / situation / why
    with newlines. Salvage already drops a title+body completing line;
    a prospective SVG/situation caption (``1st-and-10, Jets opening
    drive``) must drop the same way. Isolated scheme talk stays; the
    archive why line is not this path.
    """
    if recap is None or not sentence or not _PLAY_DOWN_DISTANCE.search(sentence):
        return False
    if sentence_fails_review(sentence, last_game, recap, schedule):
        return False
    needle = sentence.strip()
    if not needle:
        return False
    for snip in snippets or []:
        if "\n" not in (snip or ""):
            continue
        lines = [part.strip() for part in snip.split("\n") if part.strip()]
        if needle not in lines and not any(
            _sentence_has_snippet(sentence, part) for part in lines
        ):
            continue
        if sentence_fails_review(snip, last_game, recap, schedule):
            return True
        if _claimed_play_yards(snip) is not None:
            return True
    return False


def joined_edition_hard_issues(
    narrative: dict | None,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> list[str]:
    """Hard leftovers on the flattened title+body edition archive replay uses."""
    return [
        item
        for item in check_review(
            narrative, last_game, recap, schedule=schedule, changed=True
        )
        if not known_errors.is_hold_only_issue(item)
    ]


def _drop_text(
    text: str,
    snippets: list[str],
    last_game: dict | None = None,
    recap: dict | None = None,
    schedule=None,
    generated_at: str = "",
) -> str:
    """Drop only sentences that contain a flagged snippet.

    A one-sentence field used to return '' whenever any snippet was a
    substring of the whole block, which swept in neighbors that did
    not contain the hit (run 37042175518). When a recap is present,
    the snippet must also fail as its own claim — official clocks in
    a 8:42 note must not delete every correct 25:39 sentence.
    Cross-field archive leftovers (title + body joined by a newline)
    drop only the completing line of that failing join, not every
    sentence that shares a later line of some other quote.
    """
    needles = [s for s in snippets if s]
    if not text or not needles:
        return text
    sentences = _split_sentences(text)
    kept = []
    for sent in sentences:
        if _is_flatten_down_distance_line(
            sent, needles, last_game, recap, schedule
        ):
            continue
        if not any(_sentence_has_snippet(sent, snip) for snip in needles):
            kept.append(sent)
            continue
        if _completes_failing_title_join(
            sent, needles, last_game, recap, schedule
        ):
            continue
        if recap is not None and not sentence_fails_review(
            sent, last_game, recap, schedule
        ) and not _salvage_blocks_market(sent, generated_at):
            kept.append(sent)
            continue
    if len(kept) == len(sentences):
        return text
    return " ".join(kept).strip()


def _drop_value(
    value,
    snippets: list[str],
    last_game: dict | None = None,
    recap: dict | None = None,
    schedule=None,
    generated_at: str = "",
):
    if isinstance(value, str):
        return _drop_text(
            value, snippets, last_game, recap, schedule, generated_at
        )
    if isinstance(value, list):
        out = []
        for item in value:
            kept = _drop_value(
                item, snippets, last_game, recap, schedule, generated_at
            )
            if kept in (None, "", [], {}):
                continue
            out.append(kept)
        return out
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in _PROTECTED_KEYS:
                out[key] = item
                continue
            kept = _drop_value(
                item, snippets, last_game, recap, schedule, generated_at
            )
            if kept not in (None, "", [], {}):
                out[key] = kept
            elif key in ("lede", "body", "why", "coaching", "note"):
                out[key] = kept if isinstance(kept, str) else ""
            # Emptied titles (and the Hugo alt="Diagram: " they produce)
            # are omitted, not kept as "".
        return out
    return value


def _drop_inverted_play_order_text(text: str, recap: dict | None) -> str:
    """Drop leftover sentences whose after/following order still fails ESPN."""
    if not text or not recap:
        return text
    issues = _check_play_sequence(text, recap)
    if not issues:
        return text
    snippets = violation_snippets(issues)
    if snippets:
        dropped = _drop_text(text, snippets)
        if dropped != text:
            return dropped
    sentences = _split_sentences(text)
    if len(sentences) <= 1:
        return ""
    kept = [sent for sent in sentences if not _check_play_sequence(sent, recap)]
    return " ".join(kept).strip()


def _drop_inverted_play_order(value, recap: dict | None):
    """Walk every section and remove inverted play-order claims after salvage."""
    if not recap:
        return value
    if isinstance(value, str):
        return _drop_inverted_play_order_text(value, recap)
    if isinstance(value, list):
        out = []
        for item in value:
            kept = _drop_inverted_play_order(item, recap)
            if kept in (None, "", [], {}):
                continue
            out.append(kept)
        return out
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in _PROTECTED_KEYS:
                out[key] = item
                continue
            kept = _drop_inverted_play_order(item, recap)
            if kept not in (None, "", [], {}):
                out[key] = kept
            elif key in ("lede", "body", "why", "coaching", "note"):
                out[key] = kept if isinstance(kept, str) else ""
        return out
    return value


def _cut_in_field_sentence(text: str, index: int) -> str:
    """Remove the period-bounded sentence at index, keeping wrapped newlines in it.

    Newline splitting is the wrong boundary for an in-field wrapped claim.
    """
    start, end = _sentence_span(text, index)
    if end < len(text) and text[end] in ".!?":
        end += 1
    cut = text[:start] + text[end:]
    cut = re.sub(r"[ \t]+\n", "\n", cut)
    cut = re.sub(r"\n[ \t]+", "\n", cut)
    cut = re.sub(r"\n{3,}", "\n\n", cut)
    cut = re.sub(r"[ \t]{2,}", " ", cut)
    cut = re.sub(r"\s+([.!?])", r"\1", cut)
    return cut.strip()


SCORE_PROGRESSION_REPAIR_BUDGET = 8
SCORE_PROGRESSION_BUDGET_EXHAUSTED = (
    "score-progression repair budget exhausted"
)


def _score_progression_remaining(budget_ledger, path: str) -> int:
    """A13: leftover cuts for this path. None ledger = a fresh per-call budget."""
    if budget_ledger is None:
        return SCORE_PROGRESSION_REPAIR_BUDGET
    if path not in budget_ledger:
        budget_ledger[path] = SCORE_PROGRESSION_REPAIR_BUDGET
    return int(budget_ledger[path])


def _consume_score_progression_budget(budget_ledger, path: str) -> None:
    if budget_ledger is None:
        return
    left = budget_ledger.get(path, SCORE_PROGRESSION_REPAIR_BUDGET)
    budget_ledger[path] = max(0, int(left) - 1)


def is_score_progression_budget_exhausted(item) -> bool:
    if isinstance(item, dict):
        item = item.get("issue") or item.get("text") or ""
    return SCORE_PROGRESSION_BUDGET_EXHAUSTED in (item or "")


def score_progression_budget_issue(section: str, claim: str) -> str:
    """HARD leftover naming the field/section and the surviving claim."""
    loc = (section or "field").strip() or "field"
    surviving = claim if claim is not None else ""
    return f"{SCORE_PROGRESSION_BUDGET_EXHAUSTED} ({loc}: {surviving!r})"


def _score_path_join(path: str, key) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]" if path else f"[{key}]"
    key_text = str(key)
    return f"{path}.{key_text}" if path else key_text


def _surviving_invalid_score_claim(
    text: str,
    recap: dict | None,
    last_game: dict | None = None,
) -> str:
    for match, _claim in _iter_clocked_score_after(text or ""):
        sentence = _sentence_at(text, match.start())
        if _check_score_progression(sentence, recap, last_game):
            return sentence
    return (text or "").strip()


def _record_score_progression_exhaustion(
    exhausted,
    *,
    path: str,
    root_key: str,
    claim: str,
) -> None:
    if exhausted is None:
        return
    issue = score_progression_budget_issue(path or root_key or "field", claim)
    for row in exhausted:
        if row.get("issue") == issue:
            return
    exhausted.append(
        {
            "issue": issue,
            "path": path or root_key or "field",
            "root": root_key or (path.split(".", 1)[0] if path else "field"),
            "claim": claim,
        }
    )


def _drop_invalid_score_progression_text(
    text: str,
    recap: dict | None,
    last_game: dict | None = None,
    *,
    exhausted=None,
    path: str = "",
    root_key: str = "",
    budget_ledger=None,
) -> str:
    """Drop complete in-field sentences whose score-after still fails ESPN.

    Salvage that splits on newlines would keep 'A 24-13 lead after the Q3'
    after deleting the wrapped clock line. That orphaned prefix is still
    the same claim and must not publish as clean copy.

    SCORE_PROGRESSION_REPAIR_BUDGET successful cuts is the budget.
    Exhaustion fails closed: the surviving claim stays fully present and
    byte-identical, and the caller records one HARD leftover. A stall
    (progressed=False) on any pass, including pass 1, also fails closed.
    A cut no-op must not loop. A13: a shared budget_ledger carries the
    remaining cuts across salvage stages so the budget does not reset.
    """
    if not text or not recap:
        return text
    current = text
    remaining = _score_progression_remaining(budget_ledger, path)
    if remaining <= 0:
        if _check_score_progression(current, recap, last_game):
            surviving = _surviving_invalid_score_claim(
                current, recap, last_game
            )
            _record_score_progression_exhaustion(
                exhausted, path=path, root_key=root_key, claim=surviving
            )
        return current
    for _ in range(remaining):
        if not _check_score_progression(current, recap, last_game):
            return current
        progressed = False
        stall_claim = ""
        for match, _claim in _iter_clocked_score_after(current):
            sentence = _sentence_at(current, match.start())
            if not _check_score_progression(sentence, recap, last_game):
                continue
            nxt = _cut_in_field_sentence(current, match.start())
            if nxt != current:
                current = nxt
                progressed = True
                _consume_score_progression_budget(budget_ledger, path)
                break
            stall_claim = sentence
            continue
        if not progressed:
            surviving = stall_claim or _surviving_invalid_score_claim(
                current, recap, last_game
            )
            _record_score_progression_exhaustion(
                exhausted, path=path, root_key=root_key, claim=surviving
            )
            return current
    if _check_score_progression(current, recap, last_game):
        surviving = _surviving_invalid_score_claim(current, recap, last_game)
        _record_score_progression_exhaustion(
            exhausted, path=path, root_key=root_key, claim=surviving
        )
    return current


def _drop_invalid_score_progression(
    value,
    recap: dict | None,
    last_game: dict | None = None,
    *,
    exhausted=None,
    path: str = "",
    root_key: str = "",
    budget_ledger=None,
):
    """Walk every section and remove invalid in-field score-after claims."""
    if not recap:
        return value
    if isinstance(value, str):
        return _drop_invalid_score_progression_text(
            value,
            recap,
            last_game,
            exhausted=exhausted,
            path=path,
            root_key=root_key,
            budget_ledger=budget_ledger,
        )
    if isinstance(value, list):
        out = []
        for index, item in enumerate(value):
            kept = _drop_invalid_score_progression(
                item,
                recap,
                last_game,
                exhausted=exhausted,
                path=_score_path_join(path, index),
                root_key=root_key,
                budget_ledger=budget_ledger,
            )
            if kept in (None, "", [], {}):
                continue
            out.append(kept)
        return out
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in _PROTECTED_KEYS:
                out[key] = item
                continue
            child_root = root_key or key
            kept = _drop_invalid_score_progression(
                item,
                recap,
                last_game,
                exhausted=exhausted,
                path=_score_path_join(path, key),
                root_key=child_root,
                budget_ledger=budget_ledger,
            )
            if kept not in (None, "", [], {}):
                out[key] = kept
            elif key in ("lede", "body", "why", "coaching", "note"):
                out[key] = kept if isinstance(kept, str) else ""
        return out
    return value


def safe_score_lede(last_game: dict | None) -> str:
    last = last_game or {}
    opp = (last.get("opponent") or "the opponent").strip()
    pair = _int_pair(last.get("kcScore"), last.get("oppScore"))
    if not pair:
        return f"Kansas City played {opp}."
    return f"Kansas City finished {pair[0]}–{pair[1]} against {opp}."


_STAT_DISAGREE = re.compile(
    r"(?P<kind>touches|sacks|pass attempts|rush attempts|team rushing|"
    r"game yards|total drives|QB hits|first downs|touchdown count)\s+"
    r"(?P<claimed>\d+)\s+disagrees with ESPN\s+(?P<official>\d+)",
    re.IGNORECASE,
)
_FG_YARDAGE_VIOLATION = re.compile(
    r"field-goal yardage (?P<yards>\d+)",
    re.IGNORECASE,
)
_TURNOVER_CREDIT_VIOLATION = re.compile(
    r"turnover credit:\s+(?P<name>[A-Za-z][A-Za-z''.-]*)\s+is not",
    re.IGNORECASE,
)
_ILLEGAL_USE_NOT_SNEED = re.compile(
    r"illegal-use flag was on ([^,]+), not sneed",
    re.IGNORECASE,
)


def _format_count(n: int, like: str) -> str:
    """Keep digit vs word style when swapping a verified ESPN count."""
    raw = (like or "").strip()
    if raw.isdigit():
        return str(n)
    word = {v: k for k, v in _NUMBER_WORDS.items()}.get(n)
    if not word:
        return str(n)
    if raw[:1].isupper():
        return word[:1].upper() + word[1:]
    return word


def _swap_count_in_sentence(sentence: str, claimed: int, official: int) -> str | None:
    hits = [
        match
        for match in re.finditer(rf"\b({_NUM_TOKEN})\b", sentence or "", re.I)
        if _parse_count(match.group(1)) == claimed
    ]
    if len(hits) != 1:
        return None
    hit = hits[0]
    return (
        sentence[: hit.start()]
        + _format_count(official, hit.group(1))
        + sentence[hit.end() :]
    )


def _swap_sneed_for(sentence: str, official: str) -> str | None:
    name = (official or "").split(",")[0].strip()
    if not name or not re.search(r"\bsneed\b", sentence or "", re.I):
        return None
    display = name[:1].upper() + name[1:]

    def _repl(match: re.Match) -> str:
        tail = match.group(0)[5:]
        return display + tail

    return re.sub(r"\b[Ss]need(?=['’]s\b|\b)", _repl, sentence, count=1)


def _quoted_violation(item: str) -> str:
    snippets = violation_snippets([item])
    if not snippets:
        return ""
    # check_review quotes with !r, so newlines show up as the two
    # characters backslash-n instead of a real line break.
    return max(snippets, key=len).replace("\\n", "\n")


_KC_OWNED_BOX = re.compile(
    r"\b(?:kansas\s+city|kc)['’]s\s+"
    r"(?:[A-Za-z][A-Za-z'’-]*(?:\s+[A-Za-z][A-Za-z'’-]*){0,2}\s+)?"
    r"box\b"
    r"|\bthe\s+(?:miami|seattle|denver|indianapolis|las vegas)\s+box\b",
    re.IGNORECASE,
)
_LET_THE_BOX = re.compile(
    r"\blet the\s+([A-Za-z][A-Za-z '’-]+?)\s+box\b",
    re.IGNORECASE,
)
_HAD_STAT_SUBJECT = re.compile(
    r"\b([A-Za-z][A-Za-z '’-]+?)\s+(?:had|finished with)\s+\d+\s+first downs\b",
    re.IGNORECASE,
)
_TEAM_LEAD = r"(?:the\s+)?(?P<team>[A-Za-z][A-Za-z .''’-]{0,32}?)"
_WAS_BOX_LEAD = re.compile(
    rf"^{_TEAM_LEAD}\s+(?:was|were)\s+(?P<rest>.+)$",
    re.IGNORECASE,
)
_HAD_BOX_LEAD = re.compile(
    rf"^{_TEAM_LEAD}(?:,\s+which)?\s+(?:had|finished with)\s+(?P<rest>.+)$",
    re.IGNORECASE,
)
_HELD_BOX_LEAD = re.compile(
    rf"^{_TEAM_LEAD}\s+held (?:the ball|it)(?:\s+for)?\s+"
    rf"(?P<clock>\d{{1,2}}:\d{{2}})\b",
    re.IGNORECASE,
)
_BOX_CLAUSE_SPLIT = re.compile(
    r";|"
    r"(?i:\bwhile\b)|"
    r"(?i:\beven though\b)|"
    r"(?i:\bbut\b)|"
    r"\band\s+(?:the\s+)?(?=[A-Z][a-z])|"
    r"\bto\s+(?:the\s+)?(?=[A-Z])|"
    r",\s*(?=[A-Z][a-z])"
)
_WAS_LEAD_STOP = frozenset(
    {
        "that",
        "this",
        "it",
        "he",
        "she",
        "there",
        "what",
        "which",
        "who",
        "mahomes",
        "walker",
        "rice",
    }
)
# Role/incidental tails: 'Seattle without Walker' is still Seattle.
_BOX_SUBJECT_ROLE = re.compile(
    r"\s+(?:"
    r"without|with|not|minus|plus|except|versus|vs\.?|"
    r"beside|alongside|featuring|including|excluding|"
    r"despite|absent|sans|less|and|or|but|nor"
    r")\s+",
    re.I,
)
_BOX_KIND_PATTERNS = (
    re.compile(r"\d+\s+first downs\b", re.I),
    re.compile(r"(?<!:)\d+\s+rush(?:ing)?(?:\s+yards)?\b", re.I),
    re.compile(r"(?<!:)\d+\s+(?:net\s+)?pass(?:ing)?(?:\s+yards)?\b", re.I),
    re.compile(r"\d+\s+total yards\b", re.I),
    re.compile(rf"(?:{_COUNT_NUM})\s+drives\b", re.I),
    re.compile(r"\d{1,2}:\d{2}\s+(?:of\s+)?possession\b", re.I),
)
_BOX_FD = re.compile(r"\b(\d{1,2})\s+first downs\b", re.I)
_BOX_RUSH = re.compile(r"(?<!:)\b(\d{2,3})\s+rush(?:ing)?(?:\s+yards)?\b", re.I)
_BOX_PASS = re.compile(r"(?<!:)\b(\d{2,3})\s+(?:net\s+)?pass(?:ing)?(?:\s+yards)?\b", re.I)
_BOX_TOTAL = re.compile(r"\b(\d{2,3})\s+total yards\b", re.I)
_BOX_DRIVES = re.compile(rf"\b({_COUNT_NUM})\s+drives\b", re.I)
_BOX_CLOCK = re.compile(r"\b(\d{1,2}:\d{2})\b(?!\s*(?:AM|PM))", re.I)


def _kc_owned_box(sentence: str) -> bool:
    """True for 'Kansas City's Miami box' / 'KC's box', not 'the other box'."""
    return bool(_KC_OWNED_BOX.search(sentence or ""))


def _box_clause_span(text: str, index: int) -> tuple[int, int]:
    """Subject clause around this claim: ; / while / and Team / but / even though / to / comma+Name."""
    start, end = _sentence_span(text, index)
    fragment = text[start:end]
    if not fragment:
        return start, end
    rel = max(0, min(index - start, len(fragment) - 1))
    clause_start, clause_end = 0, len(fragment)
    for hit in _BOX_CLAUSE_SPLIT.finditer(fragment):
        if hit.end() <= rel:
            clause_start = hit.end()
        elif hit.start() > rel:
            clause_end = hit.start()
            break
    return start + clause_start, start + clause_end


def _box_clause_at(text: str, index: int) -> str:
    left, right = _box_clause_span(text, index)
    return text[left:right]


def _bound_possession_in_clause(
    text: str, match: re.Match, aliases: dict[str, str]
) -> str:
    """Possession subject stays inside this clause — not after even though."""
    left, right = _box_clause_span(text, match.start())
    if re.search(r"\bto\s+$", text[max(0, left - 8) : left], re.I):
        before = text[max(0, left - 40) : left]
        after = text[left : left + 40]
        if not (
            _POSSESSION_CLOCK.search(before) and _POSSESSION_CLOCK.search(after)
        ):
            left, _ = _sentence_span(text, match.start())
    clip = text[left:right]
    rel_start = match.start() - left
    rel_end = match.end() - left

    class _ClipMatch:
        def start(self, group=0):
            del group
            return rel_start

        def end(self, group=0):
            del group
            return rel_end

        def group(self, group=0):
            return match.group(group)

    return _bound_possession_team(clip, _ClipMatch(), aliases)


def _named_total_yards_team(sentence: str, aliases: dict[str, str]) -> str:
    """Resolve Raiders / Las Vegas / LV / Kansas City on a total-yards line.

    ``_explicit_box_subject`` only sees 'had' / 'finished with' first-down
    leads, so 'The Raiders gained 275 total yards' used to default to KC.
    Kansas City's Miami/Colts box is still KC, not the named opponent.
    """
    if _kc_owned_box(sentence):
        return "KC"
    explicit = _explicit_box_subject(sentence, aliases)
    if explicit:
        return explicit
    cleaned = _LOCATION_TEAM.sub(" ", sentence or "")
    lead = re.match(
        r"^\s*((?:the\s+)?[A-Za-z][A-Za-z .''’-]*?)\s+"
        r"(?:out-?gained|gained|finished with|put up|totaled|"
        r"amassed|posted)\b",
        cleaned,
        re.I,
    )
    if lead:
        named = _alias_team(lead.group(1), aliases)
        if named:
            return named
    return _last_name_in(cleaned, aliases)


def _total_yards_opponent_names(
    recap: dict | None,
    last_game: dict | None,
    aliases: dict[str, str],
    opp_hits: list[str],
) -> list[str]:
    """Non-empty opponent tokens. An empty recap['opponent'] must not become \\b\\b."""
    names: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        token = " ".join((raw or "").lower().split())
        if not token or token in seen:
            return
        seen.add(token)
        names.append(token)

    for raw in (
        (recap or {}).get("opponent"),
        (recap or {}).get("oppAbbr"),
        (last_game or {}).get("opponent"),
        (last_game or {}).get("opponentAbbr"),
        (last_game or {}).get("opponentShort"),
    ):
        _add(str(raw or ""))
    for alias, team in aliases.items():
        if team in opp_hits:
            _add(alias)
    _add("seattle")
    _add("denver")
    _add("broncos")
    _add("seahawks")
    return names


def _explicit_box_subject(sentence: str, aliases: dict[str, str]) -> str:
    """'Miami had …' / 'let the Miami box' in this clause only.

    whatWorked bullets that open with Time of possession (CLOCK) are KC
    by convention — the opponent is the object being kept off the field.
    """
    if _KC_VOICED_TOP.match(sentence or ""):
        return "KC"
    let_hit = _LET_THE_BOX.search(sentence or "")
    if let_hit:
        named = _alias_team(let_hit.group(1), aliases)
        if named:
            return named
    had_hit = _HAD_STAT_SUBJECT.search(sentence or "")
    if had_hit:
        named = _alias_team(had_hit.group(1), aliases)
        if named:
            return named
    return ""


def _is_multi_stat_box(sentence: str) -> bool:
    """True when one line stacks two or more numbered box-score stats.

    Bare 'rush' or a kickoff clock is not a box line.
    """
    return sum(1 for pat in _BOX_KIND_PATTERNS if pat.search(sentence or "")) >= 2


_TWO_COUNT_FIRST_DOWNS = re.compile(
    r"\b\d{1,2}\s+and\s+\d{1,2}\s+first downs?\b",
    re.IGNORECASE,
)


def _is_two_team_first_down_pair(sentence: str) -> bool:
    """True for '19 and 18 first downs' or two first-down claims on one line."""
    if len(_FIRST_DOWNS.findall(sentence or "")) >= 2:
        return True
    return bool(_TWO_COUNT_FIRST_DOWNS.search(sentence or ""))


def _ingest_opponent_name_parts(names: set[str], raw: str) -> None:
    text = (raw or "").strip()
    if not text:
        return
    names.add(text.lower())
    tokens = [
        token
        for token in re.findall(r"[A-Za-z]+", text)
        if token.lower() not in {"the", "at"}
    ]
    for token in tokens:
        if len(token) >= 3 and token.lower() not in _WEAK_ALIAS_TOKENS:
            names.add(token.lower())
    if len(tokens) >= 2:
        names.add(" ".join(tokens[:-1]).lower())
        nick = tokens[-1].lower()
        if nick not in _WEAK_ALIAS_TOKENS:
            names.add(nick)


def _schedule_opponent_names(
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> list[str]:
    """Opponent tokens from the slate / recap, longest first."""
    names: set[str] = set()
    aliases = _team_aliases(last_game, recap, schedule)
    for alias, team in aliases.items():
        if team and team != "KC" and len(alias) >= 3:
            names.add(alias)
    for game in schedule or []:
        if not isinstance(game, dict):
            continue
        _ingest_opponent_name_parts(names, game.get("opponent") or "")
        _ingest_opponent_name_parts(names, game.get("opponentShort") or "")
        abbr = (game.get("opponentAbbr") or "").strip()
        if len(abbr) >= 2:
            names.add(abbr.lower())
    prior = (recap or {}).get("prior") or {}
    for raw in (
        (last_game or {}).get("opponent"),
        (last_game or {}).get("opponentShort"),
        prior.get("opponent"),
        (recap or {}).get("opponent"),
    ):
        _ingest_opponent_name_parts(names, raw or "")
    return sorted(names, key=len, reverse=True)


_BOX_UNIT_TAIL = re.compile(
    r"\s+(?:offense|defence|defense|special teams|o-line|d-line|"
    r"offensive line|defensive line|unit|side)$",
    re.I,
)


def _verified_box_team_name(named: str, aliases: dict[str, str]) -> tuple[str, str] | None:
    """Map '{City} offense' to a verified opponent. Exact alias only."""
    cleaned = _BOX_UNIT_TAIL.sub("", (named or "").strip()).strip()
    if not cleaned:
        return None
    if re.search(r"\b(?:offense|defence|defense|unit)\b", cleaned, re.I):
        return None
    team = _exact_alias_team(cleaned, aliases)
    if not team or team == "KC":
        return None
    return team, cleaned


def _against_team_phrase(
    named: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> str:
    """'the Chargers' for a nickname, 'Los Angeles' / 'Indianapolis' for a city."""
    token = (named or "").strip()
    if not token:
        return token
    if token.lower().startswith("the "):
        return token
    nicknames: set[str] = set()
    cities: set[str] = set()
    fulls: set[str] = set()

    def _ingest(name: str, short: str = "") -> None:
        raw = (name or "").strip()
        if raw:
            fulls.add(raw.lower())
        if short:
            nicknames.add(short.lower())
        tokens = [
            part
            for part in re.findall(r"[A-Za-z]+", raw)
            if part.lower() not in {"the", "at"}
        ]
        if tokens:
            nicknames.add(tokens[-1].lower())
            if len(tokens) >= 2:
                cities.add(" ".join(tokens[:-1]).lower())
            for part in tokens[:-1]:
                if part.lower() not in {"los", "las", "new", "green", "tampa", "kansas"}:
                    cities.add(part.lower())

    _ingest((last_game or {}).get("opponent") or "", (last_game or {}).get("opponentShort") or "")
    prior = (recap or {}).get("prior") or {}
    _ingest(prior.get("opponent") or "")
    for game in schedule or []:
        if isinstance(game, dict):
            _ingest(game.get("opponent") or "", game.get("opponentShort") or "")
    low = " ".join(token.lower().split())
    if low in cities and low not in nicknames:
        return token
    if low in nicknames or low in fulls:
        return f"the {token}"
    return token


def _recap_box_teams(last_game: dict | None, recap: dict | None) -> set[str]:
    """Last-game and prior-game opponents only — the boxes we can verify."""
    teams = {"KC"}
    for raw in (
        ((recap or {}).get("oppAbbr") or ""),
        (((recap or {}).get("prior") or {}).get("oppAbbr") or ""),
    ):
        abbr = str(raw).strip().upper()
        if abbr:
            teams.add(abbr)
    return teams


def _is_box_like_lead(sentence: str) -> bool:
    """Was/were/had/held lines that claim a team box, not a one-off note."""
    if _is_multi_stat_box(sentence):
        return True
    if _FIRST_DOWNS.search(sentence or "") and _BOX_CLOCK.search(sentence or ""):
        return True
    if _HAD_BOX_LEAD.match((sentence or "").strip()) and _FIRST_DOWNS.search(
        sentence or ""
    ):
        return True
    return bool(_HELD_BOX_LEAD.match((sentence or "").strip()))


def _named_is_recap_player(named: str, recap: dict | None) -> bool:
    """True when the box subject is a recap player (Mahomes), not a club."""
    last = _player_last(named)
    if not last:
        return False
    keys = {(named or "").strip().lower(), last}
    teams = _player_teams(recap)
    if keys & set(teams):
        return True
    prior = (recap or {}).get("prior") or {}
    if prior:
        return bool(keys & set(_player_teams(prior)))
    return False


def _box_subject_head(named: str) -> str:
    """Club or player that owns the box, ignoring incidental or negated names.

    'Seattle without Walker' is Seattle. 'Patrick Mahomes' stays the QB.
    A recap surname in a modifier must not verify an unknown opponent.
    """
    text = (named or "").strip()
    if not text:
        return ""
    return _BOX_SUBJECT_ROLE.split(text, maxsplit=1)[0].strip()


_VENUE_TYPE_TAIL = re.compile(
    r"\s+(stadium|field|park|dome|superdome)$",
    re.I,
)
_GENERIC_VENUE_SHORT = frozenset(
    {
        "stadium",
        "field",
        "park",
        "dome",
        "superdome",
        "center",
        "arena",
        "bank",
        "state",
        "ford",
        "stadium's",
    }
)
_BOX_OR_GAME_TAIL = re.compile(r"\s+(box|game)$", re.I)


def _norm_venue_token(text: str) -> str:
    """Lowercase, collapse space, straighten apostrophes, strip the/'s."""
    token = " ".join(str(text or "").lower().split())
    token = token.replace("\u2019", "'").replace("\u2018", "'")
    if token.startswith("the "):
        token = token[4:]
    if token.endswith("'s"):
        token = token[:-2].rstrip()
    return token.strip()


def _slate_venue_names(schedule, aliases: dict[str, str]) -> set[str]:
    """Whole-head venue names: schedule venues, VENUE_KEYS, distinctive shorts."""
    names: set[str] = set()
    for key in event_match.VENUE_KEYS:
        token = _norm_venue_token(key)
        if token:
            names.add(token)
    for game in schedule or []:
        if not isinstance(game, dict):
            continue
        token = _norm_venue_token(game.get("venue") or "")
        if token:
            names.add(token)
    shorts: set[str] = set()
    for name in names:
        short = _VENUE_TYPE_TAIL.sub("", name).strip()
        if not short or short == name:
            continue
        if short in _GENERIC_VENUE_SHORT:
            continue
        if _alias_team(short, aliases):
            continue
        shorts.add(short)
    names.update(shorts)
    return names


def _unknown_head_is_venue(
    head: str,
    aliases: dict[str, str],
    schedule=None,
) -> bool:
    """True when the unresolved box subject is a whole-head venue reference."""
    venues = _slate_venue_names(schedule, aliases)
    token = _norm_venue_token(head)
    if token and token in venues:
        return True
    tail = _BOX_OR_GAME_TAIL.search(token)
    if not tail:
        return False
    remainder = _norm_venue_token(token[: tail.start()])
    return bool(remainder) and remainder in venues


def _unknown_was_opponent(
    sentence: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> str:
    """'{Opp} was/were/had/held <box>' when Opp is not the last or prior team."""
    text = (sentence or "").strip()
    match = (
        _WAS_BOX_LEAD.match(text)
        or _HAD_BOX_LEAD.match(text)
        or _HELD_BOX_LEAD.match(text)
    )
    if not match:
        return ""
    named = (match.group("team") or "").strip()
    head = _box_subject_head(named)
    if not head or head.lower() in _WAS_LEAD_STOP:
        return ""
    if re.search(r"\b(?:report|injury|thursday)\b", named, re.I):
        return ""
    if re.search(
        r"\b(?:opener|in august|worth of praise|of their own)\b",
        text,
        re.I,
    ):
        return ""
    if re.search(r"\b(?:offense|times|fans|report)\b", named, re.I):
        return ""
    if not _is_box_like_lead(text):
        return ""
    fd = _FIRST_DOWNS.search(text)
    if fd and _stat_is_rate_or_other_game(
        text, fd, recap, last_game, schedule
    ):
        return ""
    rest = match.groupdict().get("rest") or ""
    if _RATE_OR_OTHER_GAME.search(rest):
        return ""
    if _AGAINST_OTHER_TEAM.search(text):
        return ""
    aliases = _team_aliases(last_game, recap, schedule)
    team = _alias_team(head, aliases)
    if team == "KC":
        return ""
    if team in _recap_box_teams(last_game, recap):
        return ""
    if team:
        return named
    if _named_is_recap_player(head, recap):
        return ""
    if _unknown_head_is_venue(head, aliases, schedule):
        return ""
    return named


def _check_unknown_was_box(
    text: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
) -> list[str]:
    issues = []
    for sentence in _split_sentences(text):
        named = _unknown_was_opponent(sentence, last_game, recap, schedule)
        if named:
            issues.append(
                f"opponent {named} box is unverifiable ({sentence!r})"
            )
    return issues


def _opponent_was_box_match(
    sentence: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
):
    """('IND', 'Indianapolis', '29 first downs…') for 'Indianapolis was/were …'."""
    match = _WAS_BOX_LEAD.match((sentence or "").strip())
    if not match:
        return None
    aliases = _team_aliases(last_game, recap, schedule)
    named = (match.group("team") or "").strip()
    verified = _verified_box_team_name(named, aliases)
    if not verified:
        return None
    team, display = verified
    return team, display, match.group("rest").strip().rstrip(".")


def _claimed_box_stats(sentence: str) -> list[tuple[str, object]]:
    """Typed numbers in a box line: first downs, rush, pass, total, drives, clock."""
    text = sentence or ""
    stats: list[tuple[str, object]] = []
    for match in _BOX_FD.finditer(text):
        stats.append(("firstDowns", int(match.group(1))))
    for match in _BOX_RUSH.finditer(text):
        stats.append(("rushingYards", int(match.group(1))))
    for match in _BOX_PASS.finditer(text):
        stats.append(("netPassingYards", int(match.group(1))))
    for match in _BOX_TOTAL.finditer(text):
        stats.append(("totalYards", int(match.group(1))))
    for match in _BOX_DRIVES.finditer(text):
        count = _parse_count(match.group(1))
        if count is not None:
            stats.append(("totalDrives", count))
    for match in _BOX_CLOCK.finditer(text):
        window = text[max(0, match.start() - 24) : match.end() + 24]
        if re.search(r"possession|held the ball|clock", window, re.I):
            stats.append(("possessionTime", match.group(1)))
    return stats


def _kc_box_value(recap: dict | None, game: str, key: str):
    if game == "prior":
        block = ((recap or {}).get("prior") or {}).get("kc") or {}
    else:
        block = (recap or {}).get("kc") or {}
    if key == "possessionTime":
        raw = str(block.get("possessionTime") or "").strip()
        return raw or None
    return _box_int(block, key)


def _box_stats_match_kc(
    sentence: str,
    recap: dict | None,
    game: str,
) -> bool:
    """True only when every typed number matches KC's box for that game."""
    claimed = _claimed_box_stats(sentence)
    if not claimed:
        return False
    for key, value in claimed:
        official = _kc_box_value(recap, game, key)
        if official is None or value != official:
            return False
    return True


def _reword_misattributed_box(
    sentence: str,
    recap: dict | None,
    last_game: dict | None = None,
    schedule=None,
) -> str | None:
    """KC's own box written as '{Opp} was …' → attribute to Kansas City."""
    parsed = _opponent_was_box_match(sentence, last_game, recap, schedule)
    if not parsed:
        return None
    team, display, rest = parsed
    prior_abbr = (
        ((recap or {}).get("prior") or {}).get("oppAbbr") or ""
    ).strip().upper()
    last_abbr = ((recap or {}).get("oppAbbr") or "").strip().upper()
    if prior_abbr and team == prior_abbr:
        game = "prior"
    elif last_abbr and team == last_abbr:
        game = "last"
    else:
        return None
    if not _box_stats_match_kc(sentence, recap, game):
        return None
    phrase = _against_team_phrase(display, last_game, recap, schedule)
    if not phrase or re.search(
        r"\b(?:offense|defence|defense|unit)\b", phrase, re.I
    ):
        return None
    return f"Against {phrase}, Kansas City had {rest}."


def _flagged_sentences(
    blob: str,
    violation: str,
    last_game: dict | None = None,
    recap: dict | None = None,
    schedule=None,
) -> list[str]:
    """Every sentence that still fails for this violation snippet."""
    one = _flagged_sentence(blob, violation, last_game, recap, schedule)
    if one:
        return [one]
    snippet = _quoted_violation(violation)
    if not snippet:
        return []
    return [
        part
        for part in _split_sentences(blob)
        if snippet in part
        and sentence_fails_review(part, last_game, recap, schedule)
    ]


def _flagged_sentence(
    blob: str,
    violation: str,
    last_game: dict | None = None,
    recap: dict | None = None,
    schedule=None,
) -> str | None:
    """The sentence that raised this violation, or None when the target is a tie.

    A short snippet in two clean sentences must not pick the longest.
    """
    snippet = _quoted_violation(violation)
    sentences = _split_sentences(blob)
    if not sentences:
        return snippet.split("\n")[-1].strip() if snippet else ""
    if snippet and snippet not in sentences and "\n" in snippet:
        snippet = snippet.split("\n")[-1].strip()
    if snippet:
        exact = [part for part in sentences if part == snippet]
        if len(exact) == 1:
            return exact[0]
        hits = [part for part in sentences if snippet in part]
    else:
        hits = []
    if not hits:
        return snippet
    if len(hits) == 1:
        return hits[0]
    failing = [
        part
        for part in hits
        if sentence_fails_review(part, last_game, recap, schedule)
    ]
    if len(failing) == 1:
        return failing[0]
    misattr = [
        part
        for part in failing
        if _opponent_was_box_match(part, last_game, recap, schedule)
    ]
    if len(misattr) == 1:
        return misattr[0]
    return None


def _sentence_stat_kind(sentence: str, claimed: int) -> str:
    """Which stat the claimed number is actually naming in this sentence."""
    token = re.escape(str(claimed))
    low = sentence or ""
    if re.search(rf"\b{token}\s+rush", low, re.I) or re.search(
        rf"\b{token}(?:\s+yards)?\s+on the ground\b", low, re.I
    ) or re.search(
        rf"\b(?:ran|rushed) for {token} yards\b", low, re.I
    ):
        return "team rushing"
    if re.search(rf"\b{token}-dropbacks?\b", low, re.I) or re.search(
        rf"\b{token}\s+dropbacks?\b", low, re.I
    ):
        return "pass attempts"
    if re.search(rf"\b{token}-drop\b", low, re.I):
        return ""
    if re.search(rf"\b{token}(?:\s+total)?\s+yards\b", low, re.I):
        return "game yards"
    return ""


def _refuse_rush_swap(
    sentence: str, claimed: int, official: int, recap: dict | None
) -> bool:
    """Do not replace prior-game rushing with last-game (or opp) rushing."""
    prior_rush = _box_int(
        ((recap or {}).get("prior") or {}).get("kc"), "rushingYards"
    )
    last_rush = _box_int((recap or {}).get("kc"), "rushingYards")
    last_opp = _box_int((recap or {}).get("opp"), "rushingYards")
    if re.search(r"indianapolis|colts|\bprior\b", sentence or "", re.I):
        if prior_rush is not None and prior_rush == claimed:
            return True
        if official in {last_rush, last_opp} and official != prior_rush:
            return True
    return False


_REWRITE_BOX_KINDS = frozenset(
    {"first downs", "team rushing", "team passing"}
)
_REWRITE_PLAYER_KINDS = frozenset(
    {"pass attempts", "rush attempts", "sacks", "touches"}
)
_REWRITE_REFUSE = re.compile(
    r"\b(?:dropbacks?|carries|carry|attempts?|sacks?|"
    r"first\s+two|first\s+ten|if the first|when the first|"
    r"chasing|ended up with)\b",
    re.IGNORECASE,
)


def _correct_sentence(
    sentence: str,
    violation: str,
    recap: dict | None = None,
    last_game: dict | None = None,
) -> str | None:
    """Rewrite one ESPN disagreement, or None when the swap is not clean.

    A rewrite is only legal when the subject team, the stat type, and this
    game's box field are all certain and the number sits in that clause.
    Player counts, ordinals, and hypotheticals are never rewritten from a
    team total.
    """
    if not sentence:
        return None
    credit = _TURNOVER_CREDIT_VIOLATION.search(violation or "")
    if credit:
        official = _unique_official_interceptor(recap)
        if not official:
            return None
        return _swap_credit_name(sentence, credit.group("name"), official)
    num = _STAT_DISAGREE.search(violation or "")
    if num:
        kind = (num.group("kind") or "").lower()
        claimed = int(num.group("claimed"))
        official = int(num.group("official"))
        if kind == "touchdown count":
            # Counts are drop-only. Rewriting "two"/"three" minted
            # "All one Kansas City touchdowns" and retargeted "First two
            # Jets snaps" on the Week 8 DEN review (run 41682723153).
            return None
        if kind == "touches":
            named = re.search(
                r"\sfor\s+([A-Za-z. '’-]+?)\s+\(",
                violation or "",
            )
            player = _player_last((named.group(1) if named else "") or "")
            if not player or not re.search(
                rf"\b{re.escape(player)}\b",
                sentence or "",
                re.I,
            ):
                return None
            return None
        elif kind in _REWRITE_PLAYER_KINDS:
            return None
        elif kind not in (_REWRITE_BOX_KINDS | _REWRITE_PLAYER_KINDS):
            return None
        elif _REWRITE_REFUSE.search(sentence or ""):
            return None
        if re.search(
            r"\b(?:walker|mahomes|rice|kelce|butker)\b",
            sentence or "",
            re.I,
        ) and kind in {"team rushing", "team passing"}:
            return None
        if _SCOPED_STAT_REWRITE.search(sentence or ""):
            return None
        if _PLAYER_ALONE.search(sentence or ""):
            return None
        sent_kind = _sentence_stat_kind(sentence, claimed)
        if sent_kind and sent_kind != kind:
            return None
        if kind == "game yards" and re.search(r"\brush", sentence, re.I):
            return None
        if kind == "team rushing" and _refuse_rush_swap(
            sentence, claimed, official, recap
        ):
            return None
        if _is_multi_stat_box(sentence):
            return None
        if kind == "first downs" and _is_two_team_first_down_pair(sentence):
            return None
        claim_at = 0
        hit = re.search(rf"\b{claimed}\b", sentence or "")
        if hit:
            claim_at = hit.start()
            if _stat_is_rate_or_other_game(sentence, hit, recap, last_game):
                return None
        clause = _box_clause_at(sentence, claim_at)
        if str(claimed) not in clause:
            return None
        aliases = _team_aliases(last_game, recap)
        explicit = _explicit_box_subject(clause, aliases)
        lead = re.match(
            r"^(?:the\s+)?([A-Za-z][A-Za-z .’-]+?)\s+"
            r"(?:had|finished with|was|were|averaged|posted|"
            r"ended up with|managed)\b",
            clause.strip(),
            re.I,
        )
        if lead:
            explicit = explicit or _alias_team(lead.group(1), aliases)
        if not explicit:
            return None
        team = explicit or "KC"
        last_rush = official_box_yards_by_team(recap, "rush", "last")
        prior_rush = official_box_yards_by_team(recap, "rush", "prior")
        last_pass = official_box_yards_by_team(recap, "pass", "last")
        prior_pass = official_box_yards_by_team(recap, "pass", "prior")
        last_fd = {
            "KC": _box_int((recap or {}).get("kc"), "firstDowns"),
            ((recap or {}).get("oppAbbr") or "").strip().upper(): _box_int(
                (recap or {}).get("opp"), "firstDowns"
            ),
        }
        prior_block = (recap or {}).get("prior") or {}
        prior_fd = {
            "KC": _box_int(prior_block.get("kc"), "firstDowns"),
            (prior_block.get("oppAbbr") or "").strip().upper(): _box_int(
                prior_block.get("opp"), "firstDowns"
            ),
        }
        prior_named = any(
            re.search(rf"\b{re.escape(lab)}\b", sentence or "", re.I)
            for lab in _prior_game_labels(recap)
        ) or bool(re.search(r"indianapolis|colts|\bprior\b", sentence or "", re.I))
        last_named = any(
            re.search(rf"\b{re.escape(lab)}\b", sentence or "", re.I)
            for lab in _last_game_labels(last_game, recap)
        )
        use_prior = prior_named and not last_named
        bound_official = None
        if kind == "team rushing":
            bound_official = (
                prior_rush.get(team) if use_prior else last_rush.get(team)
            )
        elif kind == "team passing":
            bound_official = (
                prior_pass.get(team) if use_prior else last_pass.get(team)
            )
        elif kind == "first downs":
            bound_official = (
                prior_fd.get(team) if use_prior else last_fd.get(team)
            )
        elif kind == "pass attempts":
            bound_official = official
        elif kind == "rush attempts":
            bound_official = official
        elif kind == "sacks":
            bound_official = official
        if bound_official is None or official != bound_official:
            return None
        return _swap_count_in_sentence(sentence, claimed, official)
    name = _ILLEGAL_USE_NOT_SNEED.search(violation or "")
    if name:
        return _swap_sneed_for(sentence, name.group(1))
    fg = _FG_YARDAGE_VIOLATION.search(violation or "")
    if fg:
        return _correct_fg_yardage(
            sentence,
            int(fg.group("yards")),
            recap,
            last_game,
            context=_quoted_violation(violation),
        )
    return None


def _states_fg_miss(sentence: str) -> bool:
    return bool(
        _FG_MISS_CLAIM.search(sentence or "")
        or re.search(r"\bmisses\b", sentence or "", re.I)
    )


def _fg_claim_team(
    sentence: str,
    recap: dict | None,
    last_game: dict | None = None,
) -> str:
    blob = sentence or ""
    if re.search(r"\bbutker\b", blob, re.I):
        return "KC"
    if re.search(r"\bmyers\b", blob, re.I):
        return ((recap or {}).get("oppAbbr") or "").strip().upper()
    if re.search(r"\bthe kicker\b", blob, re.I):
        return "KC"
    aliases = _team_aliases(last_game, recap)
    players = _player_teams(recap)
    return _bound_team(blob, 0, min(len(blob), 16), aliases, players) or ""


def _claimed_miss_count(sentence: str, yards: int) -> int | None:
    """Count bound to this ``from Y`` miss claim. None when it is ambiguous."""
    token = (
        r"(?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|\d+)"
    )
    bound = re.search(
        rf"\b({token})\s+miss(?:es)?\b.{{0,24}}\bfrom\s+{yards}\b"
        rf"|\bfrom\s+{yards}\b.{{0,24}}\b({token})\s+miss(?:es)?\b",
        sentence or "",
        re.I,
    )
    if bound:
        return _parse_count(bound.group(1) or bound.group(2))
    if re.search(
        rf"\bmiss(?:ed)?\b.{{0,24}}\bfrom\s+{yards}\b"
        rf"|\bfrom\s+{yards}\b.{{0,24}}\bmiss(?:ed)?\b",
        sentence or "",
        re.I,
    ):
        return 1
    return None


def _official_miss_count_for(
    recap: dict | None, team: str, yards: int
) -> int:
    bag = official_missed_fg_kick_yards_by_team(recap).get((team or "").upper(), [])
    return sum(1 for value in bag if value == yards)


def _correct_fg_yardage(
    sentence: str,
    yards: int,
    recap: dict | None,
    last_game: dict | None = None,
    context: str = "",
) -> str | None:
    """Rewrite a miss claim's yardage only. Else None so salvage DROPS.

    A sentence that does not already state a miss, that uses another
    team's misses, or whose miss count is not exactly the ESPN count
    for that team and distance, must not be rewritten. Never insert or
    change a verb, team, or count.
    """
    if not sentence or not re.search(rf"\bfrom\s+{yards}\b", sentence, re.I):
        return None
    if not _states_fg_miss(sentence):
        return None
    team = _fg_claim_team(
        "\n".join(part for part in (context, sentence) if part),
        recap,
        last_game,
    ) or _fg_claim_team(sentence, recap, last_game)
    if not team:
        return None
    claimed = _claimed_miss_count(sentence, yards)
    if claimed is None:
        return None
    if _official_miss_count_for(recap, team, yards) == claimed:
        return None
    by_team = official_missed_fg_kick_yards_by_team(recap).get(team, [])
    matches = sorted({value for value in by_team if by_team.count(value) == claimed})
    if len(matches) != 1 or matches[0] == yards:
        return None
    official = matches[0]
    rewritten = re.sub(
        rf"\bfrom\s+{yards}\b",
        f"from {official}",
        sentence,
        count=1,
        flags=re.I,
    )
    if rewritten == sentence:
        return None
    if _claimed_miss_count(rewritten, official) != claimed:
        return None
    if not _states_fg_miss(rewritten):
        return None
    if _fg_claim_team(
        "\n".join(part for part in (context, rewritten) if part),
        recap,
        last_game,
    ) != team:
        return None
    return rewritten


def _replace_sentence_value(value, old: str, new: str):
    if isinstance(value, str):
        if old and old in _split_sentences(value):
            return value.replace(old, new, 1)
        return value
    if isinstance(value, list):
        return [_replace_sentence_value(item, old, new) for item in value]
    if isinstance(value, dict):
        return {
            key: _replace_sentence_value(item, old, new)
            for key, item in value.items()
        }
    return value


def apply_fact_corrections(
    narrative: dict | None,
    violations: list[str],
    recap: dict | None = None,
    last_game: dict | None = None,
    schedule=None,
) -> tuple[dict, list[str]]:
    """Rewrite only the flagged sentence. Log each swap.

    A snippet like '29 first downs' must not retarget an earlier correct
    line. Multi-stat box lines are reworded as a whole or left for HOLD.
    When one snippet hits several failing sentences, correct or leave
    each one for drop — do not hold the whole claim.
    """
    payload, logs = known_errors.apply_known_errors(narrative, recap)
    blob = edition_text(payload)
    for item in violations or []:
        if known_errors.is_hold_only_issue(item):
            continue
        targets = _flagged_sentences(
            blob, item, last_game, recap, schedule
        )
        if not targets:
            snippet = _quoted_violation(item)
            logs.append(f"ambiguous snippet {snippet!r}; holding")
            continue
        for sentence in targets:
            unknown = _unknown_was_opponent(sentence, last_game, recap, schedule)
            if unknown:
                logs.append(f"unverifiable opponent {unknown}; holding")
                continue
            rewritten = _reword_misattributed_box(
                sentence, recap, last_game, schedule
            )
            if not rewritten:
                rewritten = _correct_sentence(sentence, item, recap, last_game)
            if not rewritten or rewritten == sentence:
                continue
            next_payload = copy.deepcopy(payload)
            for key in _EDITION_KEYS:
                if key in next_payload:
                    next_payload[key] = _replace_sentence_value(
                        next_payload[key], sentence, rewritten
                    )
            if edition_text(next_payload) == blob:
                continue
            before_hard = joined_edition_hard_issues(
                payload, last_game, recap, schedule
            )
            after_hard = joined_edition_hard_issues(
                next_payload, last_game, recap, schedule
            )
            if item in after_hard:
                continue
            if any(other not in before_hard for other in after_hard):
                continue
            payload = next_payload
            blob = edition_text(payload)
            logs.append(f"{sentence} → {rewritten}")
    return payload, logs


def repair_offending_copy(
    narrative: dict | None,
    violations: list[str],
    last_game: dict | None = None,
    recap: dict | None = None,
    schedule=None,
    leftover_sink=None,
    exhausted=None,
    budget_ledger=None,
) -> dict:
    """Drop offending sentences, then leftover fragments in every section."""
    payload = copy.deepcopy(narrative or {})
    generated_at = str(payload.get("generatedAt") or "")
    # In-field wrapped score-afters must drop as one period sentence before
    # newline splitting can keep an orphaned prefix as clean salvage.
    if exhausted is None:
        exhausted = []
    if recap:
        for key in _EDITION_KEYS:
            if key in payload:
                payload[key] = _drop_invalid_score_progression(
                    payload[key],
                    recap,
                    last_game,
                    exhausted=exhausted,
                    path=key,
                    root_key=key,
                    budget_ledger=budget_ledger,
                )
    if leftover_sink is not None:
        for row in exhausted:
            issue = row.get("issue") or ""
            if issue and issue not in leftover_sink:
                leftover_sink.append(issue)
    exhausted_roots = {
        str(row.get("root") or "") for row in exhausted if row.get("root")
    }
    snippets = violation_snippets(
        [
            item
            for item in violations or []
            if not known_errors.is_hold_only_issue(item)
        ]
    )
    if snippets:
        for key in _EDITION_KEYS:
            if key in payload and key not in exhausted_roots:
                payload[key] = _drop_value(
                    payload[key], snippets, last_game, recap, schedule,
                    generated_at=generated_at,
                )
    # A glued play-order quote (nobodyafter) can miss the sentence. Re-check
    # ESPN chronology and drop any leftover inverted after/following claim.
    # Exhausted score-progression fields stay byte-identical: later
    # snippet/_drop_value clipping, inverted-play cuts, and prune must
    # not half-cut the surviving claim.
    if recap:
        for key in _EDITION_KEYS:
            if key in payload and key not in exhausted_roots:
                payload[key] = _drop_inverted_play_order(payload[key], recap)
    frozen_exhausted = {
        key: payload[key] for key in exhausted_roots if key in payload
    }
    if dropped_sentences(narrative or {}, payload):
        payload = _prune_salvage_value(narrative or {}, payload)
        review = payload.get("lastGameReview")
        if isinstance(review, dict) and "lastGameReview" not in exhausted_roots:
            payload["lastGameReview"] = _strip_empty_review_cards(review)
    payload.update(frozen_exhausted)
    review = payload.get("lastGameReview")
    if isinstance(review, dict) and not (review.get("lede") or "").strip():
        review["lede"] = safe_score_lede(last_game)
        payload["lastGameReview"] = review
    for key in _REQUIRED_COPY_KEYS:
        if key in exhausted_roots:
            continue
        current = str(payload.get(key) or "").strip()
        if current and not _required_copy_fails(
            current, last_game, recap, generated_at=generated_at
        ):
            continue
        payload[key] = _safe_required_copy(key, last_game)
    return payload


def _required_copy_fails(
    text: str,
    last_game: dict | None,
    recap: dict | None,
    schedule=None,
    generated_at: str = "",
) -> bool:
    if _salvage_blocks_market(text, generated_at):
        return True
    if recap is None:
        return False
    return sentence_fails_review(text, last_game, recap, schedule)


def _safe_required_copy(key: str, last_game: dict | None) -> str:
    """Offline stand-in so headline/dek/theEdge are never empty."""
    del key
    return safe_score_lede(last_game)


def missing_required_copy(narrative: dict | None) -> list[str]:
    """Top-level fields salvage must never empty."""
    missing = []
    for key in _REQUIRED_COPY_KEYS:
        if not str((narrative or {}).get(key) or "").strip():
            missing.append(key)
    return missing


def restore_required_copy(
    target: dict | None,
    *sources,
    last_game: dict | None = None,
    recap: dict | None = None,
    schedule=None,
) -> dict:
    """Fill empty or still-wrong headline/dek/theEdge from a clean draft."""
    payload = copy.deepcopy(target or {})
    generated_at = str(payload.get("generatedAt") or "")
    for key in _REQUIRED_COPY_KEYS:
        current = str(payload.get(key) or "").strip()
        if current and not _required_copy_fails(
            current, last_game, recap, schedule, generated_at
        ):
            continue
        restored = False
        for src in sources:
            val = (src or {}).get(key)
            text = str(val or "").strip()
            if not text:
                continue
            if _required_copy_fails(
                text, last_game, recap, schedule, generated_at
            ):
                continue
            if any(_is_meta_note_sentence(sent) for sent in _split_sentences(text)):
                continue
            payload[key] = val
            restored = True
            break
        if not restored and not current:
            payload[key] = _safe_required_copy(key, last_game)
        elif not restored and _required_copy_fails(
            current, last_game, recap, schedule, generated_at
        ):
            payload[key] = _safe_required_copy(key, last_game)
    return payload


_REVIEW_MODES = frozenset({"review", "recap", "postgame"})
_PREVIEW_MODES = frozenset({"preview", "camp", "offseason"})
_REVIEW_EDITION = re.compile(
    r"Week\s+\d+\s*"
    r"(?:[·\u00b7\u2013\u2014\-]|&middot;|&#183;)?\s*"
    r"(?:Week\s+\d+\s+)?"
    r"Review",
    re.IGNORECASE,
)


def is_review_edition(narrative: dict | None) -> bool:
    """True for review/recap/postgame, a Review label, last-game, or body score.

    Matches review_gate.payload_is_review. An explicit Preview is not a
    Review just because lastGameReview still holds last week's score.
    A missing phase + missing lastGame still counts when body prose has
    a final score.
    """
    payload = narrative or {}
    raw = payload.get("phase")
    edition = str(payload.get("edition") or "")
    mode = ""
    phase_last = None
    if isinstance(raw, dict):
        mode = str(raw.get("mode") or "").strip().lower()
        edition = edition or str(raw.get("edition") or "")
        if isinstance(raw.get("lastGame"), dict):
            phase_last = raw.get("lastGame")
    elif isinstance(raw, str):
        token = raw.strip()
        mode = token.lower()
        edition = edition or token
    if mode in _REVIEW_MODES:
        return True
    if _REVIEW_EDITION.search(edition):
        return True
    if mode in _PREVIEW_MODES:
        return False
    last = payload.get("lastGame")
    if not isinstance(last, dict):
        last = phase_last
    if isinstance(last, dict):
        completed = last.get("completed") in (True, "true", "True", 1)
        status = str(last.get("status") or "").strip().lower()
        if completed or status in {"final", "post", "status_final"}:
            try:
                int(last.get("kcScore"))
                int(last.get("oppScore"))
            except (TypeError, ValueError):
                pass
            else:
                return True
    blob = prose_text(payload) or edition_text(payload)
    for match in re.finditer(r"\b(\d{1,2})\s*[–-]\s*(\d{1,2})\b", blob or ""):
        try:
            first = int(match.group(1))
            second = int(match.group(2))
        except (TypeError, ValueError):
            continue
        if first > 70 or second > 70 or (first == 0 and second == 0):
            continue
        if max(first, second) <= 4:
            continue
        return True
    return False


def review_requires_human(narrative: dict | None) -> bool:
    """True when the Review safety net is on and this edition is a Review."""
    return bool(REVIEW_REQUIRES_HUMAN) and is_review_edition(narrative)


def hold_only_sentinel(code: str) -> dict:
    """J1: a hold-only sentinel tagged by code/flag, not by string matching."""
    if code not in HOLD_ONLY_SENTINEL_TEXT:
        raise KeyError(code)
    return {
        "code": code,
        "text": HOLD_ONLY_SENTINEL_TEXT[code],
        "holdOnly": True,
    }


def is_hold_only_sentinel(item) -> bool:
    """True only when the leftover carries the holdOnly flag and a code."""
    return isinstance(item, dict) and bool(item.get("holdOnly")) and bool(
        item.get("code")
    )


def leftover_item_text(item) -> str:
    if isinstance(item, dict):
        return str(item.get("text") or item.get("issue") or "")
    return str(item or "")


def hard_leftover_texts(leftover) -> list[str]:
    """Hard leftovers only. Hold-only sentinels are a separate flag."""
    out: list[str] = []
    for item in leftover or []:
        if is_hold_only_sentinel(item):
            continue
        text = leftover_item_text(item)
        if text:
            out.append(text)
    return out


def drop_ceiling_exceeded(drops) -> bool:
    """A8/N8: HOLD_REPAIR_DROPS caps aggregate droppedSentences across stages."""
    return len([row for row in (drops or []) if str(row).strip()]) > HOLD_REPAIR_DROPS


def _primary_body_text(value) -> str:
    """Primary rendered paragraph source for a body field."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("lede") or "").strip()
    return str(value).strip()


def _narrative_phase_mode(narrative: dict | None) -> str:
    phase = (narrative or {}).get("phase")
    if isinstance(phase, dict):
        return str(phase.get("mode") or "").strip().lower()
    if isinstance(phase, str):
        return phase.strip().lower()
    return ""


def rendered_body_field_texts(narrative: dict | None) -> list[str]:
    """Body-field texts in narrative-edition.html render order.

    Headline is L47/L49 (not a body field). dek is L51, theEdge is L99.
    lastGameReview renders at L106 on Review (``phase.mode != preview``)
    and at L185 on Preview. currentState.lede is L119, gamePlan.lede is
    L159, storyline.lede is L262. Empty fields are skipped.
    """
    payload = narrative or {}
    dek = _primary_body_text(payload.get("dek"))
    edge = _primary_body_text(payload.get("theEdge"))
    review = _primary_body_text(payload.get("lastGameReview"))
    state = _primary_body_text(payload.get("currentState"))
    plan = _primary_body_text(payload.get("gamePlan"))
    story = _primary_body_text(payload.get("storyline"))
    if _narrative_phase_mode(payload) == "preview":
        ordered = (dek, edge, state, plan, review, story)
    else:
        ordered = (dek, edge, review, state, plan, story)
    return [text for text in ordered if text]


def last_game_review_lede_paragraph(narrative: dict | None) -> str:
    """First paragraph of lastGameReview.lede. Empty string, never None."""
    raw = _primary_body_text((narrative or {}).get("lastGameReview"))
    if not raw:
        return ""
    return raw.split("\n\n", 1)[0].strip()


def lede_paragraph(narrative: dict | None) -> str:
    """A14: first paragraph of the first non-empty rendered body field.

    Render order follows layouts/partials/narrative-edition.html
    (dek L51, else theEdge L99, then the next non-empty body field).
    Never returns None: empty string if the edition has no body field.
    """
    for text in rendered_body_field_texts(narrative):
        para = text.split("\n\n", 1)[0].strip()
        if para:
            return para
    return ""


def protected_lede_text(narrative: dict | None) -> str:
    """Union of the render-order lede and lastGameReview.lede first paragraph.

    Every lede-scoped check uses this. lastGameReview.lede stays protected
    even when it is not the first rendered body field.
    """
    parts: list[str] = []
    for para in (lede_paragraph(narrative), last_game_review_lede_paragraph(narrative)):
        if para and para not in parts:
            parts.append(para)
    return "\n\n".join(parts)


def _normalized_copy(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _sentence_in_field(sentence: str, field: str) -> bool:
    needle = (sentence or "").strip()
    hay = field or ""
    if not needle or not hay:
        return False
    if needle in hay:
        return True
    compact_needle = re.sub(r"\s+", " ", needle)
    compact_hay = re.sub(r"\s+", " ", hay)
    return bool(compact_needle) and compact_needle in compact_hay


def _region_units(region: str) -> list[str]:
    """Headline/lede units: the whole region, each paragraph, each sentence.

    Short tokens that merely occur inside a longer sentence are not units.
    """
    raw = (region or "").strip()
    if not raw:
        return []
    units = [_normalized_copy(raw)]
    for para in raw.split("\n\n"):
        compact = _normalized_copy(para)
        if compact and compact not in units:
            units.append(compact)
    for sent in _split_sentences(raw):
        compact = _normalized_copy(sent)
        if compact and compact not in units:
            units.append(compact)
    return units


def _text_is_region_unit(needle: str, region: str) -> bool:
    compact = _normalized_copy(needle)
    return bool(compact) and compact in _region_units(region)


def correction_source_sentence(log: str) -> str:
    """Extract the original sentence from an ``old → new`` correction log."""
    raw = str(log or "")
    if " → " in raw:
        return raw.split(" → ", 1)[0].strip()
    return raw.strip()


def correction_old_and_new(log: str) -> tuple[str, str | None]:
    raw = str(log or "")
    if " → " in raw:
        old, new = raw.split(" → ", 1)
        return old.strip(), new.strip()
    return raw.strip(), None


def _changed_field_pieces(old: str, new: str) -> list[str]:
    """Paragraphs (then sentences) in old that differ from new.

    A10/A11/R3: classify a whole-field ``old → new`` log by where the
    change is, not by testing the concatenated field as a substring of
    the first paragraph.
    """
    old = old or ""
    new = new or ""
    if old == new:
        return []
    old_paras = old.split("\n\n")
    new_paras = new.split("\n\n")
    changed = []
    for index, para in enumerate(old_paras):
        other = new_paras[index] if index < len(new_paras) else ""
        if _normalized_copy(para) != _normalized_copy(other):
            changed.append(para)
    if not changed:
        new_sents = {_normalized_copy(item) for item in _split_sentences(new)}
        changed = [
            item
            for item in _split_sentences(old)
            if _normalized_copy(item) not in new_sents
        ]
    return changed or [old]


def copy_touches_headline_or_lede(
    sentences: list[str] | None,
    narrative: dict | None,
) -> bool:
    """A10/R2/R3: any drop or correction in the headline or lede.

    Match on headline/lede units (whole field, paragraph, sentence), not
    substring. A short drop string that occurs inside the headline does
    not hold; a real headline drop does. A whole-field lede correction
    log holds only when the changed paragraph is the lede.
    """
    headline = str((narrative or {}).get("headline") or "")
    lede = protected_lede_text(narrative)
    for item in sentences or []:
        old, new = correction_old_and_new(item)
        if new is None:
            if _text_is_region_unit(old, headline) or _text_is_region_unit(old, lede):
                return True
            continue
        for piece in _changed_field_pieces(old, new):
            if _text_is_region_unit(piece, headline) or _text_is_region_unit(
                piece, lede
            ):
                return True
    return False


def publish_word_floor(
    drops: list[str] | None,
    leftover=None,
    *,
    orphans: list[str] | None = None,
    hold_only_sentinels=None,
    headline_or_lede_touched: bool = False,
) -> int:
    """A12: 3,315 only for drop-reduced editions with a clean remainder.

    C1-C4 clean means no hard leftover (budget row included), no dangling
    reference, no hold-only sentinel, and no headline/lede touch.
    """
    if not drops:
        return PUBLISH_WORD_FLOOR
    if hard_leftover_texts(leftover):
        return PUBLISH_WORD_FLOOR
    if orphans:
        return PUBLISH_WORD_FLOOR
    if hold_only_sentinels:
        return PUBLISH_WORD_FLOOR
    if headline_or_lede_touched:
        return PUBLISH_WORD_FLOOR
    return DROP_REDUCED_WORD_FLOOR


def word_shortfall_below_publish_floor(narrative: dict | None) -> int:
    """Words short of PUBLISH_WORD_FLOOR. Logged on the tracking issue (A12)."""
    count = edition_word_count(narrative)
    if count >= PUBLISH_WORD_FLOOR:
        return 0
    return PUBLISH_WORD_FLOOR - count


def only_safe_score_lede_content(narrative: dict | None) -> bool:
    """N6: safe_score_lede stand-in must not count as publishable content."""
    sentences = [
        item.strip()
        for item in _split_sentences(edition_text(narrative) or "")
        if item and item.strip()
    ]
    if not sentences:
        return True
    review = (narrative or {}).get("lastGameReview") or {}
    stand_ins = {
        safe_score_lede(None).strip(),
        "Kansas City played the opponent.",
        safe_score_lede(
            {
                "opponent": review.get("opponent") or "the opponent",
                "kcScore": review.get("kcScore"),
                "oppScore": review.get("oppScore"),
            }
        ).strip(),
    }
    return all(
        any(
            _sentence_in_field(sent, stand) or sent.rstrip(".") == stand.rstrip(".")
            for stand in stand_ins
        )
        for sent in sentences
    )


def should_hold_automerge(
    drops: list[str],
    narrative: dict | None,
    leftover: list[str] | None = None,
    corrections: list[str] | None = None,
    schedule=None,
    missing_headline: bool = False,
    *,
    hold_only_sentinels=None,
    headline_or_lede_touched: bool | None = None,
    orphans: list[str] | None = None,
    before: dict | None = None,
) -> bool:
    """Hold leftover, noisy salvage, headline/lede drops, or a thin remainder.

    K3 (drops-only) is relaxed: a clean remainder ships after body drops.
    A10/J4: any drop or correction touching the headline or lede holds, even
    one. K4 body corrections ship. K2d hold-only sentinels still hold (J1
    flags them). A12 flexes the word floor for drop-reduced clean remainders.
    """
    if review_requires_human(narrative):
        return True
    if hard_leftover_texts(leftover):
        return True
    if any(is_hold_only_sentinel(item) for item in leftover or []):
        return True
    if hold_only_sentinels:
        return True
    if drop_ceiling_exceeded(drops):
        return True
    source = before if before is not None else narrative
    touched = headline_or_lede_touched
    if touched is None:
        touched = copy_touches_headline_or_lede(
            list(drops or []) + list(corrections or []),
            source,
        )
    if touched:
        return True
    if missing_headline:
        return True
    if not str((narrative or {}).get("headline") or "").strip():
        return True
    if not lede_paragraph(source):
        return True
    if only_safe_score_lede_content(narrative):
        return True
    if _offseason_while_slate_open(narrative, schedule):
        return True
    if _playoff_next_unknown(narrative, schedule):
        return True
    floor = publish_word_floor(
        drops,
        leftover,
        orphans=orphans,
        hold_only_sentinels=hold_only_sentinels,
        headline_or_lede_touched=bool(touched),
    )
    return edition_word_count(narrative) < floor


def repair_publish_blockers(
    leftover: list[str],
    repaired: dict | None,
    orphans: list[str] | None = None,
    *,
    before: dict | None = None,
) -> list[str]:
    """Reasons a salvage cannot publish. Empty means the leftover copy is live.

    Analysis sentences and drop count are not blockers. A full edition
    that started at or above OFFLINE_WORD_FLOOR must still clear it
    after the drops. Thin drafts that were already under the floor are
    not failed for length here — leftover ESPN disagreements still are.
    """
    if leftover:
        return [
            "Chiefs Narrative fact-check failed after repair: "
            + "; ".join(leftover)
            + ". Refusing to publish a review that disagrees with ESPN."
        ]
    after_count = edition_word_count(repaired)
    before_count = (
        edition_word_count(before) if before is not None else after_count
    )
    if before_count >= OFFLINE_WORD_FLOOR and after_count < OFFLINE_WORD_FLOOR:
        return [
            "Chiefs Narrative fact-check repair left "
            f"{after_count} words; floor is {OFFLINE_WORD_FLOOR}."
        ]
    if orphans:
        return [
            "Chiefs Narrative fact-check left fragments after repair: "
            + "; ".join(orphans)
        ]
    return []


def dropped_sentences(before, after) -> list[str]:
    """Sentences present in ``before`` that are gone after a repair."""
    old = _split_sentences(edition_text(before))
    new = {s.strip() for s in _split_sentences(edition_text(after))}
    out = []
    seen: set[str] = set()
    for sentence in old:
        key = sentence.strip()
        if not key or key in new or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out
