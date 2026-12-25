"""Lightweight HTTP helper with retries, explicit timeouts, and encoding support."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import requests

DEFAULT_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
DEFAULT_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
)


class HttpFetchError(RuntimeError):
    """Raised when an HTTP request fails after retries."""


@dataclass(frozen=True)
class HttpResult:
    url: str
    status_code: int
    text: str
    elapsed_ms: int


def create_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": DEFAULT_DESKTOP_UA})
    return session


def fetch_text(
    url: str,
    *,
    method: str = "GET",
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 12.0,
    retries: int = 2,
    encoding: str | None = None,
    session: requests.Session | None = None,
) -> HttpResult:
    """Fetch a URL with bounded retries and return decoded text + latency."""
    sess = session or create_session()
    last_exc: Exception | None = None

    for attempt in range(retries + 1):
        started = time.perf_counter()
        try:
            resp = sess.request(
                method=method.upper(),
                url=url,
                params=params,
                data=data,
                json=json_body,
                headers=headers,
                timeout=timeout,
            )
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            if resp.status_code >= 500 and attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            if resp.status_code >= 400:
                raise HttpFetchError(f"HTTP {resp.status_code} for {url}")
            if encoding:
                text = resp.content.decode(encoding, errors="replace")
            else:
                resp.encoding = resp.encoding or resp.apparent_encoding or "utf-8"
                text = resp.text
            return HttpResult(
                url=resp.url,
                status_code=resp.status_code,
                text=text,
                elapsed_ms=elapsed_ms,
            )
        except (requests.RequestException, HttpFetchError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise HttpFetchError(f"{type(exc).__name__}: {exc}") from None

    raise HttpFetchError(f"Request failed: {last_exc}")
