import hashlib
import json
import logging
from typing import Any

import duckdb

from ..terms import COUNCILLORS_JSON, current_term, latest_term_entry, load_terms, membership_windows

logger = logging.getLogger(__name__)


def _hash(*parts: str) -> str:
    """Stable MD5 hex digest used as a surrogate key."""
    key = "|".join(parts)
    return hashlib.md5(key.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Councillors
# ---------------------------------------------------------------------------

def seed_councillors(con: duckdb.DuckDBPyConnection) -> None:
    """Load terms and councillors from the reference JSON into the DB (idempotent).

    The councillors table holds one row per person, with title/ward from the most
    recent term they served; per-term roles go in councillor_terms.
    """
    councillors = json.loads(COUNCILLORS_JSON.read_text(encoding="utf-8"))
    municipalities = {c.get("municipality", "ottawa") for c in councillors}
    terms_by_municipality = {m: load_terms(m) for m in municipalities}
    all_terms = [t for terms in terms_by_municipality.values() for t in terms]
    for t in all_terms:
        con.execute(
            "INSERT OR REPLACE INTO terms (slug, municipality, label, start_date, end_date) VALUES (?, ?, ?, ?, ?)",
            [t["slug"], t.get("municipality", "ottawa"), t["label"], t["start"], t["end"]],
        )

    for c in councillors:
        municipality = c.get("municipality", "ottawa")
        terms = terms_by_municipality[municipality]
        current = current_term(terms) if terms else ""
        latest = latest_term_entry(c, terms)
        con.execute(
            """
            INSERT OR REPLACE INTO councillors
                (full_name, municipality, first_name, last_name, first_name_initial,
                 title, ward_number, ward_name, telephone, fax, email, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                c.get("full_name", ""),
                municipality,
                c.get("first_name", ""),
                c.get("last_name", ""),
                c.get("first_name_initial", ""),
                latest.get("title", ""),
                latest.get("ward_number", ""),
                latest.get("ward_name", ""),
                c.get("telephone", ""),
                c.get("fax", ""),
                c.get("email", ""),
                any(e["term"] == current for e in c.get("terms", [])),
            ],
        )
        windows = {slug: (start, end) for slug, start, end in membership_windows(c, terms)}
        for entry in c.get("terms", []):
            if entry["term"] not in windows:
                continue
            start, end = windows[entry["term"]]
            con.execute(
                """
                INSERT OR REPLACE INTO councillor_terms
                    (full_name, municipality, term_slug, title, ward_number, ward_name, start_date, end_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [c.get("full_name", ""), municipality, entry["term"], entry.get("title", ""),
                 entry.get("ward_number", ""), entry.get("ward_name", ""), start, end],
            )
    logger.info("Seeded %d terms and %d councillors", len(all_terms), len(councillors))


# ---------------------------------------------------------------------------
# Meeting + all child records
# ---------------------------------------------------------------------------

def insert_meeting(
    con: duckdb.DuckDBPyConnection,
    meeting_id: str,
    calendar_meeting: dict[str, Any],
    scraped_minutes: dict[str, Any],
    municipality: str = "ottawa",
) -> None:
    """
    Upsert a meeting and all its child records (attendance, agenda items,
    motions, votes).  Safe to call multiple times for the same meeting.
    """
    con.execute(
        """
        INSERT OR REPLACE INTO meetings
            (meeting_id, municipality, meeting_number, meeting_date, meeting_start_time,
             meeting_location, meeting_name, meeting_type, source_url)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            meeting_id,
            municipality,
            scraped_minutes.get("meeting_number"),
            scraped_minutes.get("meeting_date"),
            scraped_minutes.get("meeting_start_time"),
            scraped_minutes.get("meeting_location"),
            calendar_meeting.get("name"),
            calendar_meeting.get("meeting_type"),
            scraped_minutes.get("source_url") or scraped_minutes.get("source"),
        ],
    )

    _insert_attendance(con, meeting_id, scraped_minutes)

    agenda_items_data = scraped_minutes.get("agenda_items", {})
    items = agenda_items_data.get("agenda_items", []) if isinstance(agenda_items_data, dict) else []
    for item in items:
        _insert_agenda_item(con, meeting_id, item)

    logger.info("Upserted meeting %s (%s)", meeting_id, calendar_meeting.get("name"))


def delete_meeting_children(con: duckdb.DuckDBPyConnection, meeting_id: str) -> None:
    """
    Delete all child records of a meeting ahead of a --rescrape re-insert, so
    stale rows can't survive if a deterministic ID changed. motion_ai_enrichment
    is deliberately kept (joined by motion_id, repopulated by stable hashes).
    """
    con.execute(
        """
        DELETE FROM votes
        WHERE motion_id IN (SELECT motion_id FROM motions WHERE meeting_id = ?)
        """,
        [meeting_id],
    )
    con.execute("DELETE FROM motions WHERE meeting_id = ?", [meeting_id])
    con.execute(
        """
        DELETE FROM agenda_item_attachments
        WHERE item_id IN (SELECT item_id FROM agenda_items WHERE meeting_id = ?)
        """,
        [meeting_id],
    )
    con.execute("DELETE FROM agenda_items WHERE meeting_id = ?", [meeting_id])
    con.execute("DELETE FROM meeting_attendance WHERE meeting_id = ?", [meeting_id])


def replace_meeting(
    con: duckdb.DuckDBPyConnection,
    meeting_id: str,
    calendar_meeting: dict[str, Any],
    scraped_minutes: dict[str, Any],
    municipality: str = "ottawa",
) -> None:
    """
    Replace a stored meeting with freshly scraped data in one transaction:
    delete its child records, then re-insert. If anything fails the stored
    meeting is left exactly as it was, so callers must scrape *before* calling
    this rather than deleting first and hoping the fetch succeeds.
    """
    con.begin()
    try:
        delete_meeting_children(con, meeting_id)
        insert_meeting(con, meeting_id, calendar_meeting, scraped_minutes, municipality)
        con.commit()
    except Exception:
        con.rollback()
        raise


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _insert_attendance(
    con: duckdb.DuckDBPyConnection,
    meeting_id: str,
    scraped_minutes: dict[str, Any],
) -> None:
    for name in scraped_minutes.get("present_attendees", []):
        if name:
            con.execute(
                """
                INSERT OR REPLACE INTO meeting_attendance (meeting_id, councillor_name, status)
                VALUES (?, ?, 'present')
                """,
                [meeting_id, name],
            )
    for name in scraped_minutes.get("absent_attendees", []):
        if name:
            con.execute(
                """
                INSERT OR REPLACE INTO meeting_attendance (meeting_id, councillor_name, status)
                VALUES (?, ?, 'absent')
                """,
                [meeting_id, name],
            )


def _insert_agenda_item(
    con: duckdb.DuckDBPyConnection,
    meeting_id: str,
    item: dict[str, Any],
) -> None:
    agenda_item_number = item.get("agenda_item_number", "")
    title = item.get("title", "")
    item_id = _hash(meeting_id, agenda_item_number, title)

    con.execute(
        """
        INSERT OR REPLACE INTO agenda_items
            (item_id, meeting_id, agenda_item_number, title, description, minutes)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            item_id,
            meeting_id,
            agenda_item_number,
            title,
            item.get("description", ""),
            item.get("minutes", ""),
        ],
    )

    for attachment in item.get("attachments", []):
        url = attachment.get("link", "")
        title = attachment.get("attachment_title", "")
        if url:
            con.execute(
                """
                INSERT OR REPLACE INTO agenda_item_attachments (item_id, url, attachment_title)
                VALUES (?, ?, ?)
                """,
                [item_id, url, title],
            )

    # The parser returns motions in document order; keep that order.
    for position, motion in enumerate(item.get("motions", [])):
        _insert_motion(con, meeting_id, item_id, motion, position)

    # Recurse into sub-items (nested agenda structure)
    for sub_item in item.get("sub_agendas_items", []):
        _insert_agenda_item(con, meeting_id, sub_item)


def _canonical_councillor_name(con: duckdb.DuckDBPyConnection, raw_name: str) -> str:
    """Resolve a voter name to the canonical first_name_initial format.

    Some meetings list voters as full names (e.g. 'Isabelle Skalski') while others
    use the initial format ('I. Skalski').  Normalising at insert time keeps the
    votes table consistent so the export query (WHERE councillor_name = initial)
    always finds the right rows.

    Matches on first_name_initial first (already canonical), then full_name.
    Falls back to raw_name if no councillor is found.
    """
    row = con.execute(
        """
        SELECT first_name_initial
        FROM councillors
        WHERE first_name_initial = ?
           OR full_name = ?
        LIMIT 1
        """,
        [raw_name, raw_name],
    ).fetchone()
    return row[0] if row else raw_name


def _reconstruct_dissent_votes(
    con: duckdb.DuckDBPyConnection,
    meeting_id: str,
    dissenters: list[str],
) -> dict[str, Any]:
    """
    Build a for/against vote dict from dissent-only notation.

    Attendance has already been inserted before motions are processed, so we can
    join meeting_attendance with councillors to get the initial-format names that
    match what the structured MotionVoters tables produce.
    """
    # Join on full_name first; fall back to matching on last name alone to handle
    # councillors whose HTML attendance name differs from the reference full_name
    # (e.g. "Matt Luloff" in HTML vs "Matthew Luloff" in the reference data).
    # Last names are unique within a term, so candidates are limited to councillors
    # whose term membership covers the meeting date (the councillors table holds
    # every term's roster). Councillors with no councillor_terms rows are not limited.
    rows = con.execute(
        """
        SELECT c.first_name_initial
        FROM meeting_attendance ma
        JOIN councillors c
          ON ma.councillor_name = c.full_name
          OR SPLIT_PART(ma.councillor_name, ' ', 2) = SPLIT_PART(c.full_name, ' ', 2)
        WHERE ma.meeting_id = ? AND ma.status = 'present'
          AND (
            NOT EXISTS (
                SELECT 1 FROM councillor_terms ct
                WHERE ct.full_name = c.full_name AND ct.municipality = c.municipality
            )
            OR EXISTS (
                SELECT 1 FROM councillor_terms ct
                JOIN meetings mt ON mt.meeting_id = ma.meeting_id
                WHERE ct.full_name = c.full_name AND ct.municipality = c.municipality
                  AND CAST(mt.meeting_date AS DATE) BETWEEN ct.start_date AND ct.end_date
            )
          )
        """,
        [meeting_id],
    ).fetchall()
    present_initials = [r[0] for r in rows]
    for_voters = [name for name in present_initials if name not in dissenters]
    return {
        "for": {"councillors": for_voters, "count": len(for_voters)},
        "against": {"councillors": dissenters, "count": len(dissenters)},
    }


def _insert_motion(
    con: duckdb.DuckDBPyConnection,
    meeting_id: str,
    item_id: str,
    motion: dict[str, Any],
    position: int | None = None,
) -> None:
    motion_number = motion.get("motion_number", "")
    motion_text = motion.get("motion_text", "")
    motion_id = _hash(item_id, motion_number, motion.get("motion_moved_by", ""), motion_text[:100])

    motion_votes = motion.get("motion_votes", {})
    dissent_voters = motion.get("dissent_voters", [])
    if motion_votes:
        vote_kind = "recorded"
    elif dissent_voters:
        vote_kind = "dissent"
    else:
        vote_kind = "none"
    if not motion_votes and dissent_voters:
        motion_votes = _reconstruct_dissent_votes(con, meeting_id, dissent_voters)
    for_data = motion_votes.get("for", {})
    against_data = motion_votes.get("against", {})

    con.execute(
        """
        INSERT OR REPLACE INTO motions
            (motion_id, item_id, meeting_id, motion_number, motion_moved_by,
             motion_seconded_by, motion_text, motion_result, for_count, against_count,
             vote_kind, motion_position)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            motion_id,
            item_id,
            meeting_id,
            motion_number,
            motion.get("motion_moved_by", ""),
            motion.get("motion_seconded_by", ""),
            motion_text,
            motion.get("motion_result", ""),
            for_data.get("count", 0),
            against_data.get("count", 0),
            vote_kind,
            position,
        ],
    )

    for name in for_data.get("councillors", []):
        if name:
            con.execute(
                """
                INSERT OR REPLACE INTO votes (motion_id, councillor_name, vote)
                VALUES (?, ?, 'for')
                """,
                [motion_id, _canonical_councillor_name(con, name)],
            )

    for name in against_data.get("councillors", []):
        if name:
            con.execute(
                """
                INSERT OR REPLACE INTO votes (motion_id, councillor_name, vote)
                VALUES (?, ?, 'against')
                """,
                [motion_id, _canonical_councillor_name(con, name)],
            )
