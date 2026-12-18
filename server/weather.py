"""Fast, API-key-free weather tool backed by Open-Meteo (geocoding + forecast).

Routed through nabu's egress proxy when configured. Uses an in-memory geocoding cache only
(no database required).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date as Date, datetime
import re
from typing import Any

import httpx

from plugins import PluginRegistry

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
TIMEOUT = 5.0
_MAX_CACHE = 128

# WMO Weather interpretation codes (https://open-meteo.com/en/docs)
_WMO_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Light rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Light snow",
    73: "Moderate snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light rain showers",
    81: "Moderate rain showers",
    82: "Heavy rain showers",
    85: "Light snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}

_US_STATES: dict[str, str] = {
    "al": "alabama", "ak": "alaska", "az": "arizona", "ar": "arkansas", "ca": "california",
    "co": "colorado", "ct": "connecticut", "de": "delaware", "dc": "district of columbia",
    "fl": "florida", "ga": "georgia", "hi": "hawaii", "id": "idaho", "il": "illinois",
    "in": "indiana", "ia": "iowa", "ks": "kansas", "ky": "kentucky", "la": "louisiana",
    "me": "maine", "md": "maryland", "ma": "massachusetts", "mi": "michigan", "mn": "minnesota",
    "ms": "mississippi", "mo": "missouri", "mt": "montana", "ne": "nebraska", "nv": "nevada",
    "nh": "new hampshire", "nj": "new jersey", "nm": "new mexico", "ny": "new york",
    "nc": "north carolina", "nd": "north dakota", "oh": "ohio", "ok": "oklahoma", "or": "oregon",
    "pa": "pennsylvania", "ri": "rhode island", "sc": "south carolina", "sd": "south dakota",
    "tn": "tennessee", "tx": "texas", "ut": "utah", "vt": "vermont", "va": "virginia",
    "wa": "washington", "wv": "west virginia", "wi": "wisconsin", "wy": "wyoming",
}


@dataclass(frozen=True)
class Place:
    label: str
    lat: float
    lon: float


def _wmo_text(code: Any) -> str:
    try:
        return _WMO_CODES.get(int(code), f"Weather code {code}")
    except (TypeError, ValueError):
        return "Unknown"


def _fmt_place(item: dict[str, Any]) -> str:
    parts = [str(item.get("name", "")).strip()]
    admin1 = str(item.get("admin1") or "").strip()
    country = str(item.get("country") or "").strip()
    if admin1 and admin1.lower() != parts[0].lower():
        parts.append(admin1)
    if country and country.lower() not in {p.lower() for p in parts}:
        parts.append(country)
    return ", ".join(p for p in parts if p)


def _match_qualifier(item: dict[str, Any], qual: str) -> bool:
    q = re.sub(r"[.,]+", "", qual.strip().lower())
    if not q:
        return True
    expanded = _US_STATES.get(q, q)
    fields = [
        str(item.get("admin1") or "").lower(),
        str(item.get("admin2") or "").lower(),
        str(item.get("country") or "").lower(),
        str(item.get("country_code") or "").lower(),
    ]
    if q in ("uk", "gb", "britain") and "gb" in fields:
        return True
    if q in ("us", "usa") and "us" in fields:
        return True
    return any(f == q or f == expanded or expanded in f for f in fields if f)


def _fmt_hour(iso_ts: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_ts)
        return f"{dt.hour % 12 or 12} {dt:%p}"
    except ValueError:
        return iso_ts


def _fmt_clock(iso_ts: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_ts)
        return f"{dt.hour % 12 or 12}:{dt:%M %p}"
    except ValueError:
        return iso_ts


def _aqi_category(aqi: float) -> str:
    if aqi <= 50:
        return "good"
    if aqi <= 100:
        return "moderate"
    if aqi <= 150:
        return "unhealthy for sensitive groups"
    if aqi <= 200:
        return "unhealthy"
    if aqi <= 300:
        return "very unhealthy"
    return "hazardous"


def _fmt_day_label(iso_day: str, idx: int) -> str:
    try:
        d = Date.fromisoformat(iso_day)
        short = f"{d:%a %b} {d.day}"
    except ValueError:
        short = iso_day
    if idx == 0:
        return f"Today ({short})"
    if idx == 1:
        return f"Tomorrow ({short})"
    return short


def _round_num(val: Any) -> str:
    try:
        return str(round(float(val)))
    except (TypeError, ValueError):
        return "?"


class WeatherClient:
    """Fetches weather from Open-Meteo with an in-memory geocoding cache."""

    def __init__(
        self,
        *,
        units: str = "fahrenheit",
        default_location: str | None = None,
        default_lat: float | None = None,
        default_lon: float | None = None,
        default_label: str | None = None,
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = TIMEOUT,
    ):
        u = units.strip().lower()
        self.units = "celsius" if u in ("c", "celsius", "metric") else "fahrenheit"
        self.default_location = default_location.strip() if default_location else None
        self.default_place = (
            Place(label=(default_label or default_location or "Home").strip(),
                  lat=float(default_lat), lon=float(default_lon))
            if default_lat is not None and default_lon is not None
            else None
        )
        self.proxy_url = proxy_url
        self._transport = transport
        self.timeout = timeout
        self._geo_cache: dict[str, Place] = {}

    def _client(self) -> httpx.AsyncClient:
        if self._transport is not None:
            return httpx.AsyncClient(transport=self._transport, timeout=self.timeout)
        return httpx.AsyncClient(proxy=self.proxy_url, timeout=self.timeout)

    async def geocode(self, query: str) -> Place | None:
        raw = re.sub(r"\s+", " ", query.strip())
        if not raw:
            return None
        key = raw.lower()
        if key in self._geo_cache:
            return self._geo_cache[key]

        city, qualifier = raw, ""
        if "," in raw:
            parts = [p.strip() for p in raw.split(",", 1)]
            city, qualifier = parts[0], parts[1]

        async with self._client() as c:
            results: list[dict[str, Any]] = []
            # Try full query first unless there's a comma (Open-Meteo geocoding prefers bare city name)
            search_terms = [city, raw] if qualifier else [raw]
            for term in search_terms:
                if not term:
                    continue
                r = await c.get(
                    GEOCODE_URL,
                    params={"name": term, "count": 10 if qualifier else 5, "language": "en", "format": "json"},
                )
                r.raise_for_status()
                results = r.json().get("results") or []
                if results:
                    break

        if not results:
            return None

        chosen = results[0]
        if qualifier:
            for item in results:
                if _match_qualifier(item, qualifier):
                    chosen = item
                    break

        place = Place(
            label=_fmt_place(chosen),
            lat=float(chosen["latitude"]),
            lon=float(chosen["longitude"]),
        )
        if len(self._geo_cache) >= _MAX_CACHE:
            self._geo_cache.pop(next(iter(self._geo_cache)))
        self._geo_cache[key] = place
        return place

    async def get_weather(self, location: str | None = None, days: int = 3) -> str:
        days = max(1, min(int(days), 7))
        loc = (location or "").strip()

        try:
            if loc:
                place = await self.geocode(loc)
                if place is None:
                    return f"failed: could not find location {loc!r}"
            elif self.default_place is not None:
                place = self.default_place
            elif self.default_location:
                place = await self.geocode(self.default_location)
                if place is None:
                    return f"failed: could not find configured default location {self.default_location!r}"
            else:
                return (
                    "failed: no default location configured; specify a city or set "
                    "[weather].location (or lat/lon) in nabu.local.toml"
                )

            temp_unit = "celsius" if self.units == "celsius" else "fahrenheit"
            wind_unit = "kmh" if self.units == "celsius" else "mph"
            precip_unit = "mm" if self.units == "celsius" else "inch"
            deg = "°C" if self.units == "celsius" else "°F"

            params = {
                "latitude": place.lat,
                "longitude": place.lon,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m",
                "hourly": "temperature_2m,precipitation_probability,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset,uv_index_max",
                "temperature_unit": temp_unit,
                "wind_speed_unit": wind_unit,
                "precipitation_unit": precip_unit,
                "timezone": "auto",
                "forecast_days": days,
            }
            aq_params = {
                "latitude": place.lat,
                "longitude": place.lon,
                "current": "us_aqi,pm2_5,uv_index",
                "timezone": "auto",
            }
            async with self._client() as c:
                async def _fetch_forecast():
                    r = await c.get(FORECAST_URL, params=params)
                    r.raise_for_status()
                    return r.json()

                async def _fetch_aq():
                    try:
                        r = await c.get(AIR_QUALITY_URL, params=aq_params)
                        r.raise_for_status()
                        return r.json()
                    except Exception:
                        return None

                data, aq_data = await asyncio.gather(_fetch_forecast(), _fetch_aq())
        except httpx.HTTPError as e:
            return f"failed: {type(e).__name__}"

        return self._format_forecast(
            place.label, data, aq_data=aq_data, deg=deg, wind_unit=wind_unit, days=days
        )

    @staticmethod
    def _format_forecast(
        label: str,
        data: dict[str, Any],
        *,
        aq_data: dict[str, Any] | None = None,
        deg: str,
        wind_unit: str,
        days: int,
    ) -> str:
        lines: list[str] = []
        cur = data.get("current") or {}
        if cur:
            temp = _round_num(cur.get("temperature_2m"))
            feels = _round_num(cur.get("apparent_temperature"))
            cond = _wmo_text(cur.get("weather_code"))
            wind = _round_num(cur.get("wind_speed_10m"))
            hum = _round_num(cur.get("relative_humidity_2m"))
            lines.append(
                f"{label} now: {temp}{deg} (feels like {feels}{deg}), {cond}, wind {wind} {wind_unit}, humidity {hum}%."
            )

        # Next 12 hours summary starting from current hour
        hourly = data.get("hourly") or {}
        h_times = hourly.get("time") or []
        h_temps = hourly.get("temperature_2m") or []
        h_probs = hourly.get("precipitation_probability") or []
        cur_time = str(cur.get("time") or "")
        if h_times and h_temps:
            start_idx = 0
            if cur_time:
                cur_hour = cur_time[:13]
                for i, ts in enumerate(h_times):
                    if str(ts)[:13] >= cur_hour:
                        start_idx = i
                        break
            end_idx = min(len(h_times), start_idx + 12)
            sl_temps = [t for t in h_temps[start_idx:end_idx] if t is not None]
            sl_probs = [(h_times[i], h_probs[i]) for i in range(start_idx, min(end_idx, len(h_probs))) if h_probs[i] is not None]
            if sl_temps:
                lo_t, hi_t = round(min(sl_temps)), round(max(sl_temps))
                summary = f"Next 12h: {lo_t}–{hi_t}{deg}"
                if sl_probs:
                    peak_ts, peak_p = max(sl_probs, key=lambda x: x[1])
                    peak_int = round(float(peak_p))
                    if peak_int > 0:
                        summary += f", rain chance up to {peak_int}% around {_fmt_hour(peak_ts)}"
                    else:
                        summary += ", 0% rain chance"
                lines.append(summary + ".")

        daily = data.get("daily") or {}
        d_times = daily.get("time") or []
        d_codes = daily.get("weather_code") or []
        d_max = daily.get("temperature_2m_max") or []
        d_min = daily.get("temperature_2m_min") or []
        d_prob = daily.get("precipitation_probability_max") or []
        d_rise = daily.get("sunrise") or []
        d_set = daily.get("sunset") or []
        d_uv = daily.get("uv_index_max") or []

        # Sun, UV index & air quality summary for today
        env_parts: list[str] = []
        if d_rise and d_rise[0]:
            env_parts.append(f"sunrise {_fmt_clock(str(d_rise[0]))}")
        if d_set and d_set[0]:
            env_parts.append(f"sunset {_fmt_clock(str(d_set[0]))}")
        aq_cur = (aq_data or {}).get("current") or {}
        uv_now = aq_cur.get("uv_index")
        uv_max = d_uv[0] if d_uv else None
        if uv_now is not None and uv_max is not None:
            env_parts.append(f"UV now {_round_num(uv_now)} (max {_round_num(uv_max)})")
        elif uv_max is not None:
            env_parts.append(f"max UV {_round_num(uv_max)}")
        elif uv_now is not None:
            env_parts.append(f"UV {_round_num(uv_now)}")
        us_aqi = aq_cur.get("us_aqi")
        if us_aqi is not None:
            env_parts.append(f"air quality {_aqi_category(float(us_aqi))} (US AQI {_round_num(us_aqi)})")
        if env_parts:
            lines.append("Sun & air: " + ", ".join(env_parts) + ".")

        for i in range(min(days, len(d_times))):
            day_lbl = _fmt_day_label(str(d_times[i]), i)
            cond = _wmo_text(d_codes[i]) if i < len(d_codes) else "Unknown"
            hi = _round_num(d_max[i]) if i < len(d_max) else "?"
            lo = _round_num(d_min[i]) if i < len(d_min) else "?"
            part = f"{day_lbl}: {cond}, high {hi}{deg} / low {lo}{deg}"
            if i < len(d_prob) and d_prob[i] is not None:
                part += f", rain {_round_num(d_prob[i])}%"
            lines.append(part + ".")

        return "\n".join(lines) if lines else "failed: empty weather response"


def register_builtin_weather_tool(registry: PluginRegistry, cfg: dict[str, Any]):
    """Register the built-in `get_weather` tool backed by Open-Meteo."""
    wcfg = cfg.get("weather") if isinstance(cfg.get("weather"), dict) else {}
    proxy = wcfg.get("proxy")
    if proxy is None and isinstance(cfg.get("search"), dict):
        proxy = cfg["search"].get("proxy")

    client = WeatherClient(
        units=str(wcfg.get("units", "fahrenheit")),
        default_location=wcfg.get("location"),
        default_lat=wcfg.get("lat"),
        default_lon=wcfg.get("lon"),
        default_label=wcfg.get("label"),
        proxy_url=proxy,
    )

    async def get_weather(location: str | None = None, days: int = 3) -> str:
        """Get current weather, next-12-hour rain outlook, sunrise/sunset, UV index, air quality (AQI), and multi-day forecast for a location.

        Args:
            location: City or place name, e.g. "Boston", "Austin, TX", or "Tokyo". Omit for the default home location.
            days: Number of forecast days from 1 to 7 (default 3).
        """
        return await client.get_weather(location=location, days=days)

    registry.add_function(get_weather, trust="read_only", timeout=TIMEOUT + 1.0, source="builtin")
    registry.add_prompt(
        "Use get_weather for current weather, temperature, rain, forecasts, sunrise/sunset, UV index, and air quality instead of web_search."
    )
