"""Offline unit tests for `get_sports` (ESPN) and `get_tides` (NOAA + Open-Meteo Marine)."""
import unittest

import httpx

from sports_tides import (ESPN_BASE, MARINE_URL, NOAA_PREDICTIONS_URL, NOAA_STATIONS_URL,
                          SportsClient, TidesClient)
from weather import GEOCODE_URL, WeatherClient

SAMPLE_NBA_EVENTS = [
    {
        "name": "Oklahoma City Thunder at Charlotte Hornets",
        "shortName": "OKC @ CHA",
        "competitions": [{
            "status": {"type": {"state": "pre", "shortDetail": "12/18 - 7:00 PM EST"}},
            "competitors": [
                {"homeAway": "home", "score": "0", "team": {"shortDisplayName": "Hornets", "displayName": "Charlotte Hornets", "abbreviation": "CHA"}},
                {"homeAway": "away", "score": "0", "team": {"shortDisplayName": "Thunder", "displayName": "Oklahoma City Thunder", "abbreviation": "OKC"}},
            ],
        }],
    },
    {
        "name": "Miami Heat at Boston Celtics",
        "shortName": "MIA @ BOS",
        "competitions": [{
            "status": {"type": {"state": "post", "shortDetail": "Final"}},
            "competitors": [
                {"homeAway": "home", "score": "105", "team": {"shortDisplayName": "Celtics", "displayName": "Boston Celtics", "abbreviation": "BOS"}},
                {"homeAway": "away", "score": "112", "team": {"shortDisplayName": "Heat", "displayName": "Miami Heat", "abbreviation": "MIA"}},
            ],
        }],
    },
]


class SportsClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_league_scores_team_filter_and_date(self):
        seen_urls = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen_urls.append(str(req.url))
            if "/basketball/nba/" in str(req.url):
                return httpx.Response(200, json={"events": SAMPLE_NBA_EVENTS})
            return httpx.Response(200, json={"events": []})

        client = SportsClient(home_tz="America/New_York", transport=httpx.MockTransport(handler))
        out = await client.get_sports(league="NBA")
        self.assertIn("Thunder at Hornets (12/18 - 7:00 PM EST)", out)
        self.assertIn("Heat 112, Celtics 105 (Final)", out)

        # Team-only lookup searches major leagues in parallel and matches Heat
        heat = await client.get_sports(team="Heat")
        self.assertEqual(heat, "NBA: Heat 112, Celtics 105 (Final).")

        # Explicit date passed as YYYYMMDD
        await client.get_sports(league="NBA", date="2026-12-17")
        self.assertTrue(any("dates=20261217" in u for u in seen_urls))

        # Error cases
        self.assertTrue((await client.get_sports()).startswith("failed:"))
        self.assertTrue((await client.get_sports(league="curling")).startswith("failed: unknown league"))
        self.assertIn("No games found", await client.get_sports(league="NBA", team="Dolphins"))


class TidesClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_noaa_tides_and_marine_for_default_home(self):
        station_calls = [0]

        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if url.startswith(GEOCODE_URL):
                return httpx.Response(200, json={"results": [
                    {"name": "Boca Raton", "admin1": "Florida", "country": "United States",
                     "country_code": "US", "latitude": 26.3683, "longitude": -80.1289}
                ]})
            if url.startswith(NOAA_STATIONS_URL):
                station_calls[0] += 1
                return httpx.Response(200, json={"stations": [
                    {"id": "8722816", "name": "Boca Raton, Lake Boca Raton", "state": "FL", "lat": 26.3433, "lng": -80.0767},
                    {"id": "9414290", "name": "San Francisco", "state": "CA", "lat": 37.8063, "lng": -122.4659},
                ]})
            if url.startswith(NOAA_PREDICTIONS_URL):
                self.assertEqual(req.url.params["station"], "8722816")
                return httpx.Response(200, json={"predictions": [
                    {"t": "2026-12-18 03:26", "v": "2.201", "type": "H"},
                    {"t": "2026-12-18 09:42", "v": "0.48", "type": "L"},
                    {"t": "2026-12-18 15:30", "v": "2.153", "type": "H"},
                ]})
            if url.startswith(MARINE_URL):
                # Marine request uses coastal NOAA station coordinates
                self.assertEqual(req.url.params["latitude"], "26.3433")
                return httpx.Response(200, json={"current": {
                    "wave_height": 6.1, "wave_period": 6.5, "sea_surface_temperature": 79.6,
                }})
            return httpx.Response(404)

        tr = httpx.MockTransport(handler)
        wc = WeatherClient(units="fahrenheit", default_location="Boca Raton, FL", transport=tr)
        tc = TidesClient(wc, home_tz="America/New_York", transport=tr)

        out = await tc.get_tides()
        self.assertIn("Boca Raton, Lake Boca Raton, FL (NOAA 8722816) tides (today):", out)
        self.assertIn("High 3:26 AM (2.2 ft), Low 9:42 AM (0.5 ft), High 3:30 PM (2.2 ft).", out)
        self.assertIn("Ocean now: water temp 80°F, waves 6.1 ft (period 6 s).", out)

        # Station list cached across calls
        await tc.get_tides(day="tomorrow")
        self.assertEqual(station_calls[0], 1)

    async def test_international_coast_falls_back_to_marine(self):
        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if url.startswith(GEOCODE_URL):
                return httpx.Response(200, json={"results": [
                    {"name": "Lisbon", "admin1": "Lisbon", "country": "Portugal",
                     "country_code": "PT", "latitude": 38.72, "longitude": -9.14}
                ]})
            if url.startswith(NOAA_STATIONS_URL):
                return httpx.Response(200, json={"stations": [
                    {"id": "8722816", "name": "Boca Raton", "state": "FL", "lat": 26.34, "lng": -80.08},
                ]})
            if url.startswith(MARINE_URL):
                return httpx.Response(200, json={"current": {
                    "wave_height": 1.8, "wave_period": 9.2, "sea_surface_temperature": 16.4,
                }})
            return httpx.Response(404)

        tr = httpx.MockTransport(handler)
        wc = WeatherClient(units="celsius", transport=tr)
        tc = TidesClient(wc, transport=tr)
        out = await tc.get_tides("Lisbon")
        self.assertIn("no nearby US NOAA tide station", out)
        self.assertIn("Ocean now: water temp 16°C, waves 1.8 m (period 9 s).", out)


if __name__ == "__main__":
    unittest.main()
