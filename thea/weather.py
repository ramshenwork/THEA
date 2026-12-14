"""Outdoor weather for the home's location from Open-Meteo (free, no key).

Only the home's rounded coordinates are sent. Nothing about the people in it.
"""

from __future__ import annotations

import json
import urllib.request

from .model import Reading

URL = ("https://api.open-meteo.com/v1/forecast?latitude={lat:.2f}&longitude={lon:.2f}"
       "&current=temperature_2m,relative_humidity_2m,precipitation,rain")


def fetch(lat: float, lon: float, timeout: float = 10) -> Reading:
    with urllib.request.urlopen(URL.format(lat=lat, lon=lon), timeout=timeout) as r:
        cur = json.loads(r.read())["current"]
    return Reading("weather", value={"temp": cur["temperature_2m"],
                                     "humidity": cur.get("relative_humidity_2m"),
                                     "rain": (cur.get("rain") or cur.get("precipitation") or 0) > 0})
