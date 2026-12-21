"""Free, zero-API-key live internet tools for Personal JARVIS (weather, FX, Wikipedia)."""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from typing import Any

_HEADERS = {"User-Agent": "PersonalJARVIS/2.0 (personal-assistant)"}

# WMO weather code map for Open-Meteo
_WMO_CODES: dict[int, str] = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "foggy",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    61: "light rain",
    63: "moderate rain",
    65: "heavy rain",
    71: "light snow",
    73: "moderate snow",
    75: "heavy snow",
    80: "light rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    95: "thunderstorm",
    96: "thunderstorm with hail",
    99: "heavy thunderstorm with hail",
}


def _fetch_json(url: str, timeout: float = 8.0) -> Any:
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_weather_sync(city: str) -> dict[str, Any]:
    q = urllib.parse.quote(city.strip())
    geo = _fetch_json(
        f"https://geocoding-api.open-meteo.com/v1/search?name={q}&count=1&language=en&format=json"
    )
    results = geo.get("results") or []
    if not results:
        return {"ok": False, "message": f"Couldn't find weather location for '{city}'."}
    place = results[0]
    lat = place["latitude"]
    lon = place["longitude"]
    label = f"{place.get('name', city)}, {place.get('country', '')}".strip(", ")

    wx = _fetch_json(
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
        "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max&forecast_days=1"
        "&timezone=auto"
    )
    cur = wx.get("current", {})
    daily = wx.get("daily", {})
    code = int(cur.get("weather_code", -1))
    condition = _WMO_CODES.get(code, "variable conditions")
    temp = cur.get("temperature_2m")
    feels = cur.get("apparent_temperature")
    hum = cur.get("relative_humidity_2m")
    wind = cur.get("wind_speed_10m")
    hi = (daily.get("temperature_2m_max") or [None])[0]
    lo = (daily.get("temperature_2m_min") or [None])[0]
    rain_prob = (daily.get("precipitation_probability_max") or [None])[0]

    return {
        "ok": True,
        "location": label,
        "condition": condition,
        "temp_c": temp,
        "feels_like_c": feels,
        "humidity_pct": hum,
        "wind_kmh": wind,
        "high_c": hi,
        "low_c": lo,
        "rain_probability_pct": rain_prob,
        "message": f"{label}: {temp}°C, {condition} (feels like {feels}°C, humidity {hum}%).",
    }


def _convert_currency_sync(amount: float, from_code: str, to_code: str) -> dict[str, Any]:
    src = from_code.strip().upper()[:5]
    dst = to_code.strip().upper()[:5]
    data = _fetch_json(f"https://open.er-api.com/v6/latest/{urllib.parse.quote(src)}")
    if data.get("result") != "success":
        return {"ok": False, "message": f"Couldn't fetch exchange rate for {src}."}
    rates = data.get("rates") or {}
    if dst not in rates:
        return {"ok": False, "message": f"Unknown target currency '{dst}'."}
    rate = float(rates[dst])
    converted = amount * rate
    return {
        "ok": True,
        "from": src,
        "to": dst,
        "amount": amount,
        "rate": round(rate, 4),
        "converted": round(converted, 2),
        "message": f"{amount:g} {src} = {converted:,.2f} {dst} (rate {rate:.4f}).",
    }


def _lookup_wiki_sync(topic: str) -> dict[str, Any]:
    clean = topic.strip()
    if not clean:
        return {"ok": False, "message": "Empty lookup topic."}
    slug = urllib.parse.quote(clean.replace(" ", "_"))
    try:
        data = _fetch_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}")
        extract = (data.get("extract") or "").strip()
        if extract:
            return {
                "ok": True,
                "title": data.get("title", clean),
                "summary": extract[:600],
                "message": f"Found summary for {data.get('title', clean)}.",
            }
    except Exception:
        pass

    # Fallback search for best matching page title
    q = urllib.parse.quote(clean)
    ddg = _fetch_json(f"https://api.duckduckgo.com/?q={q}&format=json&no_html=1&skip_disambig=1")
    abstract = (ddg.get("AbstractText") or "").strip()
    if abstract:
        return {
            "ok": True,
            "title": ddg.get("Heading") or clean,
            "summary": abstract[:600],
            "message": f"Found instant answer for {clean}.",
        }
    return {"ok": False, "message": f"Couldn't find a live summary for '{clean}'."}


async def get_weather(city: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_get_weather_sync, city)
    except Exception as exc:
        return {"ok": False, "message": f"Weather lookup failed: {exc}"}


async def convert_currency(amount: float, from_code: str, to_code: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_convert_currency_sync, amount, from_code, to_code)
    except Exception as exc:
        return {"ok": False, "message": f"Currency conversion failed: {exc}"}


async def lookup_knowledge(topic: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_lookup_wiki_sync, topic)
    except Exception as exc:
        return {"ok": False, "message": f"Live lookup failed: {exc}"}
