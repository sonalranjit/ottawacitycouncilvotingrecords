"""Motions typed as text in the minutes (Ottawa Public Library Board).

The HTML mirrors real Library Board minutes, trimmed. No network.
"""

import xml.etree.ElementTree as ET

import duckdb
import pytest

from ottawa_city_scraper import export_web_data
from ottawa_city_scraper.db import upsert
from ottawa_city_scraper.db.connection import prepare_export_connection
from ottawa_city_scraper.db.schema import create_tables
from ottawa_city_scraper.meeting_minutes_scraper import parse_minutes_html


def _page(minutes: str = "", description: str = "", motions: str = "") -> str:
    rows = ""
    if description:
        rows += f'<div class="AgendaItemContentRow"><div class="AgendaItemDescription RichText">{description}</div></div>'
    if minutes:
        rows += f'<div class="AgendaItemContentRow"><div class="AgendaItemMinutes RichText">{minutes}</div></div>'
    if motions:
        rows += f'<div class="AgendaItemContentRow"><ul class="AgendaItemMotions">{motions}</ul></div>'
    return f"""
    <html><head><title>Ottawa Public Library Board</title></head><body>
    <header class="AgendaHeader"><div class="AgendaHeaderDetailsTable">
      <div class="AgendaMeetingTime"><time datetime="2026-12-08">December 8</time></div>
    </div></header>
    <div class="AgendaItems"><div class="AgendaItemContainer"><div class="AgendaItem">
      <div class="AgendaItemCounter">10.1</div><div class="AgendaItemTitle">A report</div>{rows}
    </div></div></div></body></html>"""


def _motions(**kwargs) -> list[dict]:
    parsed = parse_minutes_html(_page(**kwargs), source="test")
    return parsed["agenda_items"]["agenda_items"][0]["motions"]


def _heading(number: str) -> str:
    return f'<p style="text-align:center;"><strong>MOTION OPL {number}</strong></p>'


def test_basic_motion_after_discussion():
    [motion] = _motions(minutes=f"""
        <p>The Chair thanked staff. There being no further discussion, the report was RECEIVED.</p>
        {_heading("20261208/4")}
        <p><strong>That the Board approve the rescheduling of its meeting.</strong></p>
        <p>Results: Carried</p>""")
    assert motion["motion_number"] == "OPL 20261208/4"
    assert motion["motion_text"] == "That the Board approve the rescheduling of its meeting."
    assert motion["motion_result"] == "Carried"
    assert motion["motion_moved_by"] == ""
    assert motion["motion_votes"] == {}


def test_list_clauses_are_kept():
    [motion] = _motions(minutes=f"""
        {_heading("20261208/5")}
        <p><strong>That the Board:</strong></p>
        <ol><li><strong>Receive this <em>report</em>; and,</strong></li>
            <li>​Approve:<ul><li>the plan</li></ul></li></ol>
        <p>Results: Received and Carried</p>""")
    assert motion["motion_text"].split("\n") == ["That the Board:", "Receive this report; and,", "Approve:", "the plan"]
    assert motion["motion_result"] == "Received and Carried"


def test_several_motions_in_one_item():
    motions = _motions(minutes=f"""
        <p>Note: The In Camera meeting began 5:40 pm.</p>
        {_heading("20261208/9")}<p>Moved by Vice-Chair Kathy Fisher:</p>
        <p>That the Board resolve to move In Camera.</p><p>Results: Carried</p>
        <p>Upon resuming in open session, the Board moved the following:</p>
        {_heading("20261208/10")}<p>Moved by Trustee Rawlson King and seconded by Trustee Catherine Kitts:</p>
        <p>That the Board approve the rating.</p><p>Results: Received</p>""")
    assert [
        (m["motion_number"], m["motion_moved_by"], m["motion_seconded_by"], m["motion_text"], m["motion_result"])
        for m in motions
    ] == [
        ("OPL 20261208/9", "Vice-Chair Kathy Fisher", "", "That the Board resolve to move In Camera.", "Carried"),
        ("OPL 20261208/10", "Rawlson King", "Catherine Kitts", "That the Board approve the rating.", "Received"),
    ]


@pytest.mark.parametrize("heading", ["MOTION No OPL 20230509/5", "​MOTION\xa0OPL 20230509/5"])
def test_heading_variants(heading):
    [motion] = _motions(minutes=f"<p>{heading}</p><p>That X.</p><p>Result: Carried</p>")
    assert (motion["motion_number"], motion["motion_text"]) == ("OPL 20230509/5", "That X.")
    assert motion["motion_result"] == "Carried"


def test_result_on_the_line_after_its_label():
    [motion] = _motions(minutes=f"{_heading('20261208/7')}<p>That X.</p><p>Results:</p><p>Received</p><p>Thanks.</p>")
    assert (motion["motion_text"], motion["motion_result"]) == ("That X.", "Received")


def test_unnumbered_caption_is_not_motion_text():
    caption = "<p>MOTION REQUIRING SUSPENSIONS OF THE RULES OF PROCEDURE</p>"
    for minutes in (f"{caption}{_heading('20261208/1')}", f"{_heading('20261208/1')}{caption}"):
        [motion] = _motions(minutes=f"{minutes}<p>Moved by Jessica Bradley:</p><p>That X.</p><p>Results: Carried</p>")
        assert (motion["motion_text"], motion["motion_moved_by"]) == ("That X.", "Jessica Bradley")


def test_mover_named_before_the_discussion():
    motions = _motions(minutes=f"""
        <p>Moved by Member Catherine Kitts (Chair, Facilities, Finance and Risk Standing Committee)</p>
        <p>WHEREAS fees rose;</p><p>The motion was carried as presented.</p>
        {_heading("20261110/8")}<p>WHEREAS fees rose;</p><p>Results: Carried</p>
        {_heading("20261110/9")}<p>That X.</p><p>Results: Carried</p>""")
    assert [(m["motion_text"], m["motion_moved_by"]) for m in motions] == [
        ("WHEREAS fees rose;", "Member Catherine Kitts"),
        ("That X.", ""),
    ]


def test_mover_of_an_amendment_is_not_credited_with_the_motion():
    [motion] = _motions(minutes=f"""
        <p>Moved by Trustee Harvey A. Slack:</p><p>That the Board endorse the instruments.</p><p>CARRIED</p>
        {_heading("20250610/4")}<p>That the Board:</p><ol><li>Approve the identity.</li></ol>
        <p>Results: Carried, as amended</p>""")
    assert motion["motion_moved_by"] == ""
    assert motion["motion_result"] == "Carried, as amended"


def test_mover_directly_above_the_heading():
    [motion] = _motions(minutes=f"""<p>Moved by Vice-Chair Kathy Fisher:</p>{_heading("20250513/8")}
        <p>That X.</p><p>Results: Carried</p>""")
    assert motion["motion_moved_by"] == "Vice-Chair Kathy Fisher"


@pytest.mark.parametrize("aside", [
    "<p>Note: The motion was moved at 5:36 pm.</p>",
    "<p>Correspondence was received by a resident.</p>",
    "<p>Written correspondence was submitted by the following, as noted:</p><ul><li>A resident</li></ul>",
])
def test_asides_before_the_result_are_not_motion_text(aside):
    [motion] = _motions(minutes=f"{_heading('20261013/6')}<p>That X.</p>{aside}<p>Results: Carried</p>")
    assert (motion["motion_text"], motion["motion_result"]) == ("That X.", "Carried")


def test_motion_without_a_result_is_kept():
    [motion] = _motions(minutes=f"""{_heading("20231205/4")}<p>That X.</p>
        <p>Direction to staff:</p><p>That staff remove Greenboro branch.</p>""")
    assert (motion["motion_text"], motion["motion_result"]) == ("That X.", "")


def test_confirmation_of_minutes_is_a_motion_without_text():
    [motion] = _motions(minutes="<p>Results: Carried</p>")
    assert (motion["motion_number"], motion["motion_text"], motion["motion_result"]) == ("", "", "Carried")


def test_motion_in_description_with_result_in_minutes():
    [numbered] = _motions(
        description=f"<div>{_heading('20230411/8')}<p>Moved by Vice-Chair Fisher:</p><br/><p>THAT, the Board resolve.</p></div>",
        minutes="<p>Results: Carried</p>",
    )
    assert numbered["motion_number"] == "OPL 20230411/8"
    assert (numbered["motion_text"], numbered["motion_result"]) == ("THAT, the Board resolve.", "Carried")

    [unnumbered] = _motions(
        description="<p>Note: The meeting began 5:55 pm.</p><p>That the Board resolve.</p>",
        minutes="<p>Results: Carried</p>",
    )
    assert (unnumbered["motion_text"], unnumbered["motion_result"]) == ("That the Board resolve.", "Carried")


def test_typed_roll_call():
    [motion] = _motions(minutes=f"""
        {_heading("20250311/4")}<p>That X.</p>
        <p>For (6): Chair M. Luloff, Vice-Chair K. Fisher, Trustees M.R. Brown, R. King, C. Kitts, and H.A. Slack</p>
        <p>Against: (1): Trustee A. Smith</p>
        <p>Results: Received and Carried (5 to 1)</p>""")
    assert motion["motion_text"] == "That X."
    assert motion["motion_votes"] == {
        "for": {"councillors": ["M. Luloff", "K. Fisher", "M.R. Brown", "R. King", "C. Kitts", "H.A. Slack"], "count": 6},
        "against": {"councillors": ["A. Smith"], "count": 1},
    }


@pytest.mark.parametrize("note, expected", [
    ("Dissent: Trustee Riley Brockington", "Carried (Dissent: Trustee Riley Brockington)"),
    (
        "Although initially carried on consent, Chair Luloff subsequently noted dissent from "
        "Trustee Adam Smith at approximately 5:45 pm.",
        "Carried (Dissent: Trustee Adam Smith)",
    ),
])
def test_dissent_is_noted_in_the_result(note, expected):
    [motion] = _motions(minutes=f"{_heading('20250211/3')}<p>That X.</p><p>Results: Carried</p><p>{note}</p>")
    assert motion["motion_result"] == expected
    assert motion["dissent_voters"] == []


@pytest.mark.parametrize("minutes", [
    "<p>There were no Inquiries.</p>",
    "<p>The motion was carried. Recorded votes and dissents are draft.</p>",
    "<p>Results: 2022 survey of residents</p>",
    "<p>Be It Resolved that the meeting be adjourned at 7:02 pm.</p>",
    "<p>MOTION TO ELECT A VICE-CHAIR</p>",
])
def test_ordinary_minutes_have_no_motions(minutes):
    assert _motions(minutes=minutes) == []


def test_structured_motions_take_precedence():
    structured = """<li class="AgendaItemMotion"><div class="MotionText"><p>That Council approve.</p></div>
        <div class="MotionResult">Carried</div></li>"""
    typed = f"{_heading('20261208/4')}<p>That X.</p><p>Results: Received</p>"
    [motion] = _motions(minutes=typed, motions=structured)
    assert (motion["motion_text"], motion["motion_result"]) == ("That Council approve.", "Carried")


def test_blank_structured_motion_does_not_block_the_fallback():
    blank = '<li class="AgendaItemMotion"><div class="MotionText"></div><div class="MotionResult"></div></li>'
    [motion] = _motions(minutes=f"{_heading('20240312/3')}<p>That X.</p><p>Results: Received</p>", motions=blank)
    assert motion["motion_number"] == "OPL 20240312/3"


def test_stored_and_exported(tmp_path):
    con = duckdb.connect(":memory:")
    create_tables(con)
    scraped = parse_minutes_html(_page(minutes=f"""
        {_heading("20261208/4")}<p>That X.</p><p>Results: Received</p>
        {_heading("20261208/5")}<p>That Y.</p><p>Results: Carried</p><p>Dissent: Trustee A. Smith</p>"""), source="test")
    for _ in range(2):  # re-scraping must not duplicate
        upsert.replace_meeting(con, "m1", {"name": "Ottawa Public Library Board"}, scraped)
    rows = con.execute(
        "SELECT motion_number, vote_kind, motion_result FROM motions ORDER BY motion_position"
    ).fetchall()
    assert rows == [
        ("OPL 20261208/4", "none", "Received"),
        ("OPL 20261208/5", "none", "Carried (Dissent: Trustee A. Smith)"),
    ]

    prepare_export_connection(con)
    export_web_data.export_rss_feed(con, tmp_path, "ottawa")
    titles = [t.text for t in ET.parse(tmp_path / "feed.xml").iter("title")]
    assert any("Dissent: Trustee A. Smith" in t for t in titles)
    assert not any("Unanimously" in t for t in titles)
    con.close()
