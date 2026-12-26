"""The warehouse's bulk load must hold exactly what binding every value (executemany) loaded."""
from __future__ import annotations

import json
import sys
import types

import duckdb
import pytest

from openshard.insights import warehouse as warehouse_module
from openshard.insights.warehouse import (
    _INSERT_CHUNK_ROWS,
    _JSON_CHUNK_ROWS,
    ReceiptWarehouse,
    _insert_rows,
)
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


@pytest.mark.parametrize("count", [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK + 7, _JSON_CHUNK_ROWS, _JSON_CHUNK_ROWS + 1])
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


COLUMNS = {"VARCHAR": "label", "TIMESTAMP": "created", "DOUBLE": "cost", "BOOLEAN": "ok", "BIGINT": "n"}
AWKWARD = {
    "VARCHAR": [
        "", " ", "null", "NULL", "true", "1.0", "NaN", "[1]", '{"a": {"b": [null]}}', "'; DROP TABLE t; --",
        '"\\\n\r\t', "\\u0041", "nul\x00byte", "\x00", "\x01\x1f\x7f\x85", "\u2028\u2029\ufeff\uffff", "é漢🙂", "e\u0301",
        "x" * 200_000, "[" * 3000, "\ud800", "\ud83d\ude42", 5, 1.5, 1e20, True, [1, None], {"a": 1},
    ],
    "TIMESTAMP": [
        "2026-06-01T00:00:00Z", "2026-06-01T00:00:00+02:00", "2026-06-01T00:00:00.123456+00:00",
        "2026-06-01 00:00:00.123456789", "2026-06-01", "2026-6-1 1:2:3", " 2026-06-01 ", "0001-01-01",
        "infinity", "epoch", "2026-02-30", "1780000000", "20260601T000000Z", "", "garbage", 5,
    ],
    "DOUBLE": [
        0.1 + 0.2, 1 / 3, -0.0, 5e-324, 2.2250738585072014e-308, 1.7976931348623157e308, 1e22, 1e23,
        3, 0, -7, 2**53 + 1, 2**64, 2**70, True, float("nan"), float("inf"), float("-inf"), "1.5",
    ],
    "BOOLEAN": [True, False, 1, 0, "true", "maybe"],
    "BIGINT": [0, -1, 2**53 + 1, 2**63 - 1, -(2**63), 2**63, 2**70, True, 1.5, "7", "seven"],
}


def _stored(insert, data_type, value):
    """The column after loading *value* between two plain rows, or the error's type."""
    with duckdb.connect(":memory:") as conn:
        conn.execute(f"CREATE TABLE t (id VARCHAR, {COLUMNS[data_type]} {data_type})")
        try:
            insert(conn, "t", [("a", None), ("b", value), ("c", None)])
        except Exception as exc:
            return type(exc)
        return [[(type(v), repr(v)) for v in row] for row in conn.execute("SELECT * FROM t").fetchall()]


@pytest.mark.parametrize("data_type", sorted(AWKWARD))
def test_every_value_is_stored_or_refused_as_when_it_was_bound(data_type):
    for value in AWKWARD[data_type]:
        assert _stored(_insert_rows, data_type, value) == _stored(_executemany_rows, data_type, value), repr(value)[:60]


def test_one_value_json_cannot_carry_keeps_its_chunk_whole_and_in_order():
    count = 2 * _JSON_CHUNK_ROWS + 5
    rows = [(f"r{i}", float("nan") if i == _JSON_CHUNK_ROWS + 3 else i / 7) for i in range(count)]
    with duckdb.connect(":memory:") as conn:
        conn.execute("CREATE TABLE t (id VARCHAR, cost DOUBLE)")
        _insert_rows(conn, "t", rows)
        loaded = conn.execute("SELECT * FROM t").fetchall()
    assert repr(loaded) == repr(rows)


class _Imports:
    """A finder that finds nothing and counts who asks for pandas."""

    def __init__(self):
        self.pandas = 0

    def find_spec(self, name, path=None, target=None):
        self.pandas += name.partition(".")[0] == "pandas"


def _write_history(root, count):
    history = root / ".openshard" / "runs.jsonl"
    history.parent.mkdir()
    history.write_text("".join(json.dumps(_entry(i)) + "\n" for i in range(count)), encoding="utf-8")


def test_loading_does_not_look_for_pandas_once_per_value(tmp_path, monkeypatch):
    monkeypatch.delitem(sys.modules, "pandas", raising=False)
    finder = _Imports()
    monkeypatch.setattr(sys, "meta_path", [finder, *sys.meta_path])
    _write_history(tmp_path, 60)
    with ReceiptWarehouse(tmp_path) as warehouse:
        assert warehouse.overview()["receipts"] == 60
    assert finder.pandas < 60  # it was more than 40 for every receipt


def test_the_tables_do_not_depend_on_pandas_being_installed(tmp_path, monkeypatch):
    _write_history(tmp_path, 9)
    monkeypatch.delitem(sys.modules, "pandas", raising=False)
    without = _load_tables(tmp_path)
    pandas = types.ModuleType("pandas")
    pandas.NaT, pandas.NA = object(), object()
    pandas.DataFrame = pandas.Series = type("DataFrame", (), {})
    monkeypatch.setitem(sys.modules, "pandas", pandas)
    assert _load_tables(tmp_path) == without


@pytest.mark.parametrize("stamp", ["garbage", "2026-02-30T10:00:00Z", "2026-13-01", "\ud800", 5])
def test_one_bad_date_is_unknown_and_every_other_receipt_still_counts(tmp_path, stamp):
    entries = [_entry(i) for i in range(3)]
    entries[1]["timestamp"] = stamp
    history = tmp_path / ".openshard" / "runs.jsonl"
    history.parent.mkdir()
    history.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    with ReceiptWarehouse(tmp_path) as warehouse:
        dates = dict(warehouse.conn.execute("SELECT receipt_id, created_at::VARCHAR FROM receipts").fetchall())
        assert warehouse.overview()["receipts"] == 3
    assert dates.pop(entries[1]["receipt_id"]) is None
    assert all(dates.values()) and len(dates) == 2


@pytest.mark.parametrize("field", ["owner", "execution_model"])
def test_text_the_tables_cannot_hold_does_not_stop_insights(tmp_path, field):
    entries = [_entry(i) for i in range(3)]
    entries[1][field] = "cut off \ud83d"
    history = tmp_path / ".openshard" / "runs.jsonl"
    history.parent.mkdir()
    history.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    with ReceiptWarehouse(tmp_path) as warehouse:
        assert warehouse.overview()["receipts"] == 3
