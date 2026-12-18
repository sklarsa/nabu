"""Built-in stateless utility tools for nabu:
- Unit & cooking conversions (`convert_units`)
- World clock & date math (`world_clock`, `date_math`)
- Graceful conversation ending (`end_conversation`)
"""
from __future__ import annotations

import calendar
from collections.abc import Callable
from datetime import date as Date, datetime, timedelta
import math
import re
from typing import Literal
from zoneinfo import ZoneInfo, available_timezones

from plugins import PluginRegistry, ToolSession

# ---------------------------------------------------------------------------
# Unit & cooking conversions
# ---------------------------------------------------------------------------

_CUP_ML = 236.5882365

# (category, canonical_label, factor_to_base)
_LINEAR_UNITS: dict[str, tuple[str, str, float]] = {
    # Length (base: m)
    "mm": ("length", "mm", 0.001),
    "cm": ("length", "cm", 0.01),
    "m": ("length", "m", 1.0),
    "km": ("length", "km", 1000.0),
    "in": ("length", "in", 0.0254),
    "ft": ("length", "ft", 0.3048),
    "yd": ("length", "yd", 0.9144),
    "mi": ("length", "mi", 1609.344),
    "nmi": ("length", "nmi", 1852.0),
    # Mass (base: g)
    "mg": ("mass", "mg", 0.001),
    "g": ("mass", "g", 1.0),
    "kg": ("mass", "kg", 1000.0),
    "oz": ("mass", "oz", 28.349523125),
    "lb": ("mass", "lb", 453.59237),
    "st": ("mass", "st", 6350.29318),
    "ton": ("mass", "US ton", 907_184.74),
    "tonne": ("mass", "metric ton", 1_000_000.0),
    # Volume (base: ml)
    "ml": ("volume", "ml", 1.0),
    "cl": ("volume", "cl", 10.0),
    "dl": ("volume", "dl", 100.0),
    "l": ("volume", "L", 1000.0),
    "tsp": ("volume", "tsp", _CUP_ML / 48.0),
    "tbsp": ("volume", "tbsp", _CUP_ML / 16.0),
    "floz": ("volume", "fl oz", _CUP_ML / 8.0),
    "cup": ("volume", "cup", _CUP_ML),
    "stick": ("volume", "stick", _CUP_ML / 2.0),
    "pt": ("volume", "pint", _CUP_ML * 2.0),
    "qt": ("volume", "quart", _CUP_ML * 4.0),
    "gal": ("volume", "gallon", _CUP_ML * 16.0),
    "imp_floz": ("volume", "imp fl oz", 28.4130625),
    "imp_pt": ("volume", "imp pint", 568.26125),
    "imp_qt": ("volume", "imp quart", 1136.5225),
    "imp_gal": ("volume", "imp gallon", 4546.09),
    # Area (base: sq m)
    "sq_mm": ("area", "sq mm", 1e-6),
    "sq_cm": ("area", "sq cm", 1e-4),
    "sq_m": ("area", "sq m", 1.0),
    "sq_km": ("area", "sq km", 1e6),
    "sq_in": ("area", "sq in", 0.00064516),
    "sq_ft": ("area", "sq ft", 0.09290304),
    "sq_yd": ("area", "sq yd", 0.83612736),
    "acre": ("area", "acres", 4046.8564224),
    "ha": ("area", "hectares", 10_000.0),
    "sq_mi": ("area", "sq mi", 2_589_988.110336),
    # Speed (base: m/s)
    "m/s": ("speed", "m/s", 1.0),
    "km/h": ("speed", "km/h", 1.0 / 3.6),
    "mph": ("speed", "mph", 0.44704),
    "kn": ("speed", "knots", 1852.0 / 3600.0),
    "ft/s": ("speed", "ft/s", 0.3048),
    # Time duration (base: s)
    "ms": ("time", "ms", 0.001),
    "s": ("time", "s", 1.0),
    "min": ("time", "min", 60.0),
    "h": ("time", "hr", 3600.0),
    "day": ("time", "days", 86_400.0),
    "week": ("time", "weeks", 604_800.0),
    "year": ("time", "years", 31_536_000.0),
    # Digital storage (base: byte)
    "bit": ("data", "bits", 0.125),
    "byte": ("data", "bytes", 1.0),
    "kb": ("data", "KB", 1e3),
    "mb": ("data", "MB", 1e6),
    "gb": ("data", "GB", 1e9),
    "tb": ("data", "TB", 1e12),
    "kib": ("data", "KiB", 1024.0),
    "mib": ("data", "MiB", 1024.0 ** 2),
    "gib": ("data", "GiB", 1024.0 ** 3),
    "tib": ("data", "TiB", 1024.0 ** 4),
    # Pressure (base: Pa)
    "pa": ("pressure", "Pa", 1.0),
    "kpa": ("pressure", "kPa", 1000.0),
    "bar": ("pressure", "bar", 100_000.0),
    "psi": ("pressure", "psi", 6894.757293168),
    "atm": ("pressure", "atm", 101_325.0),
    "mmhg": ("pressure", "mmHg", 133.322387415),
    # Energy (base: J)
    "j": ("energy", "J", 1.0),
    "kj": ("energy", "kJ", 1000.0),
    "cal": ("energy", "cal", 4.184),
    "kcal": ("energy", "kcal", 4184.0),
    "wh": ("energy", "Wh", 3600.0),
    "kwh": ("energy", "kWh", 3_600_000.0),
    "btu": ("energy", "BTU", 1055.05585262),
    # Power (base: W)
    "w": ("power", "W", 1.0),
    "kw": ("power", "kW", 1000.0),
    "hp": ("power", "hp", 745.6998715822702),
    # Angle (base: deg)
    "deg": ("angle", "deg", 1.0),
    "rad": ("angle", "rad", 180.0 / math.pi),
}

_UNIT_ALIASES: dict[str, str] = {
    # Temperature
    "c": "c", "celsius": "c", "centigrade": "c", "deg c": "c", "degree c": "c", "degrees c": "c",
    "degrees celsius": "c", "degree celsius": "c",
    "f": "f", "fahrenheit": "f", "deg f": "f", "degree f": "f", "degrees f": "f",
    "degrees fahrenheit": "f", "degree fahrenheit": "f",
    "k": "k", "kelvin": "k", "kelvins": "k",
    # Length
    "mm": "mm", "millimeter": "mm", "millimeters": "mm", "millimetre": "mm", "millimetres": "mm",
    "cm": "cm", "centimeter": "cm", "centimeters": "cm", "centimetre": "cm", "centimetres": "cm",
    "m": "m", "meter": "m", "meters": "m", "metre": "m", "metres": "m",
    "km": "km", "kilometer": "km", "kilometers": "km", "kilometre": "km", "kilometres": "km",
    "in": "in", "inch": "in", "inches": "in", '"': "in",
    "ft": "ft", "foot": "ft", "feet": "ft", "'": "ft",
    "yd": "yd", "yard": "yd", "yards": "yd",
    "mi": "mi", "mile": "mi", "miles": "mi",
    "nmi": "nmi", "nm": "nmi", "nautical mile": "nmi", "nautical miles": "nmi",
    # Mass
    "mg": "mg", "milligram": "mg", "milligrams": "mg",
    "g": "g", "gram": "g", "grams": "g", "gramme": "g", "grammes": "g",
    "kg": "kg", "kilo": "kg", "kilos": "kg", "kilogram": "kg", "kilograms": "kg",
    "oz": "oz", "ounce": "oz", "ounces": "oz",
    "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb",
    "st": "st", "stone": "st", "stones": "st",
    "ton": "ton", "tons": "ton", "us ton": "ton", "short ton": "ton",
    "tonne": "tonne", "tonnes": "tonne", "metric ton": "tonne", "metric tons": "tonne",
    # Volume
    "ml": "ml", "milliliter": "ml", "milliliters": "ml", "millilitre": "ml", "millilitres": "ml",
    "cc": "ml",
    "cl": "cl", "centiliter": "cl", "centiliters": "cl", "centilitre": "cl", "centilitres": "cl",
    "dl": "dl", "deciliter": "dl", "deciliters": "dl", "decilitre": "dl", "decilitres": "dl",
    "l": "l", "liter": "l", "liters": "l", "litre": "l", "litres": "l",
    "tsp": "tsp", "teaspoon": "tsp", "teaspoons": "tsp",
    "tbsp": "tbsp", "tbs": "tbsp", "tablespoon": "tbsp", "tablespoons": "tbsp",
    "fl oz": "floz", "floz": "floz", "fluid ounce": "floz", "fluid ounces": "floz",
    "us fl oz": "floz",
    "cup": "cup", "cups": "cup", "us cup": "cup", "us cups": "cup",
    "stick": "stick", "sticks": "stick", "stick of butter": "stick", "sticks of butter": "stick",
    "pt": "pt", "pint": "pt", "pints": "pt", "us pint": "pt", "us pints": "pt",
    "qt": "qt", "quart": "qt", "quarts": "qt", "us quart": "qt", "us quarts": "qt",
    "gal": "gal", "gallon": "gal", "gallons": "gal", "us gallon": "gal", "us gallons": "gal",
    "imp fl oz": "imp_floz", "uk fl oz": "imp_floz", "imperial fluid ounce": "imp_floz",
    "imp pt": "imp_pt", "imp pint": "imp_pt", "uk pint": "imp_pt", "imperial pint": "imp_pt",
    "imp qt": "imp_qt", "imp quart": "imp_qt", "uk quart": "imp_qt", "imperial quart": "imp_qt",
    "imp gal": "imp_gal", "imp gallon": "imp_gal", "uk gallon": "imp_gal",
    "imperial gallon": "imp_gal", "imperial gallons": "imp_gal",
    # Area
    "sq mm": "sq_mm", "mm2": "sq_mm", "square millimeter": "sq_mm", "square millimeters": "sq_mm",
    "sq cm": "sq_cm", "cm2": "sq_cm", "square centimeter": "sq_cm", "square centimeters": "sq_cm",
    "sq m": "sq_m", "m2": "sq_m", "sqm": "sq_m", "square meter": "sq_m", "square meters": "sq_m",
    "square metre": "sq_m", "square metres": "sq_m",
    "sq km": "sq_km", "km2": "sq_km", "square kilometer": "sq_km", "square kilometers": "sq_km",
    "sq in": "sq_in", "in2": "sq_in", "square inch": "sq_in", "square inches": "sq_in",
    "sq ft": "sq_ft", "ft2": "sq_ft", "sqft": "sq_ft", "square foot": "sq_ft", "square feet": "sq_ft",
    "sq yd": "sq_yd", "yd2": "sq_yd", "square yard": "sq_yd", "square yards": "sq_yd",
    "acre": "acre", "acres": "acre",
    "ha": "ha", "hectare": "ha", "hectares": "ha",
    "sq mi": "sq_mi", "mi2": "sq_mi", "square mile": "sq_mi", "square miles": "sq_mi",
    # Speed
    "m/s": "m/s", "mps": "m/s", "meters per second": "m/s", "metres per second": "m/s",
    "km/h": "km/h", "kmh": "km/h", "kph": "km/h", "kilometers per hour": "km/h",
    "kilometres per hour": "km/h",
    "mph": "mph", "mi/h": "mph", "miles per hour": "mph",
    "kn": "kn", "kt": "kn", "kts": "kn", "knot": "kn", "knots": "kn",
    "ft/s": "ft/s", "fps": "ft/s", "feet per second": "ft/s",
    # Time
    "ms": "ms", "millisecond": "ms", "milliseconds": "ms",
    "s": "s", "sec": "s", "secs": "s", "second": "s", "seconds": "s",
    "min": "min", "mins": "min", "minute": "min", "minutes": "min",
    "h": "h", "hr": "h", "hrs": "h", "hour": "h", "hours": "h",
    "d": "day", "day": "day", "days": "day",
    "wk": "week", "wks": "week", "week": "week", "weeks": "week",
    "yr": "year", "yrs": "year", "year": "year", "years": "year",
    # Data
    "bit": "bit", "bits": "bit",
    "byte": "byte", "bytes": "byte",
    "kb": "kb", "kilobyte": "kb", "kilobytes": "kb",
    "mb": "mb", "megabyte": "mb", "megabytes": "mb",
    "gb": "gb", "gigabyte": "gb", "gigabytes": "gb",
    "tb": "tb", "terabyte": "tb", "terabytes": "tb",
    "kib": "kib", "kibibyte": "kib", "kibibytes": "kib",
    "mib": "mib", "mebibyte": "mib", "mebibytes": "mib",
    "gib": "gib", "gibibyte": "gib", "gibibytes": "gib",
    "tib": "tib", "tebibyte": "tib", "tebibytes": "tib",
    # Pressure
    "pa": "pa", "pascal": "pa", "pascals": "pa",
    "kpa": "kpa", "kilopascal": "kpa", "kilopascals": "kpa",
    "bar": "bar", "bars": "bar",
    "psi": "psi",
    "atm": "atm", "atmosphere": "atm", "atmospheres": "atm",
    "mmhg": "mmhg", "torr": "mmhg",
    # Energy
    "j": "j", "joule": "j", "joules": "j",
    "kj": "kj", "kilojoule": "kj", "kilojoules": "kj",
    "cal": "cal", "calorie": "cal", "calories": "cal",
    "kcal": "kcal", "kilocalorie": "kcal", "kilocalories": "kcal",
    "food calorie": "kcal", "food calories": "kcal",
    "wh": "wh", "watt hour": "wh", "watt hours": "wh",
    "kwh": "kwh", "kilowatt hour": "kwh", "kilowatt hours": "kwh",
    "btu": "btu", "btus": "btu",
    # Power
    "w": "w", "watt": "w", "watts": "w",
    "kw": "kw", "kilowatt": "kw", "kilowatts": "kw",
    "hp": "hp", "horsepower": "hp",
    # Angle
    "deg": "deg", "degree": "deg", "degrees": "deg",
    "rad": "rad", "radian": "rad", "radians": "rad",
}

# Standard kitchen ingredient densities (grams per mL), based on King Arthur / USDA cup weights.
_INGREDIENT_DENSITY_G_PER_ML: dict[str, tuple[str, float]] = {
    "water": ("water", 1.0),
    "milk": ("milk", 1.03),
    "cream": ("heavy cream", 1.01),
    "heavy cream": ("heavy cream", 1.01),
    "butter": ("butter", 227.0 / _CUP_ML),
    "flour": ("all-purpose flour", 120.0 / _CUP_ML),
    "all-purpose flour": ("all-purpose flour", 120.0 / _CUP_ML),
    "all purpose flour": ("all-purpose flour", 120.0 / _CUP_ML),
    "ap flour": ("all-purpose flour", 120.0 / _CUP_ML),
    "bread flour": ("bread flour", 127.0 / _CUP_ML),
    "cake flour": ("cake flour", 114.0 / _CUP_ML),
    "whole wheat flour": ("whole wheat flour", 113.0 / _CUP_ML),
    "sugar": ("granulated sugar", 200.0 / _CUP_ML),
    "white sugar": ("granulated sugar", 200.0 / _CUP_ML),
    "granulated sugar": ("granulated sugar", 200.0 / _CUP_ML),
    "brown sugar": ("packed brown sugar", 213.0 / _CUP_ML),
    "powdered sugar": ("powdered sugar", 113.0 / _CUP_ML),
    "confectioners sugar": ("powdered sugar", 113.0 / _CUP_ML),
    "icing sugar": ("powdered sugar", 113.0 / _CUP_ML),
    "oil": ("oil", 0.916),
    "olive oil": ("olive oil", 0.916),
    "vegetable oil": ("vegetable oil", 0.916),
    "honey": ("honey", 1.42),
    "maple syrup": ("maple syrup", 1.32),
    "rice": ("uncooked white rice", 185.0 / _CUP_ML),
    "white rice": ("uncooked white rice", 185.0 / _CUP_ML),
    "oats": ("rolled oats", 90.0 / _CUP_ML),
    "rolled oats": ("rolled oats", 90.0 / _CUP_ML),
    "cocoa": ("cocoa powder", 85.0 / _CUP_ML),
    "cocoa powder": ("cocoa powder", 85.0 / _CUP_ML),
    "salt": ("table salt", 288.0 / _CUP_ML),
    "table salt": ("table salt", 288.0 / _CUP_ML),
    "kosher salt": ("kosher salt", 144.0 / _CUP_ML),
    "baking powder": ("baking powder", 230.0 / _CUP_ML),
    "baking soda": ("baking soda", 220.0 / _CUP_ML),
}

_TEMP_LABELS = {"c": "C", "f": "F", "k": "K"}


def _normalize_unit(raw: str) -> str | None:
    s = raw.strip()
    if s == "B":
        return "byte"
    if s == "b":
        return "bit"
    s = s.replace("°", "").replace("²", "2").replace("·", " ")
    s = re.sub(r"[._-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    if s in _UNIT_ALIASES:
        return _UNIT_ALIASES[s]
    # Handle "fl. oz." -> "fl oz", "m / s" -> "m/s"
    s_slash = re.sub(r"\s*/\s*", "/", s)
    if s_slash in _UNIT_ALIASES:
        return _UNIT_ALIASES[s_slash]
    return None


def _fmt_num(x: float) -> str:
    if abs(x) < 1e-12:
        return "0"
    if abs(x - round(x)) < 1e-9:
        return str(int(round(x)))
    if abs(x) >= 1:
        text = f"{x:.2f}".rstrip("0").rstrip(".")
        return text if text != "-0" else "0"
    # Small numbers: keep up to 4 significant figures so 1 mm in miles isn't rounded to 0
    return f"{x:.4g}"


def _convert_temp(value: float, src: str, dst: str) -> float:
    if src == "c":
        c = value
    elif src == "f":
        c = (value - 32.0) * 5.0 / 9.0
    else:
        c = value - 273.15

    if dst == "c":
        return c
    if dst == "f":
        return c * 9.0 / 5.0 + 32.0
    return c + 273.15


def convert_units(value: float, from_unit: str, to_unit: str, ingredient: str | None = None) -> str:
    """Convert between physical units (temperature, length, weight, volume, area, speed, time, data, pressure, energy, power, angle) or cooking volume/weight with an ingredient.

    Args:
        value: Numeric quantity to convert.
        from_unit: Source unit, e.g. "F", "miles", "cup", "lb", "km/h", "GB".
        to_unit: Target unit, e.g. "C", "km", "grams", "kg", "mph", "GiB".
        ingredient: Optional kitchen ingredient for volume-to-weight conversions, e.g. "flour", "sugar", "butter", "water".
    """
    if not math.isfinite(value):
        return "failed: value must be finite"

    src = _normalize_unit(from_unit)
    dst = _normalize_unit(to_unit)
    if src is None:
        return f"failed: unknown unit {from_unit!r}"
    if dst is None:
        return f"failed: unknown unit {to_unit!r}"

    if src in _TEMP_LABELS or dst in _TEMP_LABELS:
        if src not in _TEMP_LABELS or dst not in _TEMP_LABELS:
            return f"failed: cannot convert between temperature and {to_unit!r}"
        res = _convert_temp(value, src, dst)
        return f"{_fmt_num(value)} {_TEMP_LABELS[src]} = {_fmt_num(res)} {_TEMP_LABELS[dst]}"

    src_cat, src_label, src_factor = _LINEAR_UNITS[src]
    dst_cat, dst_label, dst_factor = _LINEAR_UNITS[dst]

    if src_cat == dst_cat:
        res = value * src_factor / dst_factor
        return f"{_fmt_num(value)} {src_label} = {_fmt_num(res)} {dst_label}"

    # Cooking volume <-> mass conversion
    if {src_cat, dst_cat} == {"volume", "mass"}:
        ing_raw = ingredient
        if not ing_raw and (src == "stick" or dst == "stick"):
            ing_raw = "butter"
        if not ing_raw:
            return (f"failed: cannot convert {src_cat} ({src_label}) to {dst_cat} ({dst_label}) "
                    "without an ingredient (e.g. flour, sugar, butter, water)")
        ing_key = re.sub(r"\s+", " ", ing_raw.strip().lower())
        match = _INGREDIENT_DENSITY_G_PER_ML.get(ing_key)
        if match is None:
            return f"failed: unknown ingredient {ingredient!r} for volume/weight conversion"
        ing_name, density = match
        if src_cat == "volume":
            grams = value * src_factor * density
            res = grams / dst_factor
        else:
            ml = (value * src_factor) / density
            res = ml / dst_factor
        return f"{_fmt_num(value)} {src_label} {ing_name} = {_fmt_num(res)} {dst_label}"

    return f"failed: cannot convert {src_cat} ({src_label}) to {dst_cat} ({dst_label})"


# ---------------------------------------------------------------------------
# World clock & date math
# ---------------------------------------------------------------------------

_CITY_AND_TZ_ALIASES: dict[str, str] = {
    # Common abbreviations
    "utc": "UTC", "gmt": "UTC", "z": "UTC",
    "et": "America/New_York", "est": "America/New_York", "edt": "America/New_York",
    "eastern": "America/New_York", "eastern time": "America/New_York",
    "ct": "America/Chicago", "cst": "America/Chicago", "cdt": "America/Chicago",
    "central": "America/Chicago", "central time": "America/Chicago",
    "mt": "America/Denver", "mst": "America/Denver", "mdt": "America/Denver",
    "mountain": "America/Denver", "mountain time": "America/Denver",
    "pt": "America/Los_Angeles", "pst": "America/Los_Angeles", "pdt": "America/Los_Angeles",
    "pacific": "America/Los_Angeles", "pacific time": "America/Los_Angeles",
    "akt": "America/Anchorage", "akst": "America/Anchorage", "akdt": "America/Anchorage",
    "hst": "Pacific/Honolulu",
    "bst": "Europe/London", "uk": "Europe/London", "britain": "Europe/London",
    "cet": "Europe/Paris", "cest": "Europe/Paris",
    "eet": "Europe/Athens", "eest": "Europe/Athens",
    "ist": "Asia/Kolkata", "india": "Asia/Kolkata",
    "jst": "Asia/Tokyo", "japan": "Asia/Tokyo",
    "kst": "Asia/Seoul", "korea": "Asia/Seoul", "south korea": "Asia/Seoul",
    "aest": "Australia/Sydney", "aedt": "Australia/Sydney",
    "nzst": "Pacific/Auckland", "nzdt": "Pacific/Auckland", "new zealand": "Pacific/Auckland",
    # Major cities & regions not directly named as IANA leaf names (or ambiguous)
    "new york": "America/New_York", "nyc": "America/New_York", "boston": "America/New_York",
    "washington": "America/New_York", "washington dc": "America/New_York", "dc": "America/New_York",
    "miami": "America/New_York", "atlanta": "America/New_York", "philadelphia": "America/New_York",
    "detroit": "America/Detroit", "toronto": "America/Toronto", "montreal": "America/Toronto",
    "ottawa": "America/Toronto",
    "chicago": "America/Chicago", "dallas": "America/Chicago", "houston": "America/Chicago",
    "austin": "America/Chicago", "minneapolis": "America/Chicago", "mexico city": "America/Mexico_City",
    "denver": "America/Denver", "salt lake city": "America/Denver", "calgary": "America/Edmonton",
    "phoenix": "America/Phoenix", "arizona": "America/Phoenix",
    "los angeles": "America/Los_Angeles", "la": "America/Los_Angeles",
    "san francisco": "America/Los_Angeles", "sf": "America/Los_Angeles",
    "seattle": "America/Los_Angeles", "portland": "America/Los_Angeles",
    "las vegas": "America/Los_Angeles", "san diego": "America/Los_Angeles",
    "vancouver": "America/Vancouver",
    "anchorage": "America/Anchorage", "alaska": "America/Anchorage",
    "honolulu": "Pacific/Honolulu", "hawaii": "Pacific/Honolulu",
    "sao paulo": "America/Sao_Paulo", "rio": "America/Sao_Paulo", "rio de janeiro": "America/Sao_Paulo",
    "brazil": "America/Sao_Paulo", "buenos aires": "America/Argentina/Buenos_Aires",
    "santiago": "America/Santiago", "bogota": "America/Bogota", "lima": "America/Lima",
    "london": "Europe/London", "dublin": "Europe/Dublin", "ireland": "Europe/Dublin",
    "lisbon": "Europe/Lisbon", "portugal": "Europe/Lisbon", "reykjavik": "Atlantic/Reykjavik",
    "iceland": "Atlantic/Reykjavik",
    "paris": "Europe/Paris", "france": "Europe/Paris", "berlin": "Europe/Berlin",
    "munich": "Europe/Berlin", "frankfurt": "Europe/Berlin", "germany": "Europe/Berlin",
    "madrid": "Europe/Madrid", "barcelona": "Europe/Madrid", "spain": "Europe/Madrid",
    "rome": "Europe/Rome", "milan": "Europe/Rome", "italy": "Europe/Rome",
    "amsterdam": "Europe/Amsterdam", "netherlands": "Europe/Amsterdam",
    "brussels": "Europe/Brussels", "zurich": "Europe/Zurich", "geneva": "Europe/Zurich",
    "switzerland": "Europe/Zurich", "vienna": "Europe/Vienna", "prague": "Europe/Prague",
    "warsaw": "Europe/Warsaw", "stockholm": "Europe/Stockholm", "oslo": "Europe/Oslo",
    "copenhagen": "Europe/Copenhagen", "helsinki": "Europe/Helsinki",
    "athens": "Europe/Athens", "greece": "Europe/Athens", "istanbul": "Europe/Istanbul",
    "turkey": "Europe/Istanbul", "moscow": "Europe/Moscow", "kyiv": "Europe/Kyiv",
    "cairo": "Africa/Cairo", "egypt": "Africa/Cairo", "johannesburg": "Africa/Johannesburg",
    "cape town": "Africa/Johannesburg", "south africa": "Africa/Johannesburg",
    "lagos": "Africa/Lagos", "nairobi": "Africa/Nairobi",
    "dubai": "Asia/Dubai", "abu dhabi": "Asia/Dubai", "uae": "Asia/Dubai",
    "riyadh": "Asia/Riyadh", "tel aviv": "Asia/Jerusalem", "jerusalem": "Asia/Jerusalem",
    "israel": "Asia/Jerusalem",
    "mumbai": "Asia/Kolkata", "delhi": "Asia/Kolkata", "new delhi": "Asia/Kolkata",
    "bangalore": "Asia/Kolkata", "bengaluru": "Asia/Kolkata", "kolkata": "Asia/Kolkata",
    "karachi": "Asia/Karachi", "dhaka": "Asia/Dhaka", "kathmandu": "Asia/Kathmandu",
    "bangkok": "Asia/Bangkok", "thailand": "Asia/Bangkok", "hanoi": "Asia/Ho_Chi_Minh",
    "ho chi minh": "Asia/Ho_Chi_Minh", "vietnam": "Asia/Ho_Chi_Minh",
    "jakarta": "Asia/Jakarta", "singapore": "Asia/Singapore",
    "kuala lumpur": "Asia/Kuala_Lumpur", "manila": "Asia/Manila", "philippines": "Asia/Manila",
    "hong kong": "Asia/Hong_Kong", "taipei": "Asia/Taipei", "taiwan": "Asia/Taipei",
    "beijing": "Asia/Shanghai", "shanghai": "Asia/Shanghai", "shenzhen": "Asia/Shanghai",
    "china": "Asia/Shanghai",
    "seoul": "Asia/Seoul", "tokyo": "Asia/Tokyo", "osaka": "Asia/Tokyo",
    "sydney": "Australia/Sydney", "melbourne": "Australia/Melbourne",
    "brisbane": "Australia/Brisbane", "perth": "Australia/Perth", "adelaide": "Australia/Adelaide",
    "auckland": "Pacific/Auckland", "wellington": "Pacific/Auckland",
}

_ALL_TZS: set[str] | None = None
_LEAF_INDEX: dict[str, str] | None = None


def _ensure_tz_index() -> tuple[set[str], dict[str, str]]:
    global _ALL_TZS, _LEAF_INDEX
    if _ALL_TZS is None:
        all_tzs = set(available_timezones())
        leaf: dict[str, str] = {}
        # Sort so canonical regions (America/, Europe/, Asia/, ...) win over Etc/ or SystemV/
        for tz in sorted(all_tzs):
            if "/" not in tz or tz.startswith(("Etc/", "SystemV/", "US/", "Canada/", "Brazil/")):
                continue
            city = tz.rsplit("/", 1)[-1].replace("_", " ").lower()
            leaf.setdefault(city, tz)
        _ALL_TZS = all_tzs
        _LEAF_INDEX = leaf
    assert _LEAF_INDEX is not None
    return _ALL_TZS, _LEAF_INDEX


def _resolve_timezone(location: str) -> str | None:
    raw = location.strip()
    if not raw:
        return None
    all_tzs, leaf_index = _ensure_tz_index()
    if raw in all_tzs:
        return raw

    # Case-insensitive exact IANA match (e.g. "asia/tokyo")
    raw_norm_iana = raw.replace(" ", "_")
    for tz in all_tzs:
        if tz.lower() == raw_norm_iana.lower():
            return tz

    key = re.sub(r"[.,]+", "", raw.lower())
    key = re.sub(r"\s+", " ", key).strip()
    if key in _CITY_AND_TZ_ALIASES:
        return _CITY_AND_TZ_ALIASES[key]
    if key in leaf_index:
        return leaf_index[key]
    return None


def _fmt_utc_offset(dt: datetime) -> str:
    off = dt.utcoffset()
    if off is None:
        return "UTC"
    total_mins = int(off.total_seconds() // 60)
    sign = "+" if total_mins >= 0 else "-"
    mins = abs(total_mins)
    h, m = divmod(mins, 60)
    return f"UTC{sign}{h}" if m == 0 else f"UTC{sign}{h}:{m:02d}"


def _fmt_diff_hours(target_dt: datetime, home_dt: datetime, home_tz: str) -> str:
    t_off = target_dt.utcoffset() or timedelta(0)
    h_off = home_dt.utcoffset() or timedelta(0)
    diff_mins = int((t_off - h_off).total_seconds() // 60)
    if diff_mins == 0:
        return f"same time as {home_tz}"
    direction = "ahead of" if diff_mins > 0 else "behind"
    mins = abs(diff_mins)
    h, m = divmod(mins, 60)
    if m == 0:
        span = f"{h} hour" if h == 1 else f"{h} hours"
    elif h == 0:
        span = f"{m} minutes"
    else:
        span = f"{h} hours {m} minutes"
    return f"{span} {direction} {home_tz}"


def _parse_date(text: str, today: Date, *, prefer_future_if_yearless: bool = False) -> Date | None:
    s = re.sub(r"\s+", " ", text.strip())
    low = s.lower()
    if low in ("today", "now"):
        return today
    if low == "tomorrow":
        return today + timedelta(days=1)
    if low == "yesterday":
        return today - timedelta(days=1)

    # ISO YYYY-MM-DD or YYYY/MM/DD
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        try:
            return Date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    # Full date with named month
    cleaned = s.replace(",", "")
    for fmt in ("%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            pass

    # Yearless named month (e.g. "December 25", "July 4", "25 Dec")
    for fmt in ("%B %d", "%b %d", "%d %B", "%d %b"):
        try:
            # Parse with a leap year so "February 29" doesn't raise during strptime
            parsed = datetime.strptime(f"{cleaned} 2024", f"{fmt} %Y").date()
            year = today.year
            try:
                candidate = Date(year, parsed.month, parsed.day)
            except ValueError:
                # e.g., Feb 29 in a non-leap year: advance to next leap year
                while not calendar.isleap(year):
                    year += 1
                candidate = Date(year, parsed.month, parsed.day)
            if prefer_future_if_yearless and candidate < today:
                year += 1
                if parsed.month == 2 and parsed.day == 29:
                    while not calendar.isleap(year):
                        year += 1
                candidate = Date(year, parsed.month, parsed.day)
            return candidate
        except ValueError:
            pass

    return None


def _add_months(d: Date, months: int) -> Date:
    total = (d.year * 12 + (d.month - 1)) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return Date(year, month, day)


def _count_weekdays(start: Date, end: Date) -> int:
    """Count weekdays (Mon-Fri) in the half-open interval (start, end] (or [end, start) if reversed)."""
    if start == end:
        return 0
    lo, hi = (start, end) if start < end else (end, start)
    total_days = (hi - lo).days
    full_weeks, rem = divmod(total_days, 7)
    count = full_weeks * 5
    # Days strictly after lo up to hi inclusive: lo+1 .. lo+rem
    for offset in range(1, rem + 1):
        if (lo + timedelta(days=offset)).weekday() < 5:
            count += 1
    return count


def _fmt_date(d: Date) -> str:
    return f"{d:%A, %B} {d.day}, {d.year} ({d.isoformat()})"


def _fmt_span_days(delta: int) -> str:
    n = abs(delta)
    if n == 0:
        return "0 days (same date)"
    weeks, rem = divmod(n, 7)
    parts = [f"{n} {'day' if n == 1 else 'days'}"]
    if weeks:
        w_str = f"{weeks} {'week' if weeks == 1 else 'weeks'}"
        if rem:
            w_str += f", {rem} {'day' if rem == 1 else 'days'}"
        parts.append(w_str)
    return f"{parts[0]} ({parts[1]})" if len(parts) > 1 else parts[0]


def make_world_clock(home_tz: str, now_fn: Callable[[], datetime] | None = None):
    _now = now_fn or (lambda: datetime.now(ZoneInfo("UTC")))

    def world_clock(location: str) -> str:
        """Get the current local time and date in another city, country, or IANA timezone.

        Args:
            location: City, country, timezone abbreviation, or IANA zone, e.g. "Tokyo", "London", "PST", "Europe/Paris".
        """
        tz_name = _resolve_timezone(location)
        if tz_name is None:
            return f"failed: unknown location or timezone {location!r}"
        now_utc = _now()
        target = now_utc.astimezone(ZoneInfo(tz_name))
        home = now_utc.astimezone(ZoneInfo(home_tz))
        time_str = f"{target.hour % 12 or 12}:{target:%M %p}"
        date_str = f"{target:%A, %B} {target.day}, {target.year}"
        abbr = target.tzname() or tz_name
        utc_off = _fmt_utc_offset(target)
        diff = _fmt_diff_hours(target, home, home_tz)
        return f"{location.strip()} ({tz_name}, {abbr}, {utc_off}): {date_str}, {time_str} ({diff})"

    return world_clock


def make_date_math(home_tz: str, now_fn: Callable[[], datetime] | None = None):
    _now = now_fn or (lambda: datetime.now(ZoneInfo("UTC")))

    def date_math(
        action: Literal["diff", "add", "info"],
        date: str = "today",
        other_date: str | None = None,
        days: int = 0,
        weeks: int = 0,
        months: int = 0,
        years: int = 0,
    ) -> str:
        """Calculate days between dates, add or subtract time from a date, or find the day of the week for a date.

        Args:
            action: "diff" for days between date and other_date, "add" to offset date by years/months/weeks/days (use negatives to subtract), or "info" for weekday and calendar details.
            date: Base date as "today", "tomorrow", "yesterday", or "YYYY-MM-DD" (defaults to "today").
            other_date: Target date for "diff", e.g. "2026-12-25" or "December 25".
            days: Days to add (negative to subtract) for "add".
            weeks: Weeks to add (negative to subtract) for "add".
            months: Months to add (negative to subtract) for "add".
            years: Years to add (negative to subtract) for "add".
        """
        today = _now().astimezone(ZoneInfo(home_tz)).date()
        base = _parse_date(date, today)
        if base is None:
            return f"failed: could not parse date {date!r} (use YYYY-MM-DD)"

        if action == "info":
            delta = (base - today).days
            if delta == 0:
                rel = "today"
            elif delta > 0:
                rel = f"in {delta} {'day' if delta == 1 else 'days'}"
            else:
                rel = f"{-delta} {'day' if delta == -1 else 'days'} ago"
            iso = base.isocalendar()
            doy = base.timetuple().tm_yday
            return f"{_fmt_date(base)}, {rel}, day {doy} of {base.year}, ISO week {iso.week}"

        if action == "add":
            total_months = years * 12 + months
            res = _add_months(base, total_months) if total_months else base
            res = res + timedelta(weeks=weeks, days=days)
            return _fmt_date(res)

        if action == "diff":
            if not other_date:
                return "failed: other_date is required for action='diff'"
            target = _parse_date(other_date, today, prefer_future_if_yearless=(base == today))
            if target is None:
                return f"failed: could not parse other_date {other_date!r} (use YYYY-MM-DD)"
            delta = (target - base).days
            weekdays = _count_weekdays(base, target)
            if delta == 0:
                return f"{_fmt_date(base)}: 0 days (same date)"
            span = _fmt_span_days(delta)
            direction = "from now / later" if delta > 0 else "earlier / ago"
            wd_str = f"{weekdays} {'weekday' if weekdays == 1 else 'weekdays'}"
            return f"{base.isoformat()} to {_fmt_date(target)}: {span} {direction}, {wd_str}"

        return f"failed: unknown action {action!r}; use diff, add, or info"

    return date_math


# ---------------------------------------------------------------------------
# End conversation
# ---------------------------------------------------------------------------

def end_conversation(session: ToolSession) -> str:
    """End the current voice conversation right after this reply.

    Call when the user says goodbye, thanks/that's all, never mind, or asks to stop.
    """
    session.request_end()
    return "Conversation will end right after your brief sign-off."


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

def register_builtin_utility_tools(
    registry: PluginRegistry,
    cfg: dict,
    builtins_cfg: dict,
    *,
    now_fn: Callable[[], datetime] | None = None,
):
    """Register enabled built-in stateless utility tools according to `[builtins]` config."""
    home_tz = str(cfg.get("timezone", "UTC"))

    if builtins_cfg.get("conversions", True):
        registry.add_function(convert_units, trust="read_only", timeout=2.0, source="builtin")
        registry.add_prompt(
            "Use convert_units for unit, temperature, and cooking conversions instead of estimating or searching."
        )

    if builtins_cfg.get("time", True):
        registry.add_function(
            make_world_clock(home_tz, now_fn=now_fn),
            name="world_clock",
            trust="read_only",
            timeout=2.0,
            source="builtin",
        )
        registry.add_function(
            make_date_math(home_tz, now_fn=now_fn),
            name="date_math",
            trust="read_only",
            timeout=2.0,
            source="builtin",
        )
        registry.add_prompt(
            "Use world_clock for the current time in other cities or timezones, and date_math for "
            "days until/between dates, date offsets, or days of the week instead of web_search."
        )

    if builtins_cfg.get("end_session", True):
        registry.add_function(end_conversation, trust="read_only", timeout=2.0, source="builtin")
        registry.add_prompt(
            "When the user says goodbye, thanks/that's all, never mind, or stop, you MUST call "
            "end_conversation to hang up the microphone (just saying goodbye leaves the mic open); "
            "then reply with at most a 1 to 3 word sign-off."
        )
