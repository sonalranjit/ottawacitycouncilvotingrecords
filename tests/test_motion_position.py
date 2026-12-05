"""Motions keep the order they appear in within an agenda item in the minutes.

Most motions have no motion_number, and motion_id is a content hash, so
motion_position is the only record of their order.
"""

import json

import duckdb
import pytest

from ottawa_city_scraper import export_web_data
from ottawa_city_scraper.db import upsert
from ottawa_city_scraper.db.connection import prepare_export_connection
from ottawa_city_scraper.db.schema import create_tables
from ottawa_city_scraper.load_parquet import load_parquet

DATE = "2026-05-19"
TERMS = [{"slug": "2022-2026", "label": "2022–2026", "start": "2022-11-15", "end": "2026-11-14"}]
# Unnumbered motions in document order. Their motion_id hashes don't sort in
# this order, so the export test fails if motion_position is ignored.
TEXTS = ["Receive the report", "Amend clause 2", "Refer to committee", "Approve as amended", "Direct staff"]


def _motion(text: str) -> dict:
    return {"motion_number": "", "motion_moved_by": "A. Lovelace", "motion_text": text, "motion_result": "Carried"}


def _scraped() -> dict:
    return {
        "source_url": "https://example.test/Meeting.aspx?Id=m1",
        "meeting_number": 1,
        "meeting_date": DATE,
        "present_attendees": [],
        "absent_attendees": [],
        "agenda_items": {
            "agenda_items": [
                {
                    "agenda_item_number": "1.",
                    "title": "Reports",
                    "motions": [_motion(t) for t in TEXTS],
                    "sub_agendas_items": [
                        {"agenda_item_number": "1.1", "title": "Sub", "motions": [_motion("Sub B"), _motion("Sub A")]},
                    ],
                }
            ]
        },
    }


@pytest.fixture
def con():
    con = duckdb.connect(":memory:")
    create_tables(con)
    upsert.insert_meeting(con, "m1", {"name": "City Council"}, _scraped())
    yield con
    con.close()


def test_motion_position_follows_document_order_per_item(con):
    rows = con.execute(
        """
        SELECT ai.agenda_item_number, m.motion_text, m.motion_position
        FROM motions m JOIN agenda_items ai USING (item_id)
        ORDER BY ai.agenda_item_number, m.motion_position
        """
    ).fetchall()
    assert rows == [("1.", t, i) for i, t in enumerate(TEXTS)] + [("1.1", "Sub B", 0), ("1.1", "Sub A", 1)]


def test_hash_order_differs_from_document_order(con):
    """Guards the next test: without motion_position the fallback order would be wrong."""
    by_id = [r[0] for r in con.execute(
        "SELECT motion_text FROM motions WHERE motion_text IN ? ORDER BY motion_id", [TEXTS]
    ).fetchall()]
    assert by_id != TEXTS


def test_date_export_lists_motions_in_document_order(con, tmp_path):
    prepare_export_connection(con)
    export_web_data.export_date_file(con, DATE, tmp_path, "ottawa", TERMS)
    data = json.loads((tmp_path / "dates" / f"{DATE}.json").read_text())
    items = data["meetings"][0]["agenda_items"]
    assert [i["agenda_item_number"] for i in items] == ["1.", "1.1"]
    assert [m["motion_text"] for m in items[0]["motions"]] == TEXTS
    assert [m["motion_text"] for m in items[1]["motions"]] == ["Sub B", "Sub A"]


def test_export_works_on_database_without_motion_position(tmp_path):
    """The deploy may export a database the scraper hasn't migrated yet, read-only."""
    db = tmp_path / "old.duckdb"
    con = duckdb.connect(str(db))
    create_tables(con)
    upsert.insert_meeting(con, "m1", {"name": "City Council"}, _scraped())
    con.execute("ALTER TABLE motions DROP COLUMN motion_position")
    con.close()

    con = duckdb.connect(str(db), read_only=True)
    prepare_export_connection(con)
    export_web_data.export_date_file(con, DATE, tmp_path, "ottawa", TERMS)
    data = json.loads((tmp_path / "dates" / f"{DATE}.json").read_text())
    assert sorted(m["motion_text"] for m in data["meetings"][0]["agenda_items"][0]["motions"]) == sorted(TEXTS)
    con.close()


def test_load_parquet_accepts_runs_written_before_motion_position(con, tmp_path):
    parquet_dir = tmp_path / "parquet"
    parquet_dir.mkdir()
    con.execute(
        f"COPY (SELECT * EXCLUDE (motion_position) FROM motions) TO '{parquet_dir / 'motions.parquet'}' (FORMAT parquet)"
    )
    target = duckdb.connect(":memory:")
    create_tables(target)
    load_parquet(tmp_path, target)
    assert target.execute("SELECT count(*), count(motion_position) FROM motions").fetchone() == (len(TEXTS) + 2, 0)
