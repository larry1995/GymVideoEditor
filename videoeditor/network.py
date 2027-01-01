"""Narrow network boundary. Keep request headers, tokens, and private bodies out of diagnostics."""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from time import sleep
from typing import Literal
from urllib.request import getproxies, proxy_bypass

import httpx2 as httpx

from .models import PublicProblem

logger = logging.getLogger(__name__)


class NetworkProblem(PublicProblem):
    """A public diagnostic containing no server-controlled message or URL."""


@contextmanager
def exchange(
    request: httpx.Request, timeout: float, transport: httpx.HTTPTransport
) -> Iterator[httpx.Response]:
    """Send once without URL authentication, redirects or client URL logging."""
    if request.url.userinfo or not request.url.host or request.url.scheme not in ("http", "https"):
        raise NetworkProblem("Use a server HTTP or HTTPS address without embedded credentials.")
    request.extensions["timeout"] = httpx.Timeout(timeout).as_dict()
    # Client.send logs full URLs at INFO, including asset IDs and query strings.
    response = transport.handle_request(request)
    response.request = request
    try:
        yield response
    finally:
        response.close()


@contextmanager
def direct(request: httpx.Request, timeout: float) -> Iterator[httpx.Response]:
    """Private and credentialed clients never consult environment proxy or trust settings."""
    with (
        httpx.HTTPTransport(trust_env=False) as transport,
        exchange(request, timeout, transport) as response,
    ):
        yield response


@contextmanager
def network_errors(operation: str) -> Iterator[None]:
    try:
        yield
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        advice = "Check the server address and permissions."
        if status in (401, 403):
            advice = "Check the API key and its permissions."
        if 300 <= status < 400:
            advice = "Redirect refused. Configure the server's direct address."
        raise NetworkProblem(f"{operation} returned HTTP {status}. {advice}") from None
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
        raise NetworkProblem(
            f"{operation} failed ({type(exc).__name__}). Check the address and connection."
        ) from None


def retry_read[T](operation: Callable[[], T], endpoint: str) -> T:
    """Retry idempotent operations using only known, non-private log labels."""
    labels = ("GET", "POST", "Immich original", "Immich ping", "Immich album update")
    label = endpoint if endpoint in labels else "read"
    for attempt in range(3):
        try:
            return operation()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (408, 425, 429, 500, 502, 503, 504):
                raise
            if attempt == 2:
                raise
            logger.warning(
                "retry_http",
                extra={
                    "operation": label,
                    "attempt": attempt + 1,
                    "status": exc.response.status_code,
                },
            )
        except (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
            if attempt == 2:
                raise
            logger.warning(
                "retry_transport",
                extra={
                    "operation": label,
                    "attempt": attempt + 1,
                    "reason": type(exc).__name__,
                },
            )
        sleep(1.5**attempt)
    raise RuntimeError("Retry counter exhausted unexpectedly.")


def request(
    method: Literal["GET", "POST"],
    url: str,
    headers: dict[str, str],
    body: bytes | None,
) -> bytes:
    def send() -> bytes:
        with direct(httpx.Request(method, url, headers=headers, content=body), 25) as response:
            return response.raise_for_status().read()

    with network_errors(method):
        if method == "GET" or (
            method == "POST"
            and httpx.URL(url).path.endswith(("/search/metadata", "/assets/bulk-upload-check"))
        ):
            return retry_read(send, method)
        return send()


@contextmanager
def public_read(url: str | httpx.URL, timeout: float) -> Iterator[httpx.Response]:
    """Honor configured proxies for public requests without logging temporary URLs."""
    message = httpx.Request("GET", url)
    proxies = getproxies()
    proxy = proxies.get(message.url.scheme) or proxies.get("all")
    if proxy and proxy_bypass(message.url.netloc.decode("ascii")):
        proxy = None
    if proxy and "://" not in proxy:
        proxy = "http://" + proxy
    with (
        httpx.HTTPTransport(proxy=proxy) as transport,
        exchange(message, timeout, transport) as response,
    ):
        yield response


def fetch(url: str) -> bytes:
    def read() -> bytes:
        with public_read(url, 25) as response:
            return response.raise_for_status().read()

    with network_errors("GET"):
        return retry_read(read, "GET")
