"""Narrow network boundary. Keep request headers, tokens, and private bodies out of diagnostics."""

import logging
from collections.abc import Callable
from time import sleep
from typing import Literal

import httpx2 as httpx

from .models import Problem

logger = logging.getLogger(__name__)


def retry_read[T](operation: Callable[[], T], endpoint: str) -> T:
    for attempt in range(3):
        try:
            return operation()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (408, 429) and exc.response.status_code < 500:
                raise
            if attempt == 2:
                raise
            logger.warning(
                "retry_http",
                extra={
                    "endpoint": endpoint,
                    "attempt": attempt + 1,
                    "status": exc.response.status_code,
                },
            )
        except httpx.TransportError as exc:
            if attempt == 2:
                raise
            logger.warning(
                "retry_transport",
                extra={
                    "endpoint": endpoint,
                    "attempt": attempt + 1,
                    "reason": type(exc).__name__,
                },
            )
        sleep(1.5**attempt)
    raise RuntimeError("Retry counter exhausted unexpectedly.")


def request(
    method: Literal["GET", "POST", "PUT"],
    url: str,
    headers: dict[str, str],
    body: bytes | None,
) -> bytes:
    def send() -> bytes:
        response = httpx.request(method, url, headers=headers, content=body, timeout=25)
        return response.raise_for_status().content

    try:
        return retry_read(send, url)
    except httpx.HTTPStatusError as exc:
        excerpt = exc.response.text[:300]
        for value in headers.values():
            if value:
                excerpt = excerpt.replace(value, "[redacted]")
        raise Problem(
            f"{method} {url} returned HTTP {exc.response.status_code}: {excerpt}"
        ) from exc
    except httpx.TransportError as exc:
        raise Problem(f"{method} {url} failed ({type(exc).__name__}): {exc}") from exc


def fetch(url: str) -> bytes:
    return request("GET", url, {}, None)
