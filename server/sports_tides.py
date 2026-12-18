"""Fast, API-key-free sports scores/schedules (ESPN) and tides/beach conditions (NOAA + Open-Meteo Marine)."""
from __future__ import annotations

import asyncio
from datetime import date as Date, datetime, timedelta
import math
import re
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx

from plugins import PluginRegistry
from weather import WeatherClient

TIMEOUT = 5.0
_UA = "nabu-voice-assistant/1.0 (local home assistant)"

ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports"
NOAA_STATIONS_URL = "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json"
NOAA_PREDICTIONS_URL = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"

_LEAGUE_PATHS: dict[str, tuple[str, str]] = {
    "nfl": ("NFL", "football/nfl"),
    "cfb": ("College Football", "football/college-football"),
    "nba": ("NBA", "basketball/nba"),
    "wnba": ("WNBA", "basketball/wnba"),
    "ncaab": ("College Basketball", "basketball/mens-college-basketball"),
    "mlb": ("MLB", "baseball/mlb"),
    "nhl": ("NHL", "hockey/nhl"),
    "epl": ("Premier League", "soccer/eng.1"),
    "mls": ("MLS", "soccer/usa.1"),
    "ucl": ("Champions League", "soccer/uefa.champions"),
    "laliga": ("La Liga", "soccer/esp.1"),
    "f1": ("Formula 1", "racing/f1"),
}

_LEAGUE_ALIASES: dict[str, str] = {
    "nfl": "nfl", "football": "nfl", "pro football": "nfl",
    "cfb": "cfb", "ncaa football": "cfb", "college football": "cfb", "ncaaf": "cfb",
    "nba": "nba", "basketball": "nba", "pro basketball": "nba",
    "wnba": "wnba",
    "ncaab": "ncaab", "college basketball": "ncaab", "ncaa basketball": "ncaab", "march madness": "ncaab",
    "mlb": "mlb", "baseball": "mlb",
    "nhl": "nhl", "hockey": "nhl",
    "epl": "epl", "premier league": "epl", "english premier league": "epl", "soccer": "epl",
    "mls": "mls", "major league soccer": "mls",
    "ucl": "ucl", "champions league": "ucl",
    "la liga": "laliga", "laliga": "laliga",
    "f1": "f1", "formula 1": "f1", "formula one": "f1",
}

_DEFAULT_SEARCH_LEAGUES = ("nfl", "nba", "nhl", "mlb")


def _resolve_league(raw: str) -> str | None:
    key = re.sub(r"\s+", " ", raw.strip().lower())
    return _LEAGUE_ALIASES.get(key)


def _format_espn_date(raw: str, today: Date) -> str | None:
    s = raw.strip().lower()
    if not s or s == "today":
        return None
    if s == "yesterday":
        return (today - timedelta(days=1)).strftime("%Y%m%d")
    if s == "tomorrow":
        return (today + timedelta(days=1)).strftime("%Y%m%d")
    m = re.fullmatch(r"(\d{4})-?(\d{2})-?(\d{2})", s)
    if m:
        return f"{m.group(1)}{m.group(2)}{m.group(3)}"
    return None


def _format_espn_event(event: dict[str, Any]) -> str:
    comps = event.get("competitions") or []
    if not comps:
        return str(event.get("name") or event.get("shortName") or "")
    comp = comps[0]
    status_type = (comp.get("status") or {}).get("type") or {}
    state = str(status_type.get("state") or "")
    detail = str(status_type.get("shortDetail") or status_type.get("description") or "")

    competitors = comp.get("competitors") or []
    if len(competitors) != 2:
        name = str(event.get("shortName") or event.get("name") or "")
        return f"{name} ({detail})" if detail else name

    # Order away @ home
    away = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])
    home = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
    a_name = str((away.get("team") or {}).get("shortDisplayName") or (away.get("team") or {}).get("abbreviation") or "Away")
    h_name = str((home.get("team") or {}).get("shortDisplayName") or (home.get("team") or {}).get("abbreviation") or "Home")

    if state == "pre":
        return f"{a_name} at {h_name} ({detail})" if detail else f"{a_name} at {h_name}"

    a_score = away.get("score", "0")
    h_score = home.get("score", "0")
    return f"{a_name} {a_score}, {h_name} {h_score} ({detail})" if detail else f"{a_name} {a_score}, {h_name} {h_score}"


def _event_matches_team(event: dict[str, Any], team_q: str) -> bool:
    q = team_q.strip().lower()
    if not q:
        return True
    for field in ("name", "shortName"):
        if q in str(event.get(field) or "").lower():
            return True
    for comp in event.get("competitions") or []:
        for c in comp.get("competitors") or []:
            t = c.get("team") or {}
            for k in ("displayName", "shortDisplayName", "name", "location", "abbreviation"):
                val = str(t.get(k) or "").lower()
                if val and (q == val or q in val):
                    return True
    return False


class SportsClient:
    """Fetches live scores and schedules from ESPN's public JSON scoreboard API."""

    def __init__(
        self,
        *,
        home_tz: str = "UTC",
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = TIMEOUT,
    ):
        self.home_tz = home_tz
        self.proxy_url = proxy_url
        self._transport = transport
        self.timeout = timeout

    def _client(self) -> httpx.AsyncClient:
        headers = {"User-Agent": _UA}
        if self._transport is not None:
            return httpx.AsyncClient(transport=self._transport, timeout=self.timeout, headers=headers)
        return httpx.AsyncClient(proxy=self.proxy_url, timeout=self.timeout, headers=headers)

    async def _fetch_league(self, c: httpx.AsyncClient, code: str, espn_date: str | None) -> tuple[str, list[dict[str, Any]]]:
        label, path = _LEAGUE_PATHS[code]
        params = {"dates": espn_date} if espn_date else None
        r = await c.get(f"{ESPN_BASE}/{path}/scoreboard", params=params)
        r.raise_for_status()
        return label, (r.json().get("events") or [])

    async def get_sports(self, league: str = "", team: str = "", date: str = "") -> str:
        today = datetime.now(ZoneInfo(self.home_tz)).date()
        espn_date = _format_espn_date(date, today) if date.strip() else None
        if date.strip() and date.strip().lower() != "today" and espn_date is None:
            return f"failed: could not parse date {date!r} (use YYYY-MM-DD, today, yesterday, or tomorrow)"

        codes: list[str] = []
        if league.strip():
            resolved = _resolve_league(league)
            if resolved is None:
                avail = ", ".join(sorted(_LEAGUE_PATHS))
                return f"failed: unknown league {league!r}; supported: {avail}"
            codes = [resolved]
        elif team.strip():
            codes = list(_DEFAULT_SEARCH_LEAGUES)
        else:
            return "failed: specify a league (e.g. NFL, NBA, NHL, MLB, EPL, F1) or a team name"

        try:
            async with self._client() as c:
                if len(codes) == 1:
                    results = [await self._fetch_league(c, codes[0], espn_date)]
                else:
                    raw_res = await asyncio.gather(
                        *(self._fetch_league(c, code, espn_date) for code in codes),
                        return_exceptions=True,
                    )
                    results = [r for r in raw_res if isinstance(r, tuple)]
        except httpx.HTTPError as e:
            return f"failed: {type(e).__name__}"

        lines: list[str] = []
        for label, events in results:
            matched = [ev for ev in events if _event_matches_team(ev, team)]
            if not matched:
                continue
            limit = 8 if len(codes) == 1 and not team.strip() else 4
            formatted = "; ".join(_format_espn_event(ev) for ev in matched[:limit])
            extra = f" (+{len(matched) - limit} more)" if len(matched) > limit else ""
            lines.append(f"{label}: {formatted}{extra}.")

        if not lines:
            if team.strip():
                return f"No games found for {team.strip()!r} on that scoreboard."
            return f"No {_LEAGUE_PATHS[codes[0]][0]} games scheduled on that scoreboard."
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tides & beach conditions (NOAA CO-OPS + Open-Meteo Marine)
# ---------------------------------------------------------------------------

def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _fmt_noaa_time(ts: str) -> str:
    try:
        dt = datetime.strptime(ts, "%Y-%m-%d %H:%M")
        return f"{dt.hour % 12 or 12}:{dt:%M %p}"
    except ValueError:
        return ts


class TidesClient:
    """Fetches NOAA CO-OPS tide predictions + Open-Meteo Marine waves & ocean temperature."""

    def __init__(
        self,
        weather_client: WeatherClient,
        *,
        home_tz: str = "UTC",
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = TIMEOUT,
    ):
        self.weather = weather_client
        self.home_tz = home_tz
        self.proxy_url = proxy_url
        self._transport = transport
        self.timeout = timeout
        self._stations: list[tuple[str, str, float, float]] | None = None  # (id, name, lat, lon)

    def _client(self) -> httpx.AsyncClient:
        headers = {"User-Agent": _UA}
        if self._transport is not None:
            return httpx.AsyncClient(transport=self._transport, timeout=self.timeout, headers=headers)
        return httpx.AsyncClient(proxy=self.proxy_url, timeout=self.timeout, headers=headers)

    async def _load_stations(self, c: httpx.AsyncClient) -> list[tuple[str, str, float, float]]:
        if self._stations is not None:
            return self._stations
        r = await c.get(NOAA_STATIONS_URL, params={"type": "tidepredictions"})
        r.raise_for_status()
        out: list[tuple[str, str, float, float]] = []
        for s in r.json().get("stations") or []:
            try:
                sid = str(s["id"])
                name = str(s.get("name") or sid).strip()
                state = str(s.get("state") or "").strip()
                label = f"{name}, {state}" if state and state.lower() not in name.lower() else name
                out.append((sid, label, float(s["lat"]), float(s["lng"])))
            except (KeyError, TypeError, ValueError):
                continue
        self._stations = out
        return out

    async def get_tides(
        self,
        location: str | None = None,
        day: Literal["today", "tomorrow"] = "today",
    ) -> str:
        loc = (location or "").strip()
        try:
            if loc:
                place = await self.weather.geocode(loc)
                if place is None:
                    return f"failed: could not find location {loc!r}"
            elif self.weather.default_place is not None:
                place = self.weather.default_place
            elif self.weather.default_location:
                place = await self.weather.geocode(self.weather.default_location)
                if place is None:
                    return f"failed: could not find default location {self.weather.default_location!r}"
            else:
                return "failed: no default location configured; specify a coastal city or set [weather].location in nabu.local.toml"

            metric = self.weather.units == "celsius"
            noaa_units = "metric" if metric else "english"
            height_unit = "m" if metric else "ft"
            deg = "°C" if metric else "°F"

            async with self._client() as c:
                station: tuple[str, str, float, float] | None = None
                try:
                    stations = await self._load_stations(c)
                    if stations:
                        best = min(stations, key=lambda s: _haversine_km(place.lat, place.lon, s[2], s[3]))
                        if _haversine_km(place.lat, place.lon, best[2], best[3]) <= 80.0:
                            station = best
                except Exception:
                    station = None

                # Use the coastal NOAA station's lat/lon for Marine API when available (inland city centers return null)
                m_lat = station[2] if station else place.lat
                m_lon = station[3] if station else place.lon

                async def _fetch_tides():
                    if station is None:
                        return None
                    params: dict[str, Any] = {
                        "product": "predictions",
                        "datum": "MLLW",
                        "interval": "hilo",
                        "time_zone": "lst_ldt",
                        "units": noaa_units,
                        "format": "json",
                        "station": station[0],
                    }
                    if day == "tomorrow":
                        tmr = (datetime.now(ZoneInfo(self.home_tz)).date() + timedelta(days=1)).strftime("%Y%m%d")
                        params["begin_date"] = tmr
                        params["end_date"] = tmr
                    else:
                        params["date"] = "today"
                    r = await c.get(NOAA_PREDICTIONS_URL, params=params)
                    r.raise_for_status()
                    return r.json().get("predictions") or []

                async def _fetch_marine():
                    try:
                        r = await c.get(
                            MARINE_URL,
                            params={
                                "latitude": m_lat,
                                "longitude": m_lon,
                                "current": "wave_height,wave_period,sea_surface_temperature",
                                "temperature_unit": "celsius" if metric else "fahrenheit",
                                "length_unit": "metric" if metric else "imperial",
                                "timezone": "auto",
                            },
                        )
                        r.raise_for_status()
                        return r.json().get("current") or {}
                    except Exception:
                        return None

                preds, marine = await asyncio.gather(_fetch_tides(), _fetch_marine())
        except httpx.HTTPError as e:
            return f"failed: {type(e).__name__}"

        lines: list[str] = []
        header = f"{station[1]} (NOAA {station[0]})" if station else place.label
        if preds:
            items = []
            for p in preds:
                kind = "High" if p.get("type") == "H" else "Low"
                t_str = _fmt_noaa_time(str(p.get("t", "")))
                try:
                    v_str = f"{float(p['v']):.1f} {height_unit}"
                except (KeyError, TypeError, ValueError):
                    v_str = ""
                items.append(f"{kind} {t_str} ({v_str})" if v_str else f"{kind} {t_str}")
            lines.append(f"{header} tides ({day}): " + ", ".join(items) + ".")
        elif station is None:
            lines.append(f"{header}: no nearby US NOAA tide station within 80 km.")

        if isinstance(marine, dict):
            m_parts: list[str] = []
            sst = marine.get("sea_surface_temperature")
            if sst is not None:
                m_parts.append(f"water temp {round(float(sst))}{deg}")
            wh = marine.get("wave_height")
            wp = marine.get("wave_period")
            if wh is not None:
                wave_str = f"waves {float(wh):.1f} {height_unit}"
                if wp is not None:
                    wave_str += f" (period {round(float(wp))} s)"
                m_parts.append(wave_str)
            if m_parts:
                lines.append("Ocean now: " + ", ".join(m_parts) + ".")

        return "\n".join(lines) if lines else f"failed: no tide or marine data available for {header}"


def register_builtin_sports_and_tides(
    registry: PluginRegistry,
    cfg: dict[str, Any],
    builtins_cfg: dict[str, Any],
):
    """Register `get_sports` and `get_tides` built-in tools."""
    home_tz = str(cfg.get("timezone", "UTC"))
    proxy = None
    if isinstance(cfg.get("search"), dict):
        proxy = cfg["search"].get("proxy")

    if builtins_cfg.get("sports", True):
        sports = SportsClient(home_tz=home_tz, proxy_url=proxy)

        async def get_sports(league: str = "", team: str = "", date: str = "") -> str:
            """Get live sports scores and game schedules from ESPN.

            Args:
                league: League name or code, e.g. "NFL", "NBA", "NHL", "MLB", "EPL", "MLS", "F1", "CFB". Optional if team is given.
                team: Optional team name or city filter, e.g. "Dolphins", "Heat", "Panthers", "Lakers".
                date: Optional date ("today", "yesterday", "tomorrow", or "YYYY-MM-DD").
            """
            return await sports.get_sports(league=league, team=team, date=date)

        registry.add_function(get_sports, trust="read_only", timeout=TIMEOUT + 1.0, source="builtin")
        registry.add_prompt(
            "Use get_sports for live sports scores and game schedules (NFL, NBA, NHL, MLB, soccer, F1) instead of web_search."
        )

    if builtins_cfg.get("tides", True):
        wcfg = cfg.get("weather") if isinstance(cfg.get("weather"), dict) else {}
        w_proxy = wcfg.get("proxy", proxy)
        weather = WeatherClient(
            units=str(wcfg.get("units", "fahrenheit")),
            default_location=wcfg.get("location"),
            default_lat=wcfg.get("lat"),
            default_lon=wcfg.get("lon"),
            default_label=wcfg.get("label"),
            proxy_url=w_proxy,
        )
        tides = TidesClient(weather, home_tz=home_tz, proxy_url=w_proxy)

        async def get_tides(
            location: str | None = None,
            day: Literal["today", "tomorrow"] = "today",
        ) -> str:
            """Get high/low tide times (NOAA) plus current ocean water temperature and wave height.

            Args:
                location: Coastal city or beach name, e.g. "Miami", "San Diego". Omit for the default home location.
                day: "today" or "tomorrow" (default "today").
            """
            return await tides.get_tides(location=location, day=day)

        registry.add_function(get_tides, trust="read_only", timeout=TIMEOUT + 2.0, source="builtin")
        registry.add_prompt(
            "Use get_tides for high/low tide times, ocean water temperature, and wave/surf conditions instead of web_search."
        )
