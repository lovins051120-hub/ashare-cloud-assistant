"""Lightweight HTTP helper with per-domain throttling, safe retries, Session cleanup, and log redaction."""

from __future__ import annotations

import json
import os
import random
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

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
REDACTED = "***REDACTED***"

_THROTTLE_LOCK = threading.Lock()
_DOMAIN_LAST_TS: dict[str, float] = {}
DEFAULT_DOMAIN_MIN_INTERVAL_SEC = 0.12
DEFAULT_DOMAIN_JITTER_MAX_SEC = 0.08


class HttpFetchError(RuntimeError):
    """Raised when an HTTP request fails (4xx immediately, 5xx/network after retries)."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class HttpResult:
    url: str
    status_code: int
    text: str
    elapsed_ms: int


def _redact_env_secrets(text: str) -> str:
    masked = text
    secrets: list[str] = []
    for key in ("MAIL_FROM", "MAIL_CODE", "MAIL_TO", "GH_TOKEN", "GITHUB_TOKEN"):
        val = os.environ.get(key, "").strip()
        if val:
            if key == "MAIL_TO":
                secrets.extend(a.strip() for a in val.split(",") if a.strip())
            else:
                secrets.append(val)
    for sec in sorted(set(secrets), key=len, reverse=True):
        masked = masked.replace(sec, REDACTED)
    return masked


def _throttle_domain(url: str, min_interval_sec: float, jitter_max_sec: float) -> None:
    if min_interval_sec <= 0 and jitter_max_sec <= 0:
        return
    host = urlparse(url).netloc.lower()
    if not host:
        return
    with _THROTTLE_LOCK:
        now = time.monotonic()
        last = _DOMAIN_LAST_TS.get(host, 0.0)
        wait_target = min_interval_sec + (random.uniform(0.0, jitter_max_sec) if jitter_max_sec > 0 else 0.0)
        delta = wait_target - (now - last)
        if delta > 0:
            time.sleep(delta)
        _DOMAIN_LAST_TS[host] = time.monotonic()


def create_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": DEFAULT_DESKTOP_UA})
    return session


def _fetch_with_session(
    sess: requests.Session,
    url: str,
    *,
    method: str,
    params: dict[str, Any] | None,
    data: dict[str, Any] | None,
    json_body: dict[str, Any] | None,
    headers: dict[str, str] | None,
    timeout: float,
    retries: int,
    encoding: str | None,
    min_interval_sec: float,
    jitter_max_sec: float,
) -> HttpResult:
    last_exc: Exception | None = None

    for attempt in range(retries + 1):
        _throttle_domain(url, min_interval_sec, jitter_max_sec)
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
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.4 * (attempt + 1))
                continue
            safe_msg = _redact_env_secrets(f"{type(exc).__name__}: {exc}")
            raise HttpFetchError(safe_msg) from None

        if resp.status_code >= 500:
            last_exc = HttpFetchError(
                _redact_env_secrets(f"HTTP {resp.status_code} for {url}"),
                status_code=resp.status_code,
            )
            if attempt < retries:
                time.sleep(0.4 * (attempt + 1))
                continue
            raise last_exc

        # 4xx client errors fail immediately without wasting retries.
        if resp.status_code >= 400:
            raise HttpFetchError(
                _redact_env_secrets(f"HTTP {resp.status_code} for {url}"),
                status_code=resp.status_code,
            )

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

    raise HttpFetchError(_redact_env_secrets(f"Request failed: {last_exc}"))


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
    min_interval_sec: float = DEFAULT_DOMAIN_MIN_INTERVAL_SEC,
    jitter_max_sec: float = DEFAULT_DOMAIN_JITTER_MAX_SEC,
) -> HttpResult:
    """Fetch a URL with bounded retries on 5xx/network errors (no retry on 4xx) and explicit Session cleanup."""
    if session is not None:
        return _fetch_with_session(
            session,
            url,
            method=method,
            params=params,
            data=data,
            json_body=json_body,
            headers=headers,
            timeout=timeout,
            retries=retries,
            encoding=encoding,
            min_interval_sec=min_interval_sec,
            jitter_max_sec=jitter_max_sec,
        )

    with create_session() as owned_sess:
        return _fetch_with_session(
            owned_sess,
            url,
            method=method,
            params=params,
            data=data,
            json_body=json_body,
            headers=headers,
            timeout=timeout,
            retries=retries,
            encoding=encoding,
            min_interval_sec=min_interval_sec,
            jitter_max_sec=jitter_max_sec,
        )


def fetch_json(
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
    min_interval_sec: float = DEFAULT_DOMAIN_MIN_INTERVAL_SEC,
    jitter_max_sec: float = DEFAULT_DOMAIN_JITTER_MAX_SEC,
) -> tuple[Any, HttpResult]:
    """Fetch and parse a JSON endpoint via fetch_text."""
    res = fetch_text(
        url,
        method=method,
        params=params,
        data=data,
        json_body=json_body,
        headers=headers,
        timeout=timeout,
        retries=retries,
        encoding=encoding,
        session=session,
        min_interval_sec=min_interval_sec,
        jitter_max_sec=jitter_max_sec,
    )
    try:
        return json.loads(res.text), res
    except json.JSONDecodeError as exc:
        raise HttpFetchError(_redact_env_secrets(f"JSON decode failed for {url}: {exc}")) from None
