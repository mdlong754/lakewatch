import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # the repo folder with lakewatch.py
OUT = os.path.join(HERE, "out"); os.makedirs(OUT, exist_ok=True)
"""Builds an Open-Meteo-shaped response (same keys as the real Hardy response) for testing."""
import math, os
from datetime import datetime, timedelta, date
def build(now_str=os.environ.get("NOW", "2026-11-17T15:45"), rain_hours=(), past_days=31, code_now=0, codes_after=None):
    now = datetime.fromisoformat(now_str)
    start = datetime.combine(now.date() - timedelta(days=past_days), datetime.min.time())
    hours = [start + timedelta(hours=i) for i in range((past_days + 7) * 24)]
    def temp(h): return 45 + 15 * math.sin((h.hour - 9) / 24 * 2 * math.pi) + (h - start).days * 0.05
    def rad(h): return max(0, 580 * math.sin((h.hour - 7) / 10 * math.pi)) if 7 <= h.hour <= 17 else 0
    H = {"time": [h.strftime("%Y-%m-%dT%H:%M") for h in hours],
         "temperature_2m": [round(temp(h), 1) for h in hours],
         "weather_code": [61 if h in rain_hours else (codes_after if codes_after is not None and h > now + timedelta(hours=3) else code_now) for h in hours],
         "pressure_msl": [round(1031 + 2 * math.sin(i / 9), 1) for i, h in enumerate(hours)],
         "precipitation": [0.12 if h in rain_hours else 0 for h in hours],
         "precipitation_probability": [80 if h in rain_hours else 10 for h in hours],
         "wind_speed_10m": [round(3 + 2 * math.sin(i / 5), 1) for i, h in enumerate(hours)],
         "wind_direction_10m": [(i * 13) % 360 for i, h in enumerate(hours)],
         "wind_gusts_10m": [round(6 + 3 * math.sin(i / 4), 1) for i, h in enumerate(hours)],
         "shortwave_radiation": [round(rad(h), 1) for h in hours]}
    H["is_day"] = [1 if 7 <= h.hour < 17 else 0 for h in hours]
    H["relative_humidity_2m"] = [round(60 - 25 * math.sin((h.hour - 9) / 24 * 2 * math.pi)) for h in hours]
    if os.environ.get("NOW"):     # made-up weather for the hour-by-hour pop-ups: a wet, windy tomorrow, then snow
        for i, h in enumerate(hours):
            n = (h.date() - now.date()).days
            pc = {1: max(5, 95 - 14 * abs(h.hour - 14)), 2: 70 if 5 <= h.hour <= 10 else 20}.get(n, 10 if n <= 0 else 5)
            H["precipitation_probability"][i] = pc
            if n > 0: H["weather_code"][i] = (61 if n == 1 else 71) if pc >= 40 else 3 if pc >= 20 else 2 if h.hour % 5 else 0
            if n in (1, 2): H["wind_speed_10m"][i] += 8; H["wind_gusts_10m"][i] += 18
            if pc >= 40: H["precipitation"][i] = 0.06
    H["apparent_temperature"] = [round(t - w * .7, 1) for t, w in zip(H["temperature_2m"], H["wind_speed_10m"])]
    days = sorted({h.date() for h in hours})
    D = {"time": [d.isoformat() for d in days],
         "temperature_2m_max": [max(H["temperature_2m"][i] for i, h in enumerate(hours) if h.date() == d) for d in days],
         "temperature_2m_min": [min(H["temperature_2m"][i] for i, h in enumerate(hours) if h.date() == d) for d in days],
         "sunrise": [f"{d}T07:00" for d in days], "sunset": [f"{d}T17:07" for d in days],
         "daylight_duration": [36425.0 for d in days],
         "precipitation_sum": [round(sum(H["precipitation"][i] for i, h in enumerate(hours) if h.date() == d), 2) for d in days],
         "precipitation_probability_max": [max(H["precipitation_probability"][i] for i, h in enumerate(hours) if h.date() == d) for d in days],
         # forecast days after today cycle through a few kinds of weather
         "weather_code": [code_now if d <= now.date() else [2, 61, 3, 0, 1, 71, 95][(d - now.date()).days % 7] for d in days],
         "wind_speed_10m_max": [round(6 + (i * 3) % 9, 1) for i, d in enumerate(days)],
         "wind_direction_10m_dominant": [(i * 47) % 360 for i, d in enumerate(days)],
         "wind_gusts_10m_max": [max(H["wind_gusts_10m"][i] for i, h in enumerate(hours) if h.date() == d) for d in days],
         "uv_index_max": [2.4 for d in days],
         "snowfall_sum": [1.8 if os.environ.get("NOW") and (d - now.date()).days == 2 else 0 for d in days]}
    mt = [now - timedelta(minutes=15 * k) for k in range(8, -2, -1)]
    M = {"time": [m.strftime("%Y-%m-%dT%H:%M") for m in mt], "wind_speed_10m": [1.1, 1, 1.1, 1.1, 2.1, 2.2, 2.5, 2.6, 2.7, 2.9]}
    raining = any(abs((h - now).total_seconds()) < 3600 for h in rain_hours)
    cur = {"time": now_str, "interval": 900, "temperature_2m": round(temp(now), 1), "relative_humidity_2m": 32,
           "apparent_temperature": 53.4, "dew_point_2m": 29, "precipitation": 0.03 if raining else 0,
           "weather_code": 61 if raining else code_now, "pressure_msl": 1031.5, "wind_speed_10m": 2.7,
           "wind_direction_10m": 306, "wind_gusts_10m": 3.4, "shortwave_radiation": round(rad(now)),
           "uv_index": 1.05 if rad(now) else 0, "is_day": 1 if 7 <= now.hour < 17 else 0}
    return {"current": cur, "minutely_15": M, "hourly": H, "daily": D}


FAKE_NORMALS = [3.0, 2.9, 3.6, 3.4, 4.0, 3.8, 4.1, 3.6, 3.9, 3.1, 3.2, 3.2]   # stands in for lakewatch.rain_normals()
FAKE_RAIN = [2.1, 3.4, 2.6, 1.9, 3.8, 2.2, 4.6, 1.5, 1.2, 1.4, 2.1, 0.6]
def fake_rain_months(start, cutoff):
    """Made-up monthly rain, standing in for lakewatch.rain_by_month (the Rain pop-up's chart)."""
    import lakewatch as L
    out, d = {}, start
    while d <= cutoff:
        out[d.isoformat()[:7]] = FAKE_RAIN[d.month - 1]; d = L.months_back(d, -1)
    return out
