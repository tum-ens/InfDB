"""Weighted budgets, retry accounting and real SDK/cache transport integration."""

import importlib.util
import io
import logging
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import openmeteo_requests
import requests
import requests_cache
from requests.adapters import HTTPAdapter
from test_openmeteo_failures import importer_namespace
from urllib3.response import HTTPResponse

SOURCE = Path(__file__).resolve().parents[1] / "src" / "openmeteo_http.py"
SPEC = importlib.util.spec_from_file_location("openmeteo_http_under_test", SOURCE)
if SPEC is None or SPEC.loader is None:
    raise ImportError("Repository test module could not be loaded")
http = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(http)


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.delays = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.delays.append(seconds)
        self.now += seconds


def prepared_request(locations=1, variables=1, start="2025-01-01", end="2025-01-14"):
    return requests.Request(
        "GET",
        "https://archive-api.open-meteo.com/v1/archive",
        params={
            "latitude": ",".join(["48.7"] * locations),
            "longitude": ",".join(["11.2"] * locations),
            "hourly": ",".join(["temperature_2m"] * variables),
            "start_date": start,
            "end_date": end,
        },
    ).prepare()


def response_for(request, status=200, headers=None, content=b""):
    response = requests.Response()
    response.status_code = status
    response.headers.update(headers or {})
    response.url = request.url
    response.request = request
    response.raw = HTTPResponse(body=io.BytesIO(content), request_url=request.url)
    response._content = content
    return response


class OpenMeteoRateLimitTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.limiter = http.WeightedRateLimiter(clock=self.clock.monotonic, sleep=self.clock.sleep)

    def test_weight_matches_server_fractional_formula_and_inclusive_dates(self):
        self.assertEqual(http.location_call_weight("2025-01-01", "2025-01-14", 15), 1.5)
        self.assertEqual(http.location_call_weight("2025-01-01", "2025-01-28", 15), 3)
        # A single variable/year is ~2.61, not 26.07: variables fraction is NOT clamped to 1 first.
        self.assertAlmostEqual(http.location_call_weight("2025-01-01", "2025-12-31", 1), 365 / 140)
        self.assertEqual(http.request_call_weight(prepared_request(100, end="2025-12-31").url), 261)
        self.assertAlmostEqual(http.location_call_weight("2024-01-01", "2024-12-31", 1), 366 / 140)

    def test_heavy_batches_fit_minute_budget(self):
        size = http.location_batch_size("2020-01-01", "2024-12-31", 3)
        self.assertEqual(size, 15)
        request = prepared_request(size, 3, "2020-01-01", "2024-12-31")
        self.assertLessEqual(http.request_call_weight(request.url), 600)
        self.assertGreater(http.request_call_weight(prepared_request(size + 1, 3, "2020-01-01", "2024-12-31").url), 600)
        self.assertEqual(http.location_batch_size("2025-01-01", "2025-01-14", 1), 100)

    def test_all_windows_apply_and_expire_at_the_boundary(self):
        limiter = http.WeightedRateLimiter(
            clock=self.clock.monotonic, sleep=self.clock.sleep, limits=((10, 10), (100, 15), (1000, 20))
        )
        for weight in (10, 5, 5, 1):
            limiter.acquire(weight)
        self.assertEqual(self.clock.delays, [10, 90, 900])
        self.assertEqual(self.clock.now, 1000)

    def test_actual_minute_budget_counts_locations_not_http_requests(self):
        for _ in range(3):
            self.limiter.acquire(http.request_call_weight(prepared_request(100, end="2025-12-31").url))
        self.assertEqual(self.clock.delays, [60])
        self.assertEqual(len(self.limiter.events), 3)

    def test_budget_waits_from_response_completion_after_slow_requests(self):
        self.limiter.acquire(500)
        self.clock.now = 30  # Time spent waiting for server processing / response headers.
        self.limiter.finish_attempt()
        self.limiter.acquire(200)
        self.assertEqual(self.clock.delays, [60])
        self.assertEqual(self.clock.now, 90)

    def test_429_retries_reserve_again_and_honor_retry_after(self):
        request = prepared_request(100, end="2025-12-31")
        adapter = http.RateLimitedAdapter(self.limiter, retries=2)
        responses = [
            response_for(request, 429, {"Retry-After": "10"}),
            response_for(request, 503, {"Retry-After": "20"}),
            response_for(request),
        ]
        with patch.object(HTTPAdapter, "send", side_effect=responses) as send:
            self.assertEqual(adapter.send(request).status_code, 200)
        self.assertEqual(send.call_count, 3)
        self.assertEqual(self.clock.delays, [10, 20, 30])
        self.assertEqual([weight for _, weight in self.limiter.events], [261, 261, 261])
        self.assertEqual(adapter.max_retries.total, 0)

    def test_connection_retries_are_bounded_and_counted(self):
        adapter = http.RateLimitedAdapter(self.limiter, retries=1)
        with patch.object(HTTPAdapter, "send", side_effect=requests.ConnectionError("offline")) as send:
            with self.assertRaises(requests.ConnectionError):
                adapter.send(prepared_request())
        self.assertEqual(send.call_count, 2)
        self.assertEqual(len(self.limiter.events), 2)

    def test_non_retryable_http_failure_does_not_loop(self):
        request = prepared_request()
        with patch.object(HTTPAdapter, "send", return_value=response_for(request, 400)) as send:
            response = http.RateLimitedAdapter(self.limiter).send(request)
        self.assertEqual(response.status_code, 400)
        send.assert_called_once()

    def test_retry_after_http_dates_invalid_headers_and_longer_limits(self):
        request = prepared_request()
        dated = response_for(request, 429, {"Retry-After": "Thu, 01 Jan 1970 00:02:00 GMT"})
        self.assertEqual(http.retry_delay(dated, 0, wall_clock=lambda: 100), 20)
        legacy = response_for(request, 429, {"Retry-After": "Thu Jan  1 00:02:00 1970"})
        self.assertEqual(http.retry_delay(legacy, 0, wall_clock=lambda: 100), 20)
        invalid = response_for(
            request, 429, {"Retry-After": "invalid"}, b'{"reason":"Hourly API request limit exceeded"}'
        )
        self.assertEqual(http.retry_delay(invalid, 0), 3600)
        daily = response_for(request, 429, content=b'{"reason":"Daily API request limit exceeded"}')
        self.assertEqual(http.retry_delay(daily, 0), 86400)
        self.assertEqual(http.retry_delay(response_for(request, 429), 0), 60)

    def test_real_cache_and_sdk_do_not_spend_quota_on_cache_hits(self):
        session = requests_cache.CachedSession(backend="memory", expire_after=-1)
        with patch.object(http.requests_cache, "CachedSession", return_value=session):
            with patch.object(http, "WeightedRateLimiter", return_value=self.limiter):
                actual_session = http.create_session(logging.getLogger("openmeteo-test"))
        client = openmeteo_requests.Client(session=actual_session)
        params = {
            "latitude": "48.7",
            "longitude": "11.2",
            "hourly": "temperature_2m",
            "start_date": "2025-01-01",
            "end_date": "2025-01-14",
        }
        with patch.object(HTTPAdapter, "send", side_effect=lambda request, **kwargs: response_for(request)) as send:
            for _ in range(3):
                self.assertEqual(client.weather_api("https://archive-api.open-meteo.com/v1/archive", params=params), [])
        self.assertEqual(send.call_count, 1)
        self.assertEqual(list(self.limiter.events), [(0, 1)])
        session.close()

    def test_real_fetch_uses_weighted_batch_size(self):
        import pandas as pd

        namespace = importer_namespace()
        namespace["location_batch_size"] = http.location_batch_size
        infdb = MagicMock()
        values = {"start_time": "2020-01-01", "end_time": "2024-12-31", "schema": "opendata", "prefix": "openmeteo"}
        infdb.get_config_value.side_effect = lambda keys: values[keys[-1]]
        locations = pd.DataFrame({"id": range(35), "latitude": [48.7] * 35, "longitude": [11.2] * 35})
        client = namespace["openmeteo_requests"].Client.return_value
        client.weather_api.return_value = []  # Stop before inserts; inspect the actual first API batch.
        with self.assertRaisesRegex(RuntimeError, "0 locations for 15"):
            namespace["fetch_timeseries"](
                locations, MagicMock(), infdb, ["temperature_2m", "wind_speed_10m", "precipitation"]
            )
        params = client.weather_api.call_args.kwargs["params"]
        self.assertEqual(len(params["latitude"].split(",")), 15)

    def test_invalid_or_impossible_request_fails_before_database_modification(self):
        namespace = importer_namespace()
        namespace["location_batch_size"] = http.location_batch_size
        infdb = MagicMock()
        infdb.get_config_value.side_effect = lambda keys: {"start_time": "2025-01-02", "end_time": "2025-01-01"}[
            keys[-1]
        ]
        with self.assertRaises(ValueError):
            namespace["fetch_timeseries"](MagicMock(), MagicMock(), infdb, ["temperature_2m"])
        infdb.connect.assert_not_called()
        with self.assertRaises(ValueError):
            http.location_batch_size("1940-01-01", "2025-12-31", 10)


if __name__ == "__main__":
    unittest.main()
