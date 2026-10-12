"""Budget actual network attempts using Open-Meteo's weighted free-tier calls."""

import logging
import math
import time
from collections import deque
from datetime import date, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit

import requests
import requests_cache
from requests.adapters import HTTPAdapter

# Published free-tier limits. Rolling windows are conservative relative to the
# server's calendar windows. Budgets are local to one import process/session.
CALL_LIMITS = ((60, 600), (3600, 5000), (86400, 10000))
MAX_LOCATIONS_PER_REQUEST = 100
RETRY_ATTEMPTS = 5
RETRY_BACKOFF = 0.2


def location_call_weight(start_date, end_date, variable_count):
    """One model, hourly variables, inclusive archive start/end dates.

    Mirrors ForecastApiResult.calculateQueryWeight in the Open-Meteo server:
    max(1, variables/10, variables/10 * days/14) for each location.
    """
    days = (date.fromisoformat(str(end_date)) - date.fromisoformat(str(start_date))).days + 1
    if days <= 0 or variable_count <= 0:
        raise ValueError("Open-Meteo requires a nonempty date range and variables")
    fraction = variable_count / 10.0
    return max(1.0, fraction, fraction * days / 14.0)


def request_call_weight(url):
    params = parse_qs(urlsplit(url).query)
    locations = len(params["latitude"][0].split(","))
    variables = len(params["hourly"][0].split(","))
    weight = location_call_weight(params["start_date"][0], params["end_date"][0], variables)
    # Rounding up once per HTTP attempt gives headroom for fractional accounting.
    return math.ceil(locations * weight)


def location_batch_size(start_date, end_date, variable_count):
    weight = location_call_weight(start_date, end_date, variable_count)
    size = min(MAX_LOCATIONS_PER_REQUEST, math.floor(CALL_LIMITS[0][1] / weight))
    if size < 1:
        raise ValueError(
            "One Open-Meteo location exceeds the minute budget; shorten the date range or reduce variables"
        )
    return size


class WeightedRateLimiter:
    def __init__(self, *, clock=time.monotonic, sleep=time.sleep, log=None, limits=CALL_LIMITS):
        self.clock = clock
        self.sleep = sleep
        self.log = log or logging.getLogger(__name__)
        self.limits = limits
        self.events = deque()

    def acquire(self, weight):
        if not math.isfinite(weight) or weight <= 0 or weight > min(limit for _, limit in self.limits):
            raise ValueError(f"Invalid Open-Meteo request weight: {weight}")
        while True:
            now = self.clock()
            longest_window = max(window for window, _ in self.limits)
            while self.events and self.events[0][0] <= now - longest_window:
                self.events.popleft()
            delay = 0.0
            for window, limit in self.limits:
                active = [(stamp, used) for stamp, used in self.events if stamp > now - window]
                total = sum(used for _, used in active)
                if total + weight <= limit:
                    continue
                for stamp, used in active:
                    total -= used
                    if total + weight <= limit:
                        delay = max(delay, stamp + window - now)
                        break
            if delay <= 0:
                self.events.append((now, weight))
                return
            self.log.info("Open-Meteo: waiting %.1f seconds for weighted API quota", delay)
            self.sleep(delay)

    def finish_attempt(self):
        # This importer sends sequentially. Keep each reservation alive from the
        # response headers/error onward, since the server bills after processing.
        _, weight = self.events[-1]
        self.events[-1] = (self.clock(), weight)


def retry_delay(response, attempt, *, wall_clock=time.time):
    """Honor Retry-After seconds or HTTP-date; otherwise use the API error scope."""
    backoff = RETRY_BACKOFF * 2**attempt
    header = response.headers.get("Retry-After")
    if header:
        try:
            return max(backoff, float(header))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(header)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return max(backoff, parsed.timestamp() - wall_clock())
            except (ValueError, TypeError, OverflowError):
                pass
    if response.status_code == 429:
        try:
            reason = str(response.json().get("reason", "")).lower()
        except (ValueError, AttributeError):
            reason = ""
        if "daily" in reason:
            return 86400.0
        if "hourly" in reason:
            return 3600.0
        return 60.0
    return backoff


class RateLimitedAdapter(HTTPAdapter):
    """A cache hit never reaches this adapter; every retry reserves quota again."""

    def __init__(self, limiter, *, retries=RETRY_ATTEMPTS):
        super().__init__(max_retries=0)  # No hidden urllib3 retries outside the limiter.
        self.limiter = limiter
        self.retries = retries

    def send(self, request, **kwargs):
        weight = request_call_weight(request.url)
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = (10, 120)
        for attempt in range(self.retries + 1):
            self.limiter.acquire(weight)
            try:
                response = super().send(request, **kwargs)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == self.retries:
                    raise
                self.limiter.sleep(RETRY_BACKOFF * 2**attempt)
                continue
            finally:
                self.limiter.finish_attempt()
            if response.status_code not in (429, 500, 502, 503, 504) or attempt == self.retries:
                return response
            delay = retry_delay(response, attempt)
            response.close()
            self.limiter.log.info("Open-Meteo: HTTP %d; retrying in %.1f seconds", response.status_code, delay)
            self.limiter.sleep(delay)
        raise AssertionError("Unreachable retry state")


def create_session(log):
    session = requests_cache.CachedSession(".cache", expire_after=-1)
    session.mount("https://archive-api.open-meteo.com/", RateLimitedAdapter(WeightedRateLimiter(log=log)))
    return session
