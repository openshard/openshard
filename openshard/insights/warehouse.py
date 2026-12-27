"""Embedded analytics over the canonical local Receipt history.

The source of truth remains .openshard/runs.jsonl. This module creates an
in-memory DuckDB projection on demand and never writes back to history, so
analytics cannot silently become a second Receipt store.

Only bounded Receipt projections and structured evidence cross into the
warehouse. Raw prompts, transcripts, command output and environment values
never do.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openshard.history.failures import classify_failure
from openshard.history.run_cost import run_total_cost
from openshard.history.shard import control_evidence_view
from openshard.history.shard_contract import build_shard_receipt
from openshard.history.store import load_history
from openshard.history.views import receipt_to_dict
from openshard.insights.economics import canonical_surface
from openshard.learning.signals import task_category_for
from openshard.routing.adaptive.outcome import outcome_from_receipt

if TYPE_CHECKING:
    import duckdb  # imported where it is used: every CLI command loads this module, few query it

_INSERT_CHUNK_ROWS = 100  # rows bound value by value in one statement
_JSON_CHUNK_ROWS = 1000  # rows sent as one JSON text
_CREATED_AT = 2  # where created_at stands in a row of the receipts table


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _text(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    # Half of a cut-off emoji is not valid text, and DuckDB refuses it.
    return value.strip().encode("utf-8", "replace").decode("utf-8")


def _drop_bad_dates(conn: duckdb.DuckDBPyConnection, rows: list[tuple[Any, ...]], column: int) -> list[tuple[Any, ...]]:
    """*rows* with a date DuckDB cannot read made unknown: one bad date must not stop every other Receipt."""
    dates = json.dumps(sorted({row[column] for row in rows if row[column] is not None}))
    bad = {value for (value,) in conn.execute(
        "SELECT v FROM (SELECT unnest(from_json_strict(?, '[\"VARCHAR\"]')) AS v) WHERE TRY_CAST(v AS TIMESTAMP) IS NULL",
        [dates],
    ).fetchall()}
    return [(*row[:column], None, *row[column + 1:]) if row[column] in bad else row for row in rows] if bad else rows


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(cursor: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


# What a column's values must be for JSON to carry them exactly as a bound value would.
_JSON_VALUES: dict[str, frozenset[type]] = {
    "VARCHAR": frozenset({str, type(None)}),
    "TIMESTAMP": frozenset({str, type(None)}),
    "DOUBLE": frozenset({float, int, type(None)}),
    "BIGINT": frozenset({int, type(None)}),
    "BOOLEAN": frozenset({bool, type(None)}),
}


def _insert_rows(
    conn: duckdb.DuckDBPyConnection, table: str, rows: list[tuple[Any, ...]]
) -> None:
    """Insert *rows* in order, many per statement.

    Each chunk goes in as one JSON text. DuckDB tries to import pandas for
    every value bound from Python, and without pandas installed that search is
    repeated each time and costs far more than the insert. A chunk JSON cannot
    carry exactly is bound value by value.
    """
    if not rows:
        return
    columns = conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_name = ? ORDER BY ordinal_position", [table],
    ).fetchall()
    for start in range(0, len(rows), _JSON_CHUNK_ROWS):
        chunk = rows[start:start + _JSON_CHUNK_ROWS]
        if not _insert_as_json(conn, table, columns, chunk):
            _insert_bound(conn, table, chunk)


def _insert_as_json(
    conn: duckdb.DuckDBPyConnection, table: str, columns: list[tuple[str, str]], chunk: list[tuple[Any, ...]]
) -> bool:
    """Insert *chunk* from one JSON text. False, with nothing inserted, when it cannot be."""
    import duckdb

    allowed = [_JSON_VALUES.get(data_type, frozenset()) for _name, data_type in columns]
    if any(type(value) not in types for row in chunk for value, types in zip(row, allowed, strict=True)):
        return False
    names = [name for name, _data_type in columns]
    # Timestamps stay text here so that the INSERT casts them, as it does a bound string.
    shape = json.dumps([{
        name: "VARCHAR" if data_type == "TIMESTAMP" else data_type for name, data_type in columns
    }])
    try:
        # NaN and infinity have no JSON form (ValueError); a lone surrogate cannot be bound as text.
        text = json.dumps([dict(zip(names, row, strict=True)) for row in chunk], ensure_ascii=False, allow_nan=False)
        conn.execute(
            f"INSERT INTO {table} SELECT r.* FROM (SELECT unnest(from_json_strict(?, '{shape}')) AS r)", [text]
        )
    except (duckdb.Error, RuntimeError, ValueError):
        return False
    return True


def _insert_bound(conn: duckdb.DuckDBPyConnection, table: str, rows: list[tuple[Any, ...]]) -> None:
    for start in range(0, len(rows), _INSERT_CHUNK_ROWS):
        chunk = rows[start:start + _INSERT_CHUNK_ROWS]
        row_sql = "(" + ", ".join("?" * len(chunk[0])) + ")"
        conn.execute(
            f"INSERT INTO {table} VALUES " + ", ".join([row_sql] * len(chunk)),
            [value for row in chunk for value in row],
        )


class ReceiptWarehouse:
    """A disposable, read-only analytical projection of Receipt history."""

    def __init__(self, root: Path, *, runs_path: Path | None = None):
        import duckdb

        self.root = Path(root)
        self.runs_path = runs_path or self.root / ".openshard" / "runs.jsonl"
        self.conn = duckdb.connect(database=":memory:")
        self._load()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> ReceiptWarehouse:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _load(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE receipts (
                receipt_id VARCHAR,
                shard_id VARCHAR,
                created_at TIMESTAMP,
                owner VARCHAR,
                agent VARCHAR,
                provider_family VARCHAR,
                product_family VARCHAR,
                surface VARCHAR,
                model VARCHAR,
                repo VARCHAR,
                repo_identity VARCHAR,
                task_title VARCHAR,
                task_category VARCHAR,
                verification_status VARCHAR,
                verification_source VARCHAR,
                verified_success BOOLEAN,
                cost_usd DOUBLE,
                cost_complete BOOLEAN,
                duration_seconds DOUBLE,
                tokens_input BIGINT,
                tokens_output BIGINT,
                tokens_cache_read BIGINT,
                tokens_cache_creation BIGINT,
                retry_observed BOOLEAN,
                failure_category VARCHAR,
                learning_used BOOLEAN,
                routing_applied BOOLEAN,
                capture_depth VARCHAR,
                risk VARCHAR
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE files (
                receipt_id VARCHAR,
                path VARCHAR,
                change_type VARCHAR,
                attribution VARCHAR
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE checks (
                receipt_id VARCHAR,
                name VARCHAR,
                kind VARCHAR,
                status VARCHAR
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE policies (
                receipt_id VARCHAR,
                decision VARCHAR,
                area VARCHAR
            )
            """
        )

        receipt_rows: list[tuple[Any, ...]] = []
        file_rows: list[tuple[Any, ...]] = []
        check_rows: list[tuple[Any, ...]] = []
        policy_rows: list[tuple[Any, ...]] = []

        for index, entry in enumerate(load_history(self.runs_path, coerce=True)):
            try:
                receipt = build_shard_receipt(entry, index=index)
                projected = receipt_to_dict(receipt, extended=True)
                outcome = outcome_from_receipt(entry)
                capture = _dict(entry.get("capture"))
                identity = canonical_surface(
                    agent=projected.get("agent"),
                    surface=capture.get("surface") or capture.get("agent_surface"),
                    provider=capture.get("provider"),
                )
                task_category, _category_source = task_category_for(entry)
                failure = classify_failure(entry, receipt)
                cost_usd, cost_complete = run_total_cost(entry)
            except Exception:
                continue

            learning = _dict(entry.get("learning"))
            adaptive = _dict(control_evidence_view(entry).get("adaptive_routing"))
            routing_applied = outcome.record_mode == "applied" or adaptive.get("applied") is True
            model = _text(outcome.final_model) or _text(entry.get("execution_model"))
            if model is None:
                shown = _text(projected.get("model"))
                model = shown if shown not in {"Unknown", "Not recorded"} else None

            receipt_rows.append(
                (
                    _text(projected.get("receipt_id")),
                    _text(projected.get("shard_id")),
                    _text(projected.get("created_at")),
                    _text(projected.get("owner")),
                    _text(projected.get("agent")),
                    identity.get("provider_family"),
                    identity.get("product_family"),
                    identity.get("surface"),
                    model,
                    _text(projected.get("repo")),
                    _text(projected.get("repo_identity")),
                    _text(projected.get("task_title")) or _text(projected.get("task_short")),
                    task_category,
                    outcome.verification_status,
                    outcome.verification_source,
                    outcome.verified_success,
                    cost_usd,
                    cost_complete,
                    _number(projected.get("duration_seconds")),
                    _count(projected.get("tokens_input")),
                    _count(projected.get("tokens_output")),
                    _count(projected.get("tokens_cache_read")),
                    _count(projected.get("tokens_cache_creation")),
                    outcome.retry_observed,
                    failure.category,
                    learning.get("used") if isinstance(learning.get("used"), bool) else None,
                    routing_applied,
                    _text(projected.get("capture_depth")),
                    _text(projected.get("risk")),
                )
            )

            rid = _text(projected.get("receipt_id"))
            for item in projected.get("files") or []:
                if not isinstance(item, dict):
                    continue
                path = _text(item.get("path"))
                if rid and path:
                    file_rows.append(
                        (rid, path, _text(item.get("change_type")), _text(item.get("attribution")))
                    )

            verification = _dict(projected.get("verification"))
            for check in verification.get("checks") or []:
                if not isinstance(check, dict):
                    continue
                name = _text(check.get("name"))
                if rid and name:
                    check_rows.append(
                        (rid, name, _text(check.get("kind")), _text(check.get("status")))
                    )

            for policy in projected.get("policy_decisions") or []:
                if not isinstance(policy, dict):
                    continue
                decision = _text(policy.get("decision"))
                area = _text(policy.get("action"))
                if rid and decision:
                    policy_rows.append((rid, decision, area))

        _insert_rows(self.conn, "receipts", _drop_bad_dates(self.conn, receipt_rows, _CREATED_AT))
        _insert_rows(self.conn, "files", file_rows)
        _insert_rows(self.conn, "checks", check_rows)
        _insert_rows(self.conn, "policies", policy_rows)

    def overview(self) -> dict[str, Any]:
        row = self.conn.execute(
            """
            SELECT
                count(*)::BIGINT AS receipts,
                count(*) FILTER (WHERE verified_success IS NOT NULL)::BIGINT AS observed,
                count(*) FILTER (WHERE verified_success = true)::BIGINT AS verified_passed,
                count(*) FILTER (WHERE verified_success = false)::BIGINT AS verified_failed,
                count(*) FILTER (WHERE cost_usd IS NOT NULL)::BIGINT AS receipts_with_cost,
                sum(cost_usd) FILTER (WHERE cost_usd IS NOT NULL) AS known_cost_usd,
                count(DISTINCT agent) FILTER (WHERE agent IS NOT NULL)::BIGINT AS agents,
                count(DISTINCT model) FILTER (WHERE model IS NOT NULL)::BIGINT AS models,
                count(DISTINCT coalesce(repo_identity, repo)) FILTER (
                    WHERE coalesce(repo_identity, repo) IS NOT NULL
                )::BIGINT AS repositories
            FROM receipts
            """
        ).fetchone()
        keys = [
            "receipts", "observed", "verified_passed", "verified_failed",
            "receipts_with_cost", "known_cost_usd", "agents", "models", "repositories",
        ]
        return dict(zip(keys, row, strict=True)) if row else {key: 0 for key in keys}

    def models(self, *, task_category: str | None = None) -> list[dict[str, Any]]:
        where = "WHERE model IS NOT NULL"
        args: list[object] = []
        if task_category:
            where += " AND lower(task_category) = lower(?)"
            args.append(task_category)
        return _rows(
            self.conn.execute(
                f"""
                SELECT
                    model,
                    count(*)::BIGINT AS runs,
                    count(*) FILTER (WHERE verified_success IS NOT NULL)::BIGINT AS observed,
                    count(*) FILTER (WHERE verified_success = true)::BIGINT AS verified_passed,
                    CASE
                        WHEN count(*) FILTER (WHERE verified_success IS NOT NULL) = 0 THEN NULL
                        ELSE round(
                            count(*) FILTER (WHERE verified_success = true)::DOUBLE /
                            count(*) FILTER (WHERE verified_success IS NOT NULL), 4
                        )
                    END AS pass_rate,
                    count(*) FILTER (WHERE retry_observed = true)::BIGINT AS retries,
                    count(*) FILTER (WHERE cost_usd IS NOT NULL)::BIGINT AS runs_with_cost,
                    sum(cost_usd) FILTER (WHERE cost_usd IS NOT NULL) AS known_cost_usd,
                    avg(cost_usd) FILTER (WHERE cost_usd IS NOT NULL) AS avg_known_cost_usd
                FROM receipts
                {where}
                GROUP BY model
                ORDER BY observed DESC, pass_rate DESC NULLS LAST, runs DESC, model
                """,
                args,
            )
        )

    def agents(self) -> list[dict[str, Any]]:
        return _rows(
            self.conn.execute(
                """
                SELECT
                    agent,
                    count(*)::BIGINT AS runs,
                    count(*) FILTER (WHERE verified_success IS NOT NULL)::BIGINT AS observed,
                    count(*) FILTER (WHERE verified_success = false)::BIGINT AS verified_failed,
                    CASE
                        WHEN count(*) FILTER (WHERE verified_success IS NOT NULL) = 0 THEN NULL
                        ELSE round(
                            count(*) FILTER (WHERE verified_success = false)::DOUBLE /
                            count(*) FILTER (WHERE verified_success IS NOT NULL), 4
                        )
                    END AS failure_rate,
                    count(*) FILTER (WHERE cost_usd IS NOT NULL)::BIGINT AS runs_with_cost,
                    sum(cost_usd) FILTER (WHERE cost_usd IS NOT NULL) AS known_cost_usd
                FROM receipts
                WHERE agent IS NOT NULL
                GROUP BY agent
                ORDER BY failure_rate DESC NULLS LAST, observed DESC, runs DESC, agent
                """
            )
        )

    def costs(self, *, by: str = "model") -> list[dict[str, Any]]:
        columns = {"model": "model", "agent": "agent", "task": "task_category", "provider": "provider_family", "product": "product_family", "surface": "surface"}
        column = columns.get(by)
        if column is None:
            raise ValueError("by must be model, agent, task, provider, product, or surface")
        return _rows(
            self.conn.execute(
                f"""
                SELECT
                    {column} AS label,
                    count(*)::BIGINT AS runs,
                    count(*) FILTER (WHERE cost_usd IS NOT NULL)::BIGINT AS runs_with_cost,
                    sum(cost_usd) FILTER (WHERE cost_usd IS NOT NULL) AS known_cost_usd,
                    avg(cost_usd) FILTER (WHERE cost_usd IS NOT NULL) AS avg_known_cost_usd,
                    count(*) FILTER (WHERE cost_complete = false AND cost_usd IS NOT NULL)::BIGINT AS incomplete_cost_totals
                FROM receipts
                WHERE {column} IS NOT NULL
                GROUP BY {column}
                ORDER BY known_cost_usd DESC NULLS LAST, runs_with_cost DESC, label
                """
            )
        )

    def checks(self) -> list[dict[str, Any]]:
        return _rows(
            self.conn.execute(
                """
                SELECT
                    name,
                    coalesce(kind, 'other') AS kind,
                    count(DISTINCT receipt_id)::BIGINT AS runs,
                    count(DISTINCT receipt_id) FILTER (WHERE status = 'failed')::BIGINT AS runs_caught,
                    count(DISTINCT receipt_id) FILTER (WHERE status = 'passed')::BIGINT AS runs_passed
                FROM checks
                GROUP BY name, kind
                ORDER BY runs_caught DESC, runs DESC, name
                """
            )
        )

    def failures(self) -> list[dict[str, Any]]:
        return _rows(
            self.conn.execute(
                """
                SELECT
                    failure_category,
                    count(*)::BIGINT AS runs,
                    count(*) FILTER (WHERE verified_success = false)::BIGINT AS observed_failures,
                    count(*) FILTER (WHERE retry_observed = true)::BIGINT AS retried
                FROM receipts
                WHERE failure_category IS NOT NULL
                  AND failure_category <> 'no_failure_detected'
                GROUP BY failure_category
                ORDER BY runs DESC, observed_failures DESC, failure_category
                """
            )
        )

    def learning(self) -> dict[str, Any]:
        row = self.conn.execute(
            """
            SELECT
                count(*) FILTER (WHERE learning_used IS NOT NULL)::BIGINT AS recorded,
                count(*) FILTER (WHERE learning_used = true)::BIGINT AS used,
                count(*) FILTER (WHERE learning_used = false)::BIGINT AS not_used,
                count(*) FILTER (WHERE learning_used = true AND verified_success = true)::BIGINT AS used_and_verified,
                count(*) FILTER (WHERE routing_applied = true)::BIGINT AS routing_applied
            FROM receipts
            """
        ).fetchone()
        keys = ["recorded", "used", "not_used", "used_and_verified", "routing_applied"]
        return dict(zip(keys, row, strict=True)) if row else {key: 0 for key in keys}

    def task_categories(self) -> list[str]:
        return [
            row[0]
            for row in self.conn.execute(
                "SELECT DISTINCT task_category FROM receipts WHERE task_category IS NOT NULL ORDER BY task_category"
            ).fetchall()
        ]

    def receipt_rows(self) -> list[dict[str, Any]]:
        return _rows(self.conn.execute("SELECT * FROM receipts ORDER BY created_at, receipt_id"))

    def file_rows(self) -> list[dict[str, Any]]:
        return _rows(self.conn.execute("SELECT * FROM files ORDER BY receipt_id, path"))

    def check_rows(self) -> list[dict[str, Any]]:
        return _rows(self.conn.execute("SELECT * FROM checks ORDER BY receipt_id, name"))

    def policy_rows(self) -> list[dict[str, Any]]:
        return _rows(self.conn.execute("SELECT * FROM policies ORDER BY receipt_id, decision, area"))
