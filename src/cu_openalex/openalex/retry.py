"""Retry remote OpenAlex snapshot reads through transient network errors (#65)."""

from __future__ import annotations

import logging

import duckdb
import httpx
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from .client import _RETRYABLE_STATUS

# DuckDB raises mid-read network failures as the bare ``duckdb.Error`` base class,
# and ``IOException`` also covers local disk errors, so match libcurl's messages.
_NETWORK_MESSAGES = (
    "Could not resolve hostname",
    "Could not connect to server",
    "Timeout was reached",
    "Server returned nothing",
    "SSL connect error",
    "Failure when receiving data from the peer",
    "Failed sending data to the peer",
    "Transferred a partial file",
)


def is_transient_network_error(exc: BaseException) -> bool:
    """True for network failures and retryable HTTP statuses, from DuckDB or httpx."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in _RETRYABLE_STATUS
    if isinstance(exc, duckdb.HTTPException) and exc.status_code in _RETRYABLE_STATUS:
        return True
    if isinstance(exc, duckdb.Error):
        return any(message in str(exc) for message in _NETWORK_MESSAGES)
    return isinstance(exc, httpx.TransportError)


# Six attempts, waiting 30 s, 1, 2, 4 and 8 min between them (about 15 min in all).
retry_transient = retry(
    retry=retry_if_exception(is_transient_network_error),
    stop=stop_after_attempt(6),
    wait=wait_exponential(multiplier=30),
    before_sleep=before_sleep_log(logging.getLogger(__name__), logging.WARNING),
    reraise=True,
)


@retry_transient
def execute_remote_read(con: duckdb.DuckDBPyConnection, sql: str) -> None:
    """Run a ``CREATE TABLE ... AS <remote scan>``, retrying transient network errors.

    The statement must be atomic, as CTAS is: a failed attempt leaves no table, so a
    retry can neither duplicate nor lose rows.
    """
    con.execute(sql)
