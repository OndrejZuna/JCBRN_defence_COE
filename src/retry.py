"""Retry-then-halt helper for source fetches.

Per spec: 3 attempts with exponential backoff (2s, 4s, 8s).  After
the third failure, raise :class:`SourceFetchError` with the source
label so the orchestrator can halt the entire run cleanly and tell
the user exactly which source died.

This is a thin wrapper over :mod:`tenacity` so behaviour is consistent
across every scraper module without each one re-implementing it.
"""
from __future__ import annotations

from typing import Callable, TypeVar

from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

T = TypeVar("T")

DEFAULT_ATTEMPTS = 3
DEFAULT_WAIT_MIN_SECONDS = 2
DEFAULT_WAIT_MAX_SECONDS = 8


class SourceFetchError(RuntimeError):
    """Raised after all retries for a single source are exhausted."""

    def __init__(self, source: str, attempts: int, last_exc: BaseException):
        self.source = source
        self.attempts = attempts
        self.last_exc = last_exc
        super().__init__(
            f"source {source!r} failed after {attempts} attempts: "
            f"{type(last_exc).__name__}: {last_exc}"
        )


def fetch_with_retry(
    source: str,
    fn: Callable[[], T],
    *,
    attempts: int = DEFAULT_ATTEMPTS,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """Run ``fn`` with exponential backoff; halt the run on persistent failure.

    Parameters
    ----------
    source: human-readable source name (logged on failure).
    fn: zero-arg callable performing the fetch.
    attempts: total attempts (incl. first try).  Default 3.
    retry_on: exception classes worth retrying.  Defaults to all
        ``Exception`` subclasses; tighten to e.g. ``(requests.RequestException,)``
        in scraper modules to avoid retrying programmer errors.
    """
    last_exc: BaseException | None = None
    try:
        for attempt in Retrying(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential(
                multiplier=1,
                min=DEFAULT_WAIT_MIN_SECONDS,
                max=DEFAULT_WAIT_MAX_SECONDS,
            ),
            retry=retry_if_exception_type(retry_on),
            reraise=True,
        ):
            with attempt:
                return fn()
    except BaseException as exc:  # noqa: BLE001
        last_exc = exc
        raise SourceFetchError(source, attempts, exc) from exc
    # Unreachable — Retrying either returns inside the loop or raises.
    assert last_exc is not None
    raise SourceFetchError(source, attempts, last_exc)
