"""The warehouse's multi-row INSERTs must load exactly what executemany loaded."""
from __future__ import annotations

import json

import duckdb
import pytest

from openshard.insights import warehouse as warehouse_module
from openshard.insights.warehouse import _INSERT_CHUNK_ROWS, ReceiptWarehouse, _insert_rows
from tests.learning_fixtures import osn_entry

TABLES = ("receipts", "files", "checks", "policies")
CHUNK = _INSERT_CHUNK_ROWS


def _executemany_rows(conn, table, rows):
    if rows:
        marks = ", ".join("?" * len(rows[0]))
        conn.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)


def _typed(rows):
    return [[(type(value), value) for value in row] for row in rows]


def _entry(i: int) -> dict:
    entry = osn_entry(
        "Réparer la mise en page 修复 🚀" if i % 3 == 0 else "Fix layout",
        attempts=[(f"model/{i % 3}", ("passed", "failed", "none")[i % 3])],
        receipt_id=f"rcpt_{i:032x}",
        files=(f"src/{i}.py", "src/日本語.py"),
        cost=(1, 0.25, None)[i % 3],
        days_ago=i % 7,
        learning={"used": i % 2 == 0} if i % 4 else None,
        policy_decisions=[
            {"decision_id": f"d{i}", "decision": "deny", "action": "naïve"},
            {"decision_id": f"e{i}", "decision": "allow"},
        ],
    )
    if i % 2:
        entry["owner"] = "Zoë"
    return entry


def _load_tables(root):
    with ReceiptWarehouse(root) as warehouse:
        return {
            table: _typed(warehouse.conn.execute(f"SELECT * FROM {table}").fetchall())
            for table in TABLES
        }


@pytest.mark.parametrize("count", [0, 1, CHUNK, CHUNK + 1])
def test_all_tables_equal_an_executemany_load(tmp_path, monkeypatch, count):
    history = tmp_path / ".openshard" / "runs.jsonl"
    history.parent.mkdir()
    history.write_text("".join(json.dumps(_entry(i)) + "\n" for i in range(count)), encoding="utf-8")

    actual = _load_tables(tmp_path)
    monkeypatch.setattr(warehouse_module, "_insert_rows", _executemany_rows)
    expected = _load_tables(tmp_path)

    assert actual == expected
    assert len(actual["receipts"]) == count
    if count:
        assert all(actual[table] for table in TABLES)


@pytest.mark.parametrize("count", [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK + 7])
def test_insert_rows_matches_executemany_at_chunk_boundaries(count):
    rows = [
        (
            None if i % 5 == 0 else f"é修🚀'{i}",
            f"2026-09-{i % 28 + 1:02d}T12:00:00Z",
            (1, 0.25, None)[i % 3],
            (True, False, None)[i % 3],
            None if i % 2 else 2**40 + i,
        )
        for i in range(count)
    ]
    loaded = []
    with duckdb.connect(":memory:") as conn:
        for table, insert in (("bulk", _insert_rows), ("single", _executemany_rows)):
            conn.execute(
                f"CREATE TABLE {table} (label VARCHAR, created TIMESTAMP, cost DOUBLE, ok BOOLEAN, n BIGINT)"
            )
            insert(conn, table, rows)
            loaded.append(_typed(conn.execute(f"SELECT * FROM {table}").fetchall()))

    assert loaded[0] == loaded[1]
    assert len(loaded[0]) == count


def test_insert_rows_sends_one_statement_per_chunk():
    statements = []

    class Recorder:
        def execute(self, sql, params):
            statements.append((sql.count("("), len(params)))

    _insert_rows(Recorder(), "files", [("r", "p", None, None)] * (2 * CHUNK + 1))

    assert statements == [(CHUNK, 4 * CHUNK), (CHUNK, 4 * CHUNK), (1, 4)]
