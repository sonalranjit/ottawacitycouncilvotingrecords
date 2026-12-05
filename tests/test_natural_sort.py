"""natural_key orders agenda item and motion numbers numerically, not alphabetically."""

import duckdb
import pytest

from ottawa_city_scraper.db.connection import register_natural_sort


def _sorted(values: list[str | None]) -> list[str | None]:
    con = duckdb.connect(":memory:")
    register_natural_sort(con)
    con.execute("CREATE TABLE t (n VARCHAR)")
    con.executemany("INSERT INTO t VALUES (?)", [[v] for v in values])
    return [r[0] for r in con.execute("SELECT n FROM t ORDER BY natural_key(n), n NULLS FIRST").fetchall()]


@pytest.mark.parametrize(
    "expected",
    [
        # agenda item numbers as they appear in the minutes
        ["2.", "4.", "4.1", "4.1.a", "4.1.b", "4.2", "4.10", "9.", "10.", "11."],
        # motion numbers, including the occasional unpadded one
        ["2024-20-1", "2024-20-02", "2024-20-9", "2024-20-10"],
        ["2022 - 03/09", "2022 - 03/10"],
    ],
)
def test_natural_key_orders_numbers_numerically(expected):
    assert _sorted(list(reversed(expected))) == expected


def test_natural_key_puts_missing_numbers_first():
    assert _sorted(["1.", "", None]) == [None, "", "1."]
