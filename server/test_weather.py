"""Offline unit tests for the Open-Meteo weather tool (`server/weather.py`)."""
import unittest

import httpx

from plugins import build_registry
from weather import AIR_QUALITY_URL, FORECAST_URL, GEOCODE_URL, WeatherClient

SAMPLE_AQ = {
    "current": {
        "us_aqi": 32,
        "pm2_5": 6.4,
        "uv_index": 4.2,
    }
}

SAMPLE_FORECAST = {
    "current": {
        "time": "2026-12-18T14:00",
        "temperature_2m": 42.3,
        "apparent_temperature": 36.8,
        "relative_humidity_2m": 58,
        "precipitation": 0.0,
        "weather_code": 2,
        "wind_speed_10m": 9.4,
    },
    "hourly": {
        "time": [
            "2026-12-18T13:00",
            "2026-12-18T14:00",
            "2026-12-18T15:00",
            "2026-12-18T18:00",
            "2026-12-18T20:00",
        ],
        "temperature_2m": [41.0, 42.3, 44.1, 40.2, 37.9],
        "precipitation_probability": [0, 10, 20, 45, 65],
        "weather_code": [2, 2, 2, 61, 61],
    },
    "daily": {
        "time": ["2026-12-18", "2026-12-19", "2026-12-20"],
        "weather_code": [2, 61, 0],
        "temperature_2m_max": [45.2, 48.1, 39.6],
        "temperature_2m_min": [33.1, 38.7, 28.4],
        "precipitation_probability_max": [65, 80, 5],
        "sunrise": ["2026-12-18T07:04", "2026-12-19T07:05", "2026-12-20T07:05"],
        "sunset": ["2026-12-18T17:32", "2026-12-19T17:33", "2026-12-20T17:33"],
        "uv_index_max": [5.8, 4.1, 6.2],
    },
}


class WeatherClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_geocode_qualifier_matching_and_cache(self):
        calls = []

        def handler(req: httpx.Request) -> httpx.Response:
            calls.append(str(req.url))
            if str(req.url).startswith(GEOCODE_URL):
                return httpx.Response(200, json={
                    "results": [
                        {"name": "Portland", "admin1": "Maine", "country": "United States",
                         "country_code": "US", "latitude": 43.66, "longitude": -70.26},
                        {"name": "Portland", "admin1": "Oregon", "country": "United States",
                         "country_code": "US", "latitude": 45.52, "longitude": -122.68},
                    ]
                })
            if str(req.url).startswith(FORECAST_URL):
                self.assertEqual(req.url.params["latitude"], "45.52")
                self.assertEqual(req.url.params["temperature_unit"], "fahrenheit")
                self.assertEqual(req.url.params["wind_speed_unit"], "mph")
                return httpx.Response(200, json=SAMPLE_FORECAST)
            if str(req.url).startswith(AIR_QUALITY_URL):
                return httpx.Response(200, json=SAMPLE_AQ)
            return httpx.Response(404)

        client = WeatherClient(units="fahrenheit", transport=httpx.MockTransport(handler))
        out1 = await client.get_weather("Portland, OR", days=2)
        self.assertIn("Portland, Oregon, United States now: 42°F (feels like 37°F), Partly cloudy, wind 9 mph, humidity 58%.", out1)
        self.assertIn("Next 12h: 38–44°F, rain chance up to 65% around 8 PM.", out1)
        self.assertIn("Sun & air: sunrise 7:04 AM, sunset 5:32 PM, UV now 4 (max 6), air quality good (US AQI 32).", out1)
        self.assertIn("Today (Fri Dec 18): Partly cloudy, high 45°F / low 33°F, rain 65%.", out1)
        self.assertIn("Tomorrow (Sat Dec 19): Light rain, high 48°F / low 39°F, rain 80%.", out1)
        self.assertNotIn("Dec 20", out1)

        # Second call uses cached geocode (only 1 forecast HTTP request added)
        await client.get_weather("portland, or", days=2)
        self.assertEqual(sum(1 for u in calls if u.startswith(GEOCODE_URL)), 1)
        self.assertEqual(sum(1 for u in calls if u.startswith(FORECAST_URL)), 2)

    async def test_default_lat_lon_and_celsius(self):
        seen_params = {}

        def handler(req: httpx.Request) -> httpx.Response:
            if str(req.url).startswith(AIR_QUALITY_URL):
                return httpx.Response(200, json=SAMPLE_AQ)
            self.assertTrue(str(req.url).startswith(FORECAST_URL))
            seen_params.update(req.url.params)
            return httpx.Response(200, json=SAMPLE_FORECAST)

        client = WeatherClient(
            units="celsius",
            default_lat=35.68,
            default_lon=139.76,
            default_label="Tokyo",
            transport=httpx.MockTransport(handler),
        )
        out = await client.get_weather()
        self.assertEqual(seen_params["temperature_unit"], "celsius")
        self.assertEqual(seen_params["wind_speed_unit"], "kmh")
        self.assertIn("Tokyo now: 42°C", out)
        self.assertIn("wind 9 kmh", out)

    async def test_errors_and_missing_default(self):
        def handler(req: httpx.Request) -> httpx.Response:
            if "nowhere" in str(req.url).lower():
                return httpx.Response(200, json={})
            return httpx.Response(503)

        client = WeatherClient(transport=httpx.MockTransport(handler))
        self.assertIn("no default location", await client.get_weather())
        self.assertIn("could not find location", await client.get_weather("Nowhereville"))
        self.assertTrue((await client.get_weather("Boston")).startswith("failed: HTTPStatusError"))

    async def test_registry_toggle(self):
        off = {
            "conversions": False, "time": False, "end_session": False, "timers": False,
            "voice_style": False, "wikipedia": False, "finance": False, "news": False,
            "dictionary": False, "sports": False, "tides": False, "lists": False,
        }
        reg_on = await build_registry({"builtins": {**off, "weather": True}})
        self.assertEqual([t.name for t in reg_on.tools], ["get_weather"])

        reg_off = await build_registry({"builtins": {**off, "weather": False}})
        self.assertEqual(reg_off.tools, [])


if __name__ == "__main__":
    unittest.main()
