from __future__ import annotations

import polars as pl

from apexbridge import LocalMirror


def test_local_mirror_creation() -> None:
    with LocalMirror(":memory:") as mirror:
        assert mirror.conn is not None


def test_local_mirror_ensure_table() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Contact", ["Id", "Name", "Email"])
        tables = mirror.list_tables()
        assert "Contact" in tables


def test_local_mirror_query_empty() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Contact", ["Id", "Name"])
        df = mirror.get_table("Contact")
        assert len(df) == 0
        assert list(df.columns) == ["Id", "Name", "_synced_at"]


def test_local_mirror_upsert_and_query() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Contact", ["Id", "Name", "Email"])

        # Insert first batch
        sql = (
            "INSERT OR REPLACE INTO Contact (Id, Name, Email, _synced_at)"
            " VALUES (?, ?, ?, CURRENT_TIMESTAMP)"
        )
        mirror.conn.executemany(
            sql, [("001", "Alice", "alice@example.com"), ("002", "Bob", "bob@example.com")]
        )

        df = mirror.get_table("Contact")
        assert len(df) == 2
        assert df.filter(pl.col("Id") == "001")["Name"][0] == "Alice"

        # Upsert (update Alice, add Carol)
        sql = (
            "INSERT OR REPLACE INTO Contact (Id, Name, Email, _synced_at)"
            " VALUES (?, ?, ?, CURRENT_TIMESTAMP)"
        )
        mirror.conn.executemany(
            sql, [("001", "Alice Updated", "alice@new.com"), ("003", "Carol", "carol@example.com")]
        )

        df = mirror.get_table("Contact")
        assert len(df) == 3
        assert df.filter(pl.col("Id") == "001")["Name"][0] == "Alice Updated"
        assert df.filter(pl.col("Id") == "003")["Name"][0] == "Carol"


def test_local_mirror_custom_sql() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Account", ["Id", "Name", "Industry"])
        sql = (
            "INSERT OR REPLACE INTO Account (Id, Name, Industry, _synced_at)"
            " VALUES (?, ?, ?, CURRENT_TIMESTAMP)"
        )
        mirror.conn.executemany(
            sql,
            [
                ("001", "Acme", "Tech"),
                ("002", "Globex", "Manufacturing"),
                ("003", "Initech", "Tech"),
            ],
        )

        df = mirror.query(
            "SELECT Industry, COUNT(*) as cnt FROM Account GROUP BY Industry ORDER BY cnt DESC"
        )
        assert len(df) == 2
        assert df["Industry"][0] == "Tech"
        assert df["cnt"][0] == 2


def test_local_mirror_last_synced() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Lead", ["Id", "Name"])
        assert mirror.last_synced("Lead") is None

        mirror.conn.execute(
            "INSERT INTO Lead (Id, Name, _synced_at) VALUES ('001', 'Test', CURRENT_TIMESTAMP)"
        )
        ts = mirror.last_synced("Lead")
        assert ts is not None


def test_local_mirror_context_manager() -> None:
    mirror = LocalMirror(":memory:")
    mirror.ensure_table("Test", ["Id"])
    mirror.close()
    # Should not raise on double close
    mirror.close()


def test_local_mirror_polars_integration() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Opportunity", ["Id", "Amount", "StageName"])
        sql = (
            "INSERT OR REPLACE INTO Opportunity (Id, Amount, StageName, _synced_at)"
            " VALUES (?, ?, ?, CURRENT_TIMESTAMP)"
        )
        mirror.conn.executemany(
            sql,
            [
                ("001", 10000.0, "Closed Won"),
                ("002", 5000.0, "Prospecting"),
                ("003", 25000.0, "Closed Won"),
            ],
        )

        # Polars operations
        df = mirror.get_table("Opportunity")
        won = df.filter(pl.col("StageName") == "Closed Won").with_columns(
            pl.col("Amount").cast(pl.Float64)
        )
        assert len(won) == 2
        total = won["Amount"].sum()
        assert total == 35000.0
