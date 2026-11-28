"""Resilient HTTP client shared by the Jira and GitHub connectors.

Retry policy:
- 2xx                          -> return the response
- 429, 500, 502, 503, 504      -> retry (honour Retry-After, else exponential backoff)
- 403/429 + x-ratelimit-remaining: 0 (GitHub primary quota) -> wait until x-ratelimit-reset
- connection error / timeout   -> retry with exponential backoff
- any other 4xx                -> raise immediately (retrying cannot fix our own mistake)
"""

import logging
import random
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import requests

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
DEFAULT_TIMEOUT = (5.0, 30.0)  # (connect, read) in seconds


class RateLimitWaitTooLongError(Exception):
    """The API asks us to wait longer than we accept (waiting burns warehouse credits)."""


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Return the wait in seconds from a Retry-After header (seconds or HTTP-date), or None."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        retry_at = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=UTC)
    now = now or datetime.now(UTC)
    return max(0.0, (retry_at - now).total_seconds())


def backoff_delay(attempt: int, base: float = 1.0, cap: float = 30.0) -> float:
    """Exponential backoff with full jitter: a random value in [0, min(cap, base * 2**attempt)]."""
    return random.uniform(0, min(cap, base * 2**attempt))  # noqa: S311 - jitter, not security


def github_primary_limit_wait(
    response: requests.Response, now: float | None = None
) -> float | None:
    """Seconds until GitHub resets an exhausted primary quota, or None if not exhausted."""
    if response.headers.get("x-ratelimit-remaining") != "0":
        return None
    reset = response.headers.get("x-ratelimit-reset", "")
    if not reset.isdigit():
        return None
    now = time.time() if now is None else now
    return max(0.0, int(reset) - now)


def compute_retry_wait(response: requests.Response, attempt: int) -> float | None:
    """Seconds to wait before retrying this response, or None if it must not be retried."""
    if response.status_code in (403, 429):
        primary_wait = github_primary_limit_wait(response)
        if primary_wait is not None:
            return primary_wait
    if response.status_code not in RETRYABLE_STATUS:
        return None
    retry_after = parse_retry_after(response.headers.get("Retry-After"))
    return retry_after if retry_after is not None else backoff_delay(attempt)


class HttpClient:
    """Thin wrapper around requests.Session with timeouts and a retry policy.

    The client never reads environment variables or secrets itself: callers pass headers
    and auth in. The same code therefore runs locally (.env) and inside Snowflake (SECRET).
    """

    def __init__(
        self,
        base_url: str,
        headers: dict[str, str] | None = None,
        auth: requests.auth.AuthBase | None = None,
        timeout: tuple[float, float] = DEFAULT_TIMEOUT,
        max_attempts: int = 5,
        max_wait: float = 60.0,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.max_wait = max_wait
        self.session = session or requests.Session()
        self.session.headers.update(headers or {})
        if auth is not None:
            self.session.auth = auth

    def get_json(self, path_or_url: str, params: dict | None = None) -> dict | list:
        """GET a path (relative to base_url) or an absolute URL and decode the JSON body."""
        return self.request("GET", path_or_url, params=params).json()

    def request(self, method: str, path_or_url: str, **kwargs) -> requests.Response:
        """Send a request, retrying transient failures according to the module policy."""
        url = self._build_url(path_or_url)
        for attempt in range(1, self.max_attempts + 1):
            is_last_attempt = attempt == self.max_attempts
            try:
                response = self.session.request(method, url, timeout=self.timeout, **kwargs)
            except (requests.ConnectionError, requests.Timeout) as exc:
                if is_last_attempt:
                    raise
                delay = backoff_delay(attempt)
                logger.warning(
                    "%s %s -> %s, retry %d/%d in %.1fs",
                    method,
                    url,
                    type(exc).__name__,
                    attempt,
                    self.max_attempts,
                    delay,
                )
                time.sleep(delay)
                continue

            wait = compute_retry_wait(response, attempt)
            if wait is None or is_last_attempt:
                response.raise_for_status()  # 2xx: no-op; 4xx/5xx: raises requests.HTTPError
                return response
            if wait > self.max_wait:
                raise RateLimitWaitTooLongError(
                    f"{method} {url} asks to wait {wait:.0f}s (max {self.max_wait:.0f}s)"
                )
            logger.warning(
                "%s %s -> HTTP %d, retry %d/%d in %.1fs",
                method,
                url,
                response.status_code,
                attempt,
                self.max_attempts,
                wait,
            )
            time.sleep(wait)
        raise RuntimeError("unreachable: the loop always returns or raises")

    def _build_url(self, path_or_url: str) -> str:
        if path_or_url.startswith(("http://", "https://")):
            return path_or_url  # e.g. a 'next' link returned by GitHub pagination
        return f"{self.base_url}/{path_or_url.lstrip('/')}"
