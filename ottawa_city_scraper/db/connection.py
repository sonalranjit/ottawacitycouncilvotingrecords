import duckdb
from pathlib import Path


def get_connection(db_path: str | Path) -> duckdb.DuckDBPyConnection:
    """Open (or create) a persistent on-disk DuckDB database."""
    return duckdb.connect(str(db_path))


def prepare_export_connection(con: duckdb.DuckDBPyConnection) -> None:
    """Set up a (usually read-only) connection for the exporters.

    Registers natural_key(), and makes sure motions.motion_position can be
    queried. The deploy exports a database that the scraper may not have
    migrated yet; since a read-only connection can't ALTER TABLE, a temp view
    named `motions` stands in for the table with motion_position as NULL, and
    the exports fall back to their previous order.
    """
    register_natural_sort(con)
    has_position = con.execute(
        """
        SELECT 1 FROM duckdb_columns()
        WHERE database_name = current_database() AND schema_name = 'main'
          AND table_name = 'motions' AND column_name = 'motion_position'
        """
    ).fetchone()
    if not has_position:
        db = current_database_identifier(con)
        con.execute(
            f"CREATE OR REPLACE TEMP VIEW motions AS "
            f"SELECT *, NULL::INTEGER AS motion_position FROM {db}.main.motions"
        )


def current_database_identifier(con: duckdb.DuckDBPyConnection) -> str:
    name = con.execute("SELECT current_database()").fetchone()[0]
    return '"' + name.replace('"', '""') + '"'


def register_natural_sort(con: duckdb.DuckDBPyConnection) -> None:
    """Define natural_key(s) on this connection, for ORDER BY on number-like text.

    Agenda item and motion numbers are VARCHAR ("9.", "10.", "6.10", "2024-20-9"),
    so a plain ORDER BY puts "10." before "9.". natural_key splits the string into
    digit and non-digit runs and zero-pads the digit runs; the resulting lists
    compare numerically. NULL and "" sort first. It is a temp macro, so it works
    on read-only connections and lasts as long as the connection.
    """
    con.execute(r"""
        CREATE OR REPLACE TEMP MACRO natural_key(s) AS
        list_transform(
            regexp_extract_all(lower(coalesce(s, '')), '\d+|\D+'),
            lambda x: CASE WHEN regexp_full_match(x, '\d+') THEN lpad(x, 12, '0') ELSE x END
        )
    """)
