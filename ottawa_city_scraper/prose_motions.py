"""Motions typed as plain text in the minutes.

Most bodies enter motions in eScribe's motion form, which renders as structured
AgendaItemMotion elements. The Ottawa Public Library Board types them into the
item's description and minutes instead:

    MOTION OPL 20261208/8
    Moved by Vice-Chair Kathy Fisher:
    That the Ottawa Public Library Board:
      1. Receive this report for information; and,
      2. Approve the recommendations.
    Results: Received and Carried

parse_prose_motions() turns those blocks into the same dicts that
meeting_minutes_scraper.parse_agenda_item_motions() returns.
"""

import re

from bs4 import Comment, NavigableString, Tag

_BLOCK_TAGS = {
    "p", "div", "ol", "ul", "li", "table", "tbody", "thead", "tr", "td", "th",
    "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "br", "hr",
}

# "MOTION OPL 20261208/8", "MOTION No OPL 20230509/5"
_HEADING_RE = re.compile(r"^MOTION\s+(?:No\.?\s+)?([A-Z]+\s*\d+/\d+)$")
# An unnumbered caption above or below the heading: "MOTION TO ELECT A VICE-CHAIR PRO TEM"
_CAPTION_RE = re.compile(r"^MOTIONS?\s+[^a-z]+$")
_MOVED_RE = re.compile(r"^Moved by\s+(.+?)(?:\s+and\s+seconded by\s+(.+?))?\s*:?$", re.IGNORECASE)
_RESULT_RE = re.compile(r"^R[ée]sult(?:at)?s?\s*:\s*(.*)$", re.IGNORECASE)
_OUTCOME_RE = re.compile(
    r"^(?:carried|received|approved|adopted|lost|defeated|tabled|deferred|referred|withdrawn|reçu|adopté)\b",
    re.IGNORECASE,
)
# "For (6): Chair M. Luloff, ... and H.A. Slack" / "Against: (1): Trustee A. Smith"
_VOTE_RE = re.compile(r"^(For|Against)\s*:?\s*\((\d+)\)\s*:?\s*(.*)$", re.IGNORECASE)
# Text typed between a motion and its result that isn't part of the motion.
_ASIDE_RE = re.compile(
    r"^(?:Notes?\s*:|Direction to staff\s*:|(?:Written )?correspondence (?:was|were)\b)", re.IGNORECASE
)
_RESOLUTION_RE = re.compile(r"^(?:that|whereas|therefore|be it (?:further )?resolved)\b", re.IGNORECASE)
_DISSENT_LINE_RE = re.compile(r"^Dissents?\b", re.IGNORECASE)
_NOTED_DISSENT_RE = re.compile(
    r"\bnoted (?:a )?dissent from\s+((?:(?:Trustee|Member|Councillor|Vice-Chair|Chair)\s+)?"
    r"[A-Z][\w.'’-]*(?:\s+[A-Z][\w.'’-]*)*)"
)
_VOTER_TITLE_RE = re.compile(r"^(?:and\s+)?(?:(?:Vice-Chair|Chair|Trustees?|Members?|Councillors?|Mayor)\s+)?")


def text_blocks(element: Tag) -> list[str]:
    """The element's non-empty lines of text in document order, list items included."""
    blocks: list[str] = []
    inline: list[str] = []

    def flush() -> None:
        # Word-pasted minutes are full of zero-width and non-breaking spaces.
        text = " ".join(re.sub(r"[​‌‍﻿]", "", "".join(inline)).split())
        inline.clear()
        if text:
            blocks.append(text)

    def walk(node: Tag) -> None:
        for child in node.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                inline.append(str(child))
            elif child.name in _BLOCK_TAGS:
                flush()
                walk(child)
                flush()
            else:
                walk(child)

    walk(element)
    flush()
    return blocks


def _clean_mover(raw: str | None) -> str:
    """Drop the "Trustee" title and any role in brackets, so councillors resolve by name."""
    name = re.sub(r"\s*\([^)]*\)\s*$", "", raw or "")
    return re.sub(r"^Trustee\s+", "", name).strip()


def _split_voters(raw: str) -> list[str]:
    names = (_VOTER_TITLE_RE.sub("", part.strip()) for part in re.split(r",|\s+and\s+", raw))
    return [name.strip().rstrip(".") for name in names if name.strip()]


def _resolution_before(blocks: list[str]) -> tuple[list[str], str, str]:
    """(text, mover, seconder) of the unnumbered resolution that ends `blocks`, if there is one."""
    start = next((i for i, b in enumerate(blocks) if _RESOLUTION_RE.match(b)), None)
    if start is None:
        return [], "", ""
    moved = _MOVED_RE.match(blocks[start - 1]) if start else None
    return (
        blocks[start:],
        _clean_mover(moved.group(1)) if moved else "",
        _clean_mover(moved.group(2)) if moved else "",
    )


def _new_motion(number: str = "", text: list[str] | None = None, mover: str = "", seconder: str = "") -> dict:
    return {
        "premotion_text": "",
        "motion_number": number,
        "motion_moved_by": mover,
        "motion_seconded_by": seconder,
        "motion_text": text or [],
        "motion_votes": {},
        "dissent_voters": [],
        "motion_result": "",
        "post_motion_text": "",
    }


def parse_prose_motions(blocks: list[str]) -> list[dict]:
    """Parse the motions in an agenda item's text blocks (see text_blocks()).

    A motion starts at a numbered "MOTION" heading and ends at its "Results:"
    line. A result with no heading is a motion too: confirmations of minutes are
    recorded as just "Results: Carried", and have no motion text.
    """
    motions: list[dict] = []
    current: dict | None = None  # motion whose result hasn't been reached
    in_aside = False
    loose: list[str] = []  # blocks since the last motion ended
    awaiting_result: dict | None = None  # "Results:" was alone on its line
    # First line of each motion moved before the current heading -> its "Moved by" match.
    introduced: dict[str, re.Match] = {}

    for block in blocks:
        if awaiting_result is not None:
            target, awaiting_result = awaiting_result, None
            if _OUTCOME_RE.match(block):
                target["motion_result"] = block
                continue

        heading = _HEADING_RE.match(block)
        if heading:
            moved = _MOVED_RE.match(loose[-1]) if loose else None
            current = _new_motion(
                heading.group(1),
                mover=_clean_mover(moved.group(1)) if moved else "",
                seconder=_clean_mover(moved.group(2)) if moved else "",
            )
            introduced = {text: m for line, text in zip(loose, loose[1:]) if (m := _MOVED_RE.match(line))}
            motions.append(current)
            in_aside = False
            loose = []
            continue

        result = _RESULT_RE.match(block)
        if result:
            outcome = result.group(1).strip()
            if current is None:
                if not _OUTCOME_RE.match(outcome):
                    loose.append(block)
                    continue
                current = _new_motion("", *_resolution_before(loose))
                motions.append(current)
            current["motion_result"] = outcome
            if not outcome:
                awaiting_result = current
            current = None
            loose = []
            continue

        if current is None:
            loose.append(block)
            # Dissent is noted after the result. It goes in the result, as the
            # minutes don't say how everyone else voted.
            noted = _NOTED_DISSENT_RE.search(block)
            note = block if _DISSENT_LINE_RE.match(block) else f"Dissent: {noted.group(1)}" if noted else ""
            if note and motions and motions[-1]["motion_result"]:
                motions[-1]["motion_result"] += f" ({note})"
            continue

        vote = _VOTE_RE.match(block)
        if vote:
            current["motion_votes"][vote.group(1).lower()] = {
                "councillors": _split_voters(vote.group(3)),
                "count": int(vote.group(2)),
            }
            continue

        moved = _MOVED_RE.match(block)
        if moved and not current["motion_text"]:
            current["motion_moved_by"] = _clean_mover(moved.group(1))
            current["motion_seconded_by"] = _clean_mover(moved.group(2))
            continue

        if _ASIDE_RE.match(block):
            in_aside = True
        if in_aside or _CAPTION_RE.match(block):
            continue
        # A motion can be moved and discussed first, then repeated under its number.
        # Only the same wording counts: an earlier mover may have moved an amendment.
        if not current["motion_text"] and not current["motion_moved_by"] and block in introduced:
            current["motion_moved_by"] = _clean_mover(introduced[block].group(1))
            current["motion_seconded_by"] = _clean_mover(introduced[block].group(2))
        current["motion_text"].append(block)

    for motion in motions:
        motion["motion_text"] = "\n".join(motion["motion_text"])
    return motions
