"""Polite downloads: spaced-out requests, and retries for temporary failures only."""

import http.client
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

log = logging.getLogger("bronze")

TIMEOUT_SECONDS = 180
MAX_ATTEMPTS = 5
MAX_WAIT_SECONDS = 600  # if a server asks for longer than this, fail and let the user rerun
TEMPORARY_STATUSES = {429, 500, 502, 503, 504}


class DownloadError(Exception):
    pass


def retry_after_seconds(value: str | None) -> float | None:
    """Retry-After is either a number of seconds or a date."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


class Downloader:
    """Downloads from one API, keeping a minimum time between requests, retries included."""

    def __init__(self, seconds_between_requests: float):
        self.interval = seconds_between_requests
        self.next_allowed = 0.0

    def get(self, url: str) -> bytes:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            time.sleep(max(0.0, self.next_allowed - time.monotonic()))
            self.next_allowed = time.monotonic() + self.interval
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "python-loader/1.0"})
                with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                    return response.read()
            except urllib.error.HTTPError as error:
                problem = f"HTTP {error.code}: {error.read(300).decode(errors='replace')}"
                if error.code not in TEMPORARY_STATUSES:
                    raise DownloadError(problem) from error
                wait = retry_after_seconds(error.headers.get("Retry-After"))
                if wait is None:
                    wait = 60 if error.code == 429 else 5 * 2 ** (attempt - 1)
            except (OSError, http.client.HTTPException) as error:
                # No connection, timeout, or a connection dropped halfway through.
                problem = f"network error: {error!r}"
                wait = 5 * 2 ** (attempt - 1)

            if wait > MAX_WAIT_SECONDS:
                raise DownloadError(f"{problem} (server asks to wait {wait:.0f}s)")
            if attempt < MAX_ATTEMPTS:
                log.warning("  %s; attempt %d of %d failed", problem, attempt, MAX_ATTEMPTS)
                self.next_allowed = max(self.next_allowed, time.monotonic() + wait)
        raise DownloadError(f"gave up after {MAX_ATTEMPTS} attempts, last {problem}")
