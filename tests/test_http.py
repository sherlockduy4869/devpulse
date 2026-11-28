from datetime import UTC, datetime

import pytest
import requests

from devpulse.common.http import (
    backoff_delay,
    compute_retry_wait,
    github_primary_limit_wait,
    parse_retry_after,
)


def make_response(status: int, headers: dict[str, str] | None = None) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.headers.update(headers or {})
    return response


# --- parse_retry_after ---------------------------------------------------------------


def test_retry_after_in_seconds():
    assert parse_retry_after("7") == 7.0


def test_retry_after_as_http_date():
    now = datetime(2026, 11, 20, 9, 0, 0, tzinfo=UTC)
    assert parse_retry_after("Fri, 20 Nov 2026 09:00:30 GMT", now=now) == 30.0


@pytest.mark.parametrize("value", [None, "", "soon"])
def test_retry_after_missing_or_invalid(value):
    assert parse_retry_after(value) is None


# --- backoff_delay -------------------------------------------------------------------


@pytest.mark.parametrize("attempt", [1, 2, 3, 10])
def test_backoff_stays_within_bounds(attempt):
    upper = min(30.0, 2**attempt)
    for _ in range(200):
        assert 0 <= backoff_delay(attempt) <= upper


# --- github_primary_limit_wait -------------------------------------------------------


def test_github_exhausted_quota_waits_until_reset():
    response = make_response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1100"})
    assert github_primary_limit_wait(response, now=1000) == 100


def test_github_quota_not_exhausted():
    response = make_response(403, {"x-ratelimit-remaining": "42"})
    assert github_primary_limit_wait(response) is None


# --- compute_retry_wait: the decision table ------------------------------------------


@pytest.mark.parametrize("status", [200, 201, 400, 401, 403, 404])
def test_not_retried(status):
    assert compute_retry_wait(make_response(status), attempt=1) is None


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_server_errors_are_retried_with_backoff(status):
    wait = compute_retry_wait(make_response(status), attempt=1)
    assert wait is not None and 0 <= wait <= 2


def test_429_honours_retry_after():
    assert compute_retry_wait(make_response(429, {"Retry-After": "7"}), attempt=1) == 7.0
