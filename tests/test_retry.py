"""Remote snapshot reads retry transient network errors, and only those (#65)."""

from __future__ import annotations

import gzip
import json

import duckdb
import httpx
import pytest
import respx

from cu_openalex import state
from cu_openalex.config import Settings
from cu_openalex.openalex import snapshot
from cu_openalex.openalex.retry import execute_remote_read, is_transient_network_error


class FlakyConnection:
    """A real DuckDB connection whose first ``failures`` remote scans raise ``error``."""

    def __init__(self, error: Exception, failures: int) -> None:
        self.con = duckdb.connect()
        self.error, self.failures, self.scans = error, failures, 0

    def execute(self, sql, *args):
        if "read_json_objects" in sql:
            self.scans += 1
            if self.scans <= self.failures:
                raise self.error
        return self.con.execute(sql, *args)

    def executemany(self, *args):
        return self.con.executemany(*args)


@pytest.fixture
def sleeps(monkeypatch):
    waits: list[float] = []
    for fn in (execute_remote_read, snapshot.fetch_manifest):
        monkeypatch.setattr(fn.retry, "sleep", waits.append)
    return waits


@pytest.fixture
def ingest(tmp_path):
    part = tmp_path / "part_0000.gz"
    works = [
        {
            "id": f"https://openalex.org/W{i}",
            "updated_date": "2026-10-14",
            "authorships": [{"author": {"id": "https://openalex.org/A1"}}],
        }
        for i in range(3)
    ]
    part.write_bytes(gzip.compress("\n".join(json.dumps(w) for w in works).encode()))
    settings = Settings(storage_base_uri=f"file://{tmp_path}/data")

    def run(con) -> int:
        state.set_target_authors(con, ["A1"])
        return state.ingest_raw_works_part(
            con, str(part), updated_date="2026-10-14", part_stem="part_0000", settings=settings
        )

    run.glob = state.raw_works_glob(settings)
    return run


# The errors that ended the November and December 2026 refreshes.
@pytest.mark.parametrize("message", ["Could not resolve hostname", "Timeout was reached"])
def test_ingest_survives_network_errors_without_duplicating_rows(ingest, sleeps, message):
    con = FlakyConnection(duckdb.Error(message), failures=2)
    assert ingest(con) == 3
    assert ingest(con) == 3  # a rerun overwrites the same part file
    ids = con.execute(f"SELECT work_id FROM read_parquet('{ingest.glob}') ORDER BY 1").fetchall()
    assert ids == [("W0",), ("W1",), ("W2",)]
    assert sleeps == [30, 60]


def test_ingest_gives_up_after_six_attempts(ingest, sleeps):
    con = FlakyConnection(duckdb.Error("Timeout was reached"), failures=99)
    with pytest.raises(duckdb.Error, match="Timeout was reached"):
        ingest(con)
    assert con.scans == 6
    assert sleeps == [30, 60, 120, 240, 480]


def test_ingest_does_not_retry_other_errors(ingest, sleeps):
    con = FlakyConnection(duckdb.InvalidInputException("Malformed JSON"), failures=1)
    with pytest.raises(duckdb.InvalidInputException):
        ingest(con)
    assert con.scans == 1
    assert sleeps == []


def test_local_disk_error_is_not_transient():
    assert not is_transient_network_error(duckdb.IOException("IO Error: No space left on device"))


@respx.mock
def test_fetch_manifest_retries_transient_failures_only(sleeps):
    settings = Settings()
    route = respx.get(snapshot.manifest_url("works", settings=settings))
    route.side_effect = [
        httpx.ConnectError("dns"),
        httpx.Response(503),
        httpx.Response(200, json={"files": []}),
    ]
    assert snapshot.fetch_manifest("works", settings=settings) == []
    assert sleeps == [30, 60]

    route.side_effect = [httpx.Response(404)]
    with pytest.raises(httpx.HTTPStatusError):
        snapshot.fetch_manifest("works", settings=settings)
    assert sleeps == [30, 60]
