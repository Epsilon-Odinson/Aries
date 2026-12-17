"""Horus — God's Eye View mode for Aries.

Public OSINT only: live aircraft (OpenSky), earthquakes (USGS) and
the ISS position (wheretheiss.at), all keyless public feeds. No
private data, no people tracking, no secrets. Every Aries account
can use Horus; it changes nothing about the main Aries UI — it is a
separate mode entered with "Switch to Horus".

Feeds are proxied server-side (CORS + one cache for everyone) and
fail soft: a dead feed returns an empty layer with a note, never an
error that breaks the globe.
"""

from __future__ import annotations

import json
import time
import urllib.request

_CACHE: dict[str, tuple[float, dict]] = {}
_TTL = 45  # seconds; public feeds are not real-time anyway
_UA = {"User-Agent": "Aries-Horus/0.8 (private PC app; public data only)"}

# A few well-known places so Horus always has something to show and
# search-by-name works offline for the basics.
PLACES = [
    {"name": "Accra, Ghana", "lat": 5.6037, "lon": -0.1870, "kind": "place"},
    {"name": "Kintampo, Ghana", "lat": 8.0553, "lon": -1.7306, "kind": "place"},
    {"name": "London, UK", "lat": 51.5074, "lon": -0.1278, "kind": "place"},
    {"name": "New York, USA", "lat": 40.7128, "lon": -74.0060, "kind": "place"},
    {"name": "Cairo, Egypt", "lat": 30.0444, "lon": 31.2357, "kind": "place"},
    {"name": "Tokyo, Japan", "lat": 35.6762, "lon": 139.6503, "kind": "place"},
    {"name": "Sydney, Australia", "lat": -33.8688, "lon": 151.2093, "kind": "place"},
    {"name": "Rio de Janeiro, Brazil", "lat": -22.9068, "lon": -43.1729, "kind": "place"},
]


def _fetch_json(url: str, timeout: float = 8.0):
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8", "replace"))


def _earthquakes() -> list[dict]:
    data = _fetch_json(
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson"
    )
    out = []
    for f in (data.get("features") or [])[:120]:
        p, g = f.get("properties") or {}, f.get("geometry") or {}
        c = g.get("coordinates") or []
        if len(c) < 2:
            continue
        out.append({
            "kind": "quake", "lat": c[1], "lon": c[0],
            "name": p.get("place") or "Earthquake",
            "detail": f"M{p.get('mag')} · depth {c[2] if len(c) > 2 else '?'} km",
            "mag": p.get("mag") or 0,
        })
    return out


def _aircraft() -> list[dict]:
    # OpenSky anonymous: rate-limited, returns state vectors.
    data = _fetch_json("https://opensky-network.org/api/states/all", timeout=10)
    out = []
    for s in (data.get("states") or []):
        # [icao24, callsign, country, tpos, tcontact, lon, lat, baro_alt,
        #  on_ground, velocity, heading, ...]
        if len(s) < 11 or s[5] is None or s[6] is None or s[8]:
            continue
        out.append({
            "kind": "aircraft", "lat": s[6], "lon": s[5],
            "name": (s[1] or s[0] or "Aircraft").strip(),
            "detail": f"{s[2]} · {int(s[7] or 0)} m · {int((s[9] or 0) * 3.6)} km/h",
            "heading": s[10] or 0,
        })
        if len(out) >= 400:
            break
    return out


def _iss() -> list[dict]:
    d = _fetch_json("https://api.wheretheiss.at/v1/satellites/25544")
    return [{
        "kind": "iss", "lat": d["latitude"], "lon": d["longitude"],
        "name": "ISS (Zarya)",
        "detail": f"{int(d.get('altitude') or 0)} km up · {int(d.get('velocity') or 0)} km/h",
    }]


_LAYERS = {"quakes": _earthquakes, "aircraft": _aircraft, "iss": _iss}


def feeds(layers: list[str] | None = None) -> dict:
    """Return {layer: {items, note, fetched_at}} for requested layers."""
    wanted = [l for l in (layers or list(_LAYERS)) if l in _LAYERS]
    now = time.time()
    result = {}
    for layer in wanted:
        hit = _CACHE.get(layer)
        if hit and now - hit[0] < _TTL:
            result[layer] = hit[1]
            continue
        try:
            items = _LAYERS[layer]()
            entry = {"items": items, "note": "", "fetched_at": int(now)}
        except Exception as exc:  # fail soft, globe still works
            entry = {"items": [], "note": f"Feed unavailable right now ({type(exc).__name__}).",
                     "fetched_at": int(now)}
        _CACHE[layer] = (now, entry)
        result[layer] = entry
    result["places"] = {"items": PLACES, "note": "", "fetched_at": int(now)}
    return {"layers": result, "public_data_only": True,
            "disclaimer": "Public data only. Feeds can be delayed or wrong — "
                          "not for navigation or safety decisions."}
