#!/usr/bin/env python3
"""
Smith Mountain Lake level display.

Reads smithmountainlakelevel.com every few minutes, pulls out the current
level, trend (rising/falling and rate) and reading time, saves the site's own
One Week / One Month / One Year chart images, and serves four full-screen
screens (level, week, month, year) at
http://localhost:8080 for a Raspberry Pi screen to show.

Python 3 standard library only. Nothing to pip install.
"""

import json
import math
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# ---------------------------------------------------------------- settings ---
SITE = "http://www.smithmountainlakelevel.com"
WATER_TEMP_URL = "https://www.sml.today/data.js"   # water temperature (sml.today sensor)
WEATHER_LAT, WEATHER_LON = 37.2318, -79.8106          # Hardy, VA (weather screen)
WEATHER_PLACE = "Hardy, VA"
METAR_STATION = "KROA"                                # airport for the METAR/TAF screen (Roanoke)
RADAR_ZOOM = 8                                        # radar screen zoom: 7 = wide region ... 10 = close-up
RADAR_LAT, RADAR_LON = 37.19986, -79.77435            # radar map is centered on the red dot here
RADAR_LABEL = "STB"                                   # name shown next to the red dot
TRAFFIC_LAT, TRAFFIC_LON = RADAR_LAT, RADAR_LON         # air traffic screen is centered on the house
TRAFFIC_RANGE_NM = 10                                 # starting range for the air traffic screen (2.5, 5, 10, 25 or 50)
TRAFFIC_MAX_NM = 50                                   # farthest aircraft fetched
ALERT_RANGE_NM = 50            # pop-up on every screen when a helicopter or military aircraft is this close (0 = off)
ALERT_HELICOPTERS = True
ALERT_MILITARY = True
LOCAL_ADSB_URL = ""            # optional: an ADS-B receiver on the Pi, e.g. "http://localhost/tar1090/data/aircraft.json"
FULL_POND_FT = 795.00          # Smith Mountain Lake normal full pond (AEP)
CHECK_EVERY_MIN = 10           # the site itself updates about once an hour
AUTO_CYCLE_SEC = 0             # flip to the next screen on its own every N seconds (0 = only when tapped)
RETURN_TO_DEFAULT_MIN = 10     # go back to the level screen this many minutes after the last tap (0 = never)
PORT = 8080
STATION_PORT = 8081            # Ecowitt gateway "Customized" upload port (see README)
STATION_STALE_MIN = 10         # treat the station as offline if nothing arrives for this long
STATION_ELEVATION_FT = 860     # STB: ground ~851 ft (USGS) + pole; None = use Open-Meteo's elevation for Hardy
TEMPEST_UDP_PORT = 50222       # Tempest hub's local broadcasts (no account needed); 0 = off
TEMPEST_MULTICAST_GROUP = ""   # leave blank unless a Tempest hub is found to send to a multicast group address
TEMPEST_TOKEN = ""             # optional: Tempest personal access token, for official rain totals and a cloud backup
TEMPEST_STATION_ID = ""        # optional: the Tempest station ID number that goes with the token
DATA_DIR = Path(__file__).resolve().parent / "data"
USER_AGENT = "Lakewatch/1.2 (+https://github.com/mdlong754/lakewatch)"   # Planespotters requires a contact URL here
# -----------------------------------------------------------------------------

PERIOD_URL = SITE + "/Scripts/SMLLevelWeb.exe/period"
RANGES = {"week": "One Week", "month": "One Month", "year": "One Year"}

DATA_DIR.mkdir(exist_ok=True)
STATUS_FILE = DATA_DIR / "status.json"

_lock = threading.Lock()
_status = {}


def chart_file(rng):
    return DATA_DIR / f"chart_{rng}.gif"


def http(url, data=None, timeout=30):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def get_period_page(rng):
    """Ask the site for its page with the chosen chart range (same as clicking the radio button)."""
    html = http(PERIOD_URL, {"_EventSender": "RangeChoice", "RangeChoice": RANGES[rng],
                             "FromDate": "", "ToDate": ""})
    return html.decode("utf-8", errors="replace")


def parse_page(html):
    """Pull the reading out of the site's HTML. Returns a dict or raises ValueError."""
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)

    m_time = re.search(r"Effective\s+(\d{1,2}/\d{1,2}/\d{4})\s+at\s+(\d{1,2}:\d{2})", text)
    m_level = re.search(
        r"Current level is\s+([\d.]+)\s+feet"
        r"(?:\s+and\s+(rising|falling|steady|holding steady|unchanged))?"
        r"(?:\s*\(at a rate of\s+(-?[\d.]+)\s+feet/hour\))?",
        text, re.IGNORECASE)
    if not m_level:
        raise ValueError("Couldn't find 'Current level is ... feet' on the page")

    level = float(m_level.group(1))
    direction = (m_level.group(2) or "steady").lower()
    if direction in ("holding steady", "unchanged"):
        direction = "steady"
    rate = abs(float(m_level.group(3))) if m_level.group(3) else 0.0
    if rate == 0.0:
        direction = "steady"

    reading_time = None
    if m_time:
        reading_time = datetime.strptime(f"{m_time.group(1)} {m_time.group(2)}", "%m/%d/%Y %H:%M")

    chart_src = None
    m_chart = re.search(r'<img[^>]*id="Chart"[^>]*>', html, re.IGNORECASE)
    if m_chart:
        m_src = re.search(r'src="([^"]+)"', m_chart.group(0), re.IGNORECASE)
        if m_src:
            chart_src = urllib.parse.urljoin(SITE + "/", urllib.parse.quote(m_src.group(1), safe="/:@"))

    return {
        "level_ft": level,
        "direction": direction,
        "rate_ft_per_hr": rate,
        "reading_time": reading_time.isoformat() if reading_time else None,
        "chart_src": chart_src,
    }


def save_chart(rng, src):
    img = http(src)
    if not img.startswith(b"GIF"):
        raise ValueError(f"{rng} chart wasn't an image")
    tmp = chart_file(rng).with_suffix(".tmp")
    tmp.write_bytes(img)
    tmp.replace(chart_file(rng))


def get_water_temp():
    """Water temperature from sml.today, e.g. {"water_temp_f": 61.4, "water_temp_delta": -0.2, ...}."""
    js = http(WATER_TEMP_URL).decode("utf-8", errors="replace")
    m = re.search(r"smlData\s*=\s*(\{.*?\})\s*;", js, re.DOTALL)
    if not m:
        raise ValueError("couldn't find smlData in data.js")
    tw = json.loads(m.group(1)).get("tempw") or {}
    if tw.get("value") is None:
        raise ValueError("no water temperature in data.js")
    return {
        "water_temp_f": float(tw["value"]),
        "water_temp_delta": float(tw.get("delta") or 0.0),
        "water_temp_time": datetime.fromtimestamp(tw["epoch"]).isoformat(timespec="seconds")
                           if tw.get("epoch") else None,
    }


# ------------------------------------------------------------------ weather ---
# Local weather for the 5th screen, from Open-Meteo (free, no account needed).

FORECAST_API = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_API = "https://archive-api.open-meteo.com/v1/archive"
HPA_TO_INHG = 0.0295300
RAIN_ARCHIVE_FILE = DATA_DIR / "rain_archive.json"

COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
           "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
COMPASS_WORDS = ["North", "North Northeast", "Northeast", "East Northeast", "East",
                 "East Southeast", "Southeast", "South Southeast", "South",
                 "South Southwest", "Southwest", "West Southwest", "West",
                 "West Northwest", "Northwest", "North Northwest"]
BEAUFORT = [(1, "Calm"), (4, "Light Air"), (8, "Light Breeze"), (13, "Gentle Breeze"),
            (19, "Moderate Breeze"), (25, "Fresh Breeze"), (32, "Strong Breeze"),
            (39, "Near Gale"), (47, "Gale"), (55, "Strong Gale"), (64, "Storm"),
            (73, "Violent Storm"), (999, "Hurricane Force")]


def sky(code):
    """Turn a WMO weather code into (group, words)."""
    if code is None: return ("unknown", "Unknown")
    if code == 0: return ("clear", "Clear")
    if code == 1: return ("clear", "Mostly Clear")
    if code == 2: return ("partly", "Partly Cloudy")
    if code == 3: return ("cloudy", "Cloudy")
    if code in (45, 48): return ("fog", "Fog")
    if code in (51, 53, 55, 56, 57): return ("rain", "Drizzle")
    if code in (61, 63, 65, 66, 67, 80, 81, 82): return ("rain", "Rain")
    if code in (71, 73, 75, 77, 85, 86): return ("snow", "Snow")
    if code in (95, 96, 99): return ("storm", "Thunderstorms")
    return ("unknown", "Unknown")


def compass(deg):
    i = int((deg % 360) / 22.5 + 0.5) % 16
    return COMPASS[i], COMPASS_WORDS[i]


def beaufort(mph):
    for limit, words in BEAUFORT:
        if mph < limit:
            return words
    return "Hurricane Force"


def uv_level(uv):
    if uv < 3: return "Low"
    if uv < 6: return "Moderate"
    if uv < 8: return "High"
    if uv < 11: return "Very High"
    return "Extreme"


def hour_label(dt):
    return dt.strftime("%I:%M %p").lstrip("0")


def http_json(url, params):
    return json.loads(http(url + "?" + urllib.parse.urlencode(params)).decode())


def year_rain_before(year, cutoff):
    """Rain from Jan 1 of `year` up to and including `cutoff` (Open-Meteo's archive), cached once a day."""
    jan1 = date(year, 1, 1)
    if cutoff < jan1:
        return 0.0
    try:
        cached = json.loads(RAIN_ARCHIVE_FILE.read_text())
        if cached.get("through") == cutoff.isoformat():
            return cached["inches"]
    except Exception:
        pass
    data = http_json(ARCHIVE_API, {
        "latitude": WEATHER_LAT, "longitude": WEATHER_LON, "daily": "precipitation_sum",
        "precipitation_unit": "inch", "timezone": "America/New_York",
        "start_date": jan1.isoformat(), "end_date": cutoff.isoformat()})
    inches = sum(x or 0 for x in data["daily"]["precipitation_sum"])
    RAIN_ARCHIVE_FILE.write_text(json.dumps({"through": cutoff.isoformat(), "inches": inches}))
    return inches


def get_weather():
    d = http_json(FORECAST_API, {
        "latitude": WEATHER_LAT, "longitude": WEATHER_LON,
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,dew_point_2m,"
                   "precipitation,weather_code,pressure_msl,wind_speed_10m,wind_direction_10m,"
                   "wind_gusts_10m,shortwave_radiation,uv_index,is_day",
        "minutely_15": "wind_speed_10m",
        "hourly": "temperature_2m,weather_code,pressure_msl,precipitation,precipitation_probability,"
                  "wind_speed_10m,wind_direction_10m,wind_gusts_10m,shortwave_radiation",
        "daily": "temperature_2m_max,temperature_2m_min,sunrise,sunset,daylight_duration,"
                 "precipitation_sum,precipitation_probability_max",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch",
        "timezone": "America/New_York", "past_days": 31, "forecast_days": 2})
    global _om_raw
    _om_raw = d
    today = d["current"]["time"][:10]
    with _st_lock:
        om = _station.setdefault("om_daily", {})
        for day, v in zip(d["daily"]["time"], d["daily"]["precipitation_sum"]):
            if day < today and v is not None:
                om[day] = v
        for k in sorted(om)[:-400]:
            del om[k]
    return summarize_weather(d)


def summarize_weather(d):
    cur, H, D, M = d["current"], d["hourly"], d["daily"], d.get("minutely_15") or {}
    now = datetime.fromisoformat(cur["time"])
    today = now.date()
    hours = [datetime.fromisoformat(t) for t in H["time"]]
    days = [date.fromisoformat(t) for t in D["time"]]
    ti = days.index(today)

    def at(series, when):           # hourly value at a past/future time (nearest hour)
        when = when.replace(minute=0, second=0, microsecond=0)
        if when in hours:
            return H[series][hours.index(when)]
        return None

    today_past = [i for i, h in enumerate(hours) if h.date() == today and h <= now]
    def extreme(series, pick):
        pts = [(H[series][i], hours[i]) for i in today_past if H[series][i] is not None]
        return pick(pts, key=lambda p: p[0]) if pts else (None, None)

    # temperature
    t = cur["temperature_2m"]
    lo, lo_t = extreme("temperature_2m", min)
    hi, hi_t = extreme("temperature_2m", max)
    if lo is None or t < lo: lo, lo_t = t, now
    if hi is None or t > hi: hi, hi_t = t, now
    t1h, t24h = at("temperature_2m", now - timedelta(hours=1)), at("temperature_2m", now - timedelta(hours=24))

    # wind
    wdir = cur["wind_direction_10m"] or 0
    short, words = compass(wdir)
    recent = [v for tm, v in zip(M.get("time", []), M.get("wind_speed_10m", []))
              if v is not None and now - timedelta(hours=1) < datetime.fromisoformat(tm) <= now]
    gust_today = [H["wind_gusts_10m"][i] for i in today_past if H["wind_gusts_10m"][i] is not None]

    # forecast: the next hour, and how long the current sky lasts
    nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    ni = hours.index(nxt) if nxt in hours else len(hours) - 1
    group, text = sky(cur["weather_code"])
    until = None
    for i in range(ni, min(ni + 12, len(hours))):
        if sky(H["weather_code"][i])[0] != group:
            until = hours[i]
            break
    sky_text = f"{text} until {hour_label(until)}" if until else f"{text} for 12+ hours"
    fdir = compass(H["wind_direction_10m"][ni] or 0)[0]
    after_sunset = now >= datetime.fromisoformat(D["sunset"][ti])
    fd = ti + 1 if after_sunset and ti + 1 < len(days) else ti      # tomorrow's high/low after dark

    # sun
    sunrise, sunset = datetime.fromisoformat(D["sunrise"][ti]), datetime.fromisoformat(D["sunset"][ti])
    if now < sunrise:
        left, left_to = sunrise - now, "Sunrise"
    elif now < sunset:
        left, left_to = sunset - now, "Sunset"
    else:
        nxt_rise = datetime.fromisoformat(D["sunrise"][ti + 1]) if ti + 1 < len(days) else sunrise + timedelta(days=1)
        left, left_to = nxt_rise - now, "Sunrise"
    rad = cur["shortwave_radiation"] or 0
    sun_hours = sum(H["shortwave_radiation"][i] or 0 for i in today_past) / 1000.0   # kWh/m2 = peak sun hours
    solar = "None" if rad < 1 else "Low" if rad < 200 else "Limited" if rad < 450 else "Moderate" if rad < 700 else "Strong"

    # rain
    rain_today = sum(H["precipitation"][i] or 0 for i in today_past)
    yesterday = D["precipitation_sum"][ti - 1] if ti > 0 else None
    month = sum(D["precipitation_sum"][i] or 0 for i in range(ti + 1)
                if days[i].month == today.month and days[i].year == today.year)
    first_day = days[0]
    year_recent = sum(D["precipitation_sum"][i] or 0 for i in range(ti + 1) if days[i].year == today.year)
    try:
        year = year_rain_before(today.year, first_day - timedelta(days=1)) + year_recent
    except Exception as e:
        print(f"rain archive failed: {e}", flush=True)
        year = None
    rate = (cur["precipitation"] or 0) * 3600.0 / (d.get("current", {}).get("interval") or 900)

    # barometer
    slp = cur["pressure_msl"] * HPA_TO_INHG
    p_lo, p_lo_t = extreme("pressure_msl", min)
    p_hi, p_hi_t = extreme("pressure_msl", max)
    if p_lo is None or cur["pressure_msl"] < p_lo: p_lo, p_lo_t = cur["pressure_msl"], now
    if p_hi is None or cur["pressure_msl"] > p_hi: p_hi, p_hi_t = cur["pressure_msl"], now
    p3 = at("pressure_msl", now - timedelta(hours=3))
    trend = (slp - p3 * HPA_TO_INHG) / 3 if p3 else 0.0
    if trend > 0.02: trend_word = "Rising Rapidly"
    elif trend > 0.005: trend_word = "Rising"
    elif trend < -0.02: trend_word = "Falling Rapidly"
    elif trend < -0.005: trend_word = "Falling"
    else: trend_word = "Steady"
    if trend < -0.02: outlook = "Stormy weather likely"
    elif trend < -0.005: outlook = "Change likely, possible rain" if slp < 30.1 else "Clouds increasing"
    elif trend > 0.005: outlook = "Improving, fair weather" if slp >= 29.8 else "Clearing"
    else: outlook = "Conditions unchanged"

    r1 = lambda x, n=1: None if x is None else round(x, n)
    return {
        "place": WEATHER_PLACE, "updated": now.isoformat(),
        "is_day": bool(cur.get("is_day")),
        "forecast": {
            "group": group, "text": sky_text, "temp": r1(H["temperature_2m"][ni], 0),
            "wind": r1(H["wind_speed_10m"][ni], 0), "wind_dir": fdir,
            "low": r1(D["temperature_2m_min"][fd], 0), "high": r1(D["temperature_2m_max"][fd], 0),
            "low_high_day": "Tomorrow" if fd != ti else "Today",
            "rain_chance": H["precipitation_probability"][ni], "rain_chance_day": D["precipitation_probability_max"][fd],
            "for_time": hour_label(nxt)},
        "temp": {
            "now": r1(t), "low": r1(lo), "low_time": hour_label(lo_t), "high": r1(hi), "high_time": hour_label(hi_t),
            "per_hour": r1(t - t1h) if t1h is not None else None,
            "per_24h": r1(t - t24h) if t24h is not None else None,
            "range_low": r1(min(lo, D["temperature_2m_min"][ti]), 0),
            "range_high": r1(max(hi, D["temperature_2m_max"][ti]), 0),
            "feels": r1(cur["apparent_temperature"]), "humidity": cur["relative_humidity_2m"],
            "dew": r1(cur["dew_point_2m"])},
        "wind": {
            "now": r1(cur["wind_speed_10m"]), "avg": r1(sum(recent) / len(recent)) if recent else r1(cur["wind_speed_10m"]),
            "gust": r1(cur["wind_gusts_10m"]), "max_gust": r1(max(gust_today + [cur["wind_gusts_10m"] or 0])),
            "deg": round(wdir), "dir": short, "dir_words": words, "beaufort": beaufort(cur["wind_speed_10m"] or 0)},
        "solar": {
            "radiation": round(rad), "uv": r1(cur.get("uv_index") or 0), "uv_level": uv_level(cur.get("uv_index") or 0),
            "sunrise": hour_label(sunrise), "sunset": hour_label(sunset),
            "day_fraction": max(0.0, min(1.0, (now - sunrise) / (sunset - sunrise))),
            "left_hrs": int(left.total_seconds() // 3600), "left_mins": int(left.total_seconds() % 3600 // 60),
            "left_to": left_to, "sun_hours": r1(sun_hours, 2), "solar": solar},
        "rain": {
            "today": r1(rain_today, 2), "yesterday": r1(yesterday, 2), "month": r1(month, 2),
            "year": r1(year, 1), "rate": r1(rate, 2), "raining": rate > 0},
        "baro": {
            "now": r1(slp, 3),
            "low": r1(p_lo * HPA_TO_INHG, 3) if p_lo else None, "low_time": hour_label(p_lo_t) if p_lo_t else "",
            "high": r1(p_hi * HPA_TO_INHG, 3) if p_hi else None, "high_time": hour_label(p_hi_t) if p_hi_t else "",
            "trend": r1(trend, 3), "trend_word": trend_word, "outlook": outlook},
    }


# ------------------------------------------------------------- weather station ---
# Two kinds of home weather station are supported, and both listeners always run:
#  * Ecowitt (e.g. Wittboy GW3001): the gateway's "Customized" upload, protocol "Ecowitt",
#    posts readings here every minute.
#  * Tempest (incl. Tempest '26): the hub sends readings over the home network on port 50222
#    every minute (wind every 3 seconds). Optionally, Tempest's cloud API adds official
#    daily rain totals and keeps working if the local packets can't reach the Pi.
# When readings are fresh they replace Open-Meteo's estimates on the weather screen, panel by panel.

STATION_FILE = DATA_DIR / "station.json"
_om_raw = None
_st_lock = threading.Lock()
_station = {"history": [], "daily_rain": {}, "model": None, "brand": None, "since": None,
            "om_daily": {}, "strikes": {}, "rapid": None, "last_obs": 0, "cloud": None}
_st_last_save = 0.0

ST_FIELDS = {   # our name: Ecowitt field names, first one present wins (piezo gauge before tipping bucket)
    "tempf": ["tempf"], "humidity": ["humidity"], "winddir": ["winddir"],
    "wind": ["windspeedmph"], "gust": ["windgustmph"], "maxgust": ["maxdailygust"],
    "solar": ["solarradiation"], "uv": ["uv"],
    "rain_rate": ["rrain_piezo", "rainratein"], "rain_day": ["drain_piezo", "dailyrainin"],
    "rain_month": ["mrain_piezo", "monthlyrainin"], "rain_year": ["yrain_piezo", "yearlyrainin"],
    "baro_abs": ["baromabsin"], "baro_rel": ["baromrelin"],
    "lightning_num": ["lightning_num"], "lightning_km": ["lightning"], "lightning_time": ["lightning_time"],
}


def _num(v):
    try:
        x = float(v)
        return None if math.isnan(x) else x
    except (TypeError, ValueError):
        return None


def station_load():
    global _station
    try:
        _station.update(json.loads(STATION_FILE.read_text()))
    except Exception:
        pass


def station_save(force=False):
    global _st_last_save
    if force or time.time() - _st_last_save > 300:
        _st_last_save = time.time()
        try:
            with _st_lock:
                text = json.dumps(_station)
            STATION_FILE.write_text(text)
        except OSError:
            pass


def station_add(rec, brand, model=None):
    """Store one reading (already in our units: F, mph, inches, inHg, W/m2)."""
    now = datetime.now()
    rec["t"] = now.isoformat(timespec="seconds")
    with _st_lock:
        h = _station["history"]
        h.append(rec)
        cutoff = (now - timedelta(hours=26)).isoformat()
        while h and h[0]["t"] < cutoff:
            h.pop(0)
        if rec.get("rain_day") is not None:
            _station["daily_rain"][now.date().isoformat()] = rec["rain_day"]
        for k in sorted(_station["daily_rain"])[:-400]:
            del _station["daily_rain"][k]
        _station["brand"] = brand
        _station["model"] = model or _station.get("model")
        if not _station.get("since"):
            _station["since"] = now.date().isoformat()
    station_save(force=bool(rec.get("rain_rate")))


def station_ingest(form):
    """One upload from an Ecowitt gateway (a dict of field -> value)."""
    rec = {}
    for name, keys in ST_FIELDS.items():
        for k in keys:
            if k in form and _num(form[k]) is not None:
                rec[name] = _num(form[k])
                break
    if len(rec) < 2:
        return False
    station_add(rec, "Ecowitt", form.get("model") or form.get("stationtype"))
    return True


# ---- Tempest ----
MPS_TO_MPH, MB_TO_INHG, MM_TO_IN = 2.236936, 0.0295300, 1 / 25.4


def c_to_f(c):
    return None if c is None else c * 9 / 5 + 32


def tempest_packet(msg):
    """One UDP message from a Tempest hub (already decoded from JSON)."""
    kind = msg.get("type")
    if kind == "rapid_wind" and msg.get("ob"):
        ts, mps, deg = (msg["ob"] + [None] * 3)[:3]
        if mps is not None:
            with _st_lock:
                _station["rapid"] = {"ts": ts, "wind": mps * MPS_TO_MPH, "winddir": deg}
        return True
    if kind == "evt_strike" and msg.get("evt"):
        ts, km = (msg["evt"] + [None] * 2)[:2]
        with _st_lock:
            _station["last_strike"] = {"ts": ts, "km": km}
        return True
    if kind != "obs_st" or not msg.get("obs"):
        return False
    o = (msg["obs"][0] + [None] * 18)[:18]
    ts = o[0] or 0
    with _st_lock:                       # the hub can repeat a packet; count each minute once
        if ts and ts <= _station.get("last_obs", 0):
            return True
        _station["last_obs"] = ts
        today = datetime.now().date().isoformat()
        rain_min_in = (o[12] or 0) * MM_TO_IN
        day_total = _station["daily_rain"].get(today, 0.0) + rain_min_in
        strikes_today = _station["strikes"].get(today, 0) + int(o[15] or 0)
        _station["strikes"] = {today: strikes_today}
        last_strike = _station.get("last_strike")
        cloud = _station.get("cloud")
    rec = {"tempf": c_to_f(o[7]), "humidity": o[8],
           "wind": None if o[2] is None else o[2] * MPS_TO_MPH,
           "gust": None if o[3] is None else o[3] * MPS_TO_MPH, "winddir": o[4],
           "solar": o[11], "uv": o[10],
           "rain_rate": rain_min_in * 60, "rain_day": day_total,
           "baro_abs": None if o[6] is None else o[6] * MB_TO_INHG,
           "lightning_num": strikes_today}
    if last_strike:
        rec["lightning_km"], rec["lightning_time"] = last_strike.get("km"), last_strike.get("ts")
    elif o[14]:
        rec["lightning_km"] = o[14]
    if cloud and cloud.get("age_ok") and time.time() - cloud.get("at", 0) < 600:   # Tempest's own daily total beats adding up minutes
        if cloud.get("rain_day") is not None:
            rec["rain_day"] = max(cloud["rain_day"], 0)
        if cloud.get("slp") is not None:
            rec["baro_rel"] = cloud["slp"]
    station_add({k: v for k, v in rec.items() if v is not None}, "Tempest", msg.get("serial_number"))
    return True


def tempest_udp_loop():
    import socket
    import struct
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", TEMPEST_UDP_PORT))
    if TEMPEST_MULTICAST_GROUP:
        mreq = struct.pack("4sl", socket.inet_aton(TEMPEST_MULTICAST_GROUP), socket.INADDR_ANY)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    print(f"Listening for a Tempest hub on port {TEMPEST_UDP_PORT}", flush=True)
    while True:
        try:
            data, _ = sock.recvfrom(4096)
            tempest_packet(json.loads(data.decode("utf-8", errors="replace")))
        except Exception as e:
            print(f"Tempest packet skipped: {e}", flush=True)


TEMPEST_API = "https://swd.weatherflow.com/swd/rest/observations/station/"


def tempest_cloud_once():
    """Latest observation from Tempest's cloud API (values are metric)."""
    d = http_json(TEMPEST_API + str(TEMPEST_STATION_ID), {"token": TEMPEST_TOKEN})
    ob = (d.get("obs") or [None])[0]
    if not ob:
        raise ValueError("no observation in the reply")
    age_min = (time.time() - (ob.get("timestamp") or 0)) / 60
    mm = lambda v: None if v is None else v * MM_TO_IN
    slp = ob.get("sea_level_pressure")
    slp = None if slp is None else (slp * MB_TO_INHG if slp > 100 else slp)
    cloud = {"age_ok": age_min < 15, "at": time.time(), "rain_day": mm(ob.get("precip_accum_local_day")),
             "rain_yesterday": mm(ob.get("precip_accum_local_yesterday_final", ob.get("precip_accum_local_yesterday"))),
             "slp": slp}
    with _st_lock:
        _station["cloud"] = cloud
        local_fresh = _station["history"] and _station.get("brand") == "Tempest" and \
            (datetime.now() - datetime.fromisoformat(_station["history"][-1]["t"])).total_seconds() < 180
        if cloud["rain_yesterday"] is not None:
            y = (datetime.now().date() - timedelta(days=1)).isoformat()
            _station["daily_rain"][y] = cloud["rain_yesterday"]
    if not local_fresh and cloud["age_ok"]:   # local packets aren't arriving: use the cloud reading instead
        rec = {"tempf": c_to_f(ob.get("air_temperature")), "humidity": ob.get("relative_humidity"),
               "wind": None if ob.get("wind_avg") is None else ob["wind_avg"] * MPS_TO_MPH,
               "gust": None if ob.get("wind_gust") is None else ob["wind_gust"] * MPS_TO_MPH,
               "winddir": ob.get("wind_direction"), "solar": ob.get("solar_radiation"), "uv": ob.get("uv"),
               "rain_rate": (mm(ob.get("precip")) or 0) * 60, "rain_day": cloud["rain_day"], "baro_rel": slp,
               "lightning_km": ob.get("lightning_strike_last_distance"),
               "lightning_time": ob.get("lightning_strike_last_epoch")}
        today = datetime.now().date().isoformat()
        with _st_lock:
            n = _station["strikes"].get(today, 0) + int(ob.get("lightning_strike_count") or 0)
            _station["strikes"] = {today: n}
        rec["lightning_num"] = n
        station_add({k: v for k, v in rec.items() if v is not None}, "Tempest", "Tempest (cloud)")


def tempest_cloud_loop():
    while True:
        try:
            tempest_cloud_once()
        except Exception as e:
            print(f"Tempest cloud check failed: {e}", flush=True)
        time.sleep(60)


def dew_point_f(tf, rh):
    tc = (tf - 32) / 1.8
    g = math.log(max(rh, 1) / 100) + 17.62 * tc / (243.12 + tc)
    return (243.12 * g / (17.62 - g)) * 1.8 + 32


def feels_like_f(tf, rh, mph):
    if tf <= 50 and mph > 3:
        return 35.74 + 0.6215 * tf - 35.75 * mph ** 0.16 + 0.4275 * tf * mph ** 0.16
    if tf >= 80 and rh is not None:
        return (-42.379 + 2.04901523 * tf + 10.14333127 * rh - .22475541 * tf * rh - .00683783 * tf * tf
                - .05481717 * rh * rh + .00122874 * tf * tf * rh + .00085282 * tf * rh * rh - .00000199 * tf * tf * rh * rh)
    return tf


def sea_level_inhg(rec):
    """Pressure for the barometer. Uses the gateway's relative pressure if it has been calibrated,
    otherwise converts absolute pressure to sea level using the station's height."""
    rel, absp = rec.get("baro_rel"), rec.get("baro_abs")
    if rel is not None and (absp is None or abs(rel - absp) > 0.05):
        return rel
    if absp is None:
        return None
    elev_m = STATION_ELEVATION_FT * 0.3048 if STATION_ELEVATION_FT else (_om_raw or {}).get("elevation", 0) or 0
    tc = ((rec.get("tempf") or 59) - 32) / 1.8
    return absp * (1 - 0.0065 * elev_m / (tc + 0.0065 * elev_m + 273.15)) ** -5.257


def merge_station(w):
    """Weather summary with live station readings swapped in, plus where each panel's data came from."""
    with _st_lock:
        hist = [dict(r) for r in _station["history"]]
        daily = dict(_station["daily_rain"])
        model = _station.get("model")
        brand = _station.get("brand") or "Station"
        rapid = dict(_station["rapid"]) if _station.get("rapid") else None
        om_daily = dict(_station.get("om_daily") or {})
        since = _station.get("since")
        last_strike = dict(_station["last_strike"]) if _station.get("last_strike") else None
    now = datetime.now()
    last = hist[-1] if hist else None
    age = (now - datetime.fromisoformat(last["t"])).total_seconds() / 60 if last else None
    fresh = age is not None and age <= STATION_STALE_MIN
    if not w and not fresh:
        return w
    w = json.loads(json.dumps(w)) if w else blank_weather()
    w["station"] = {"seen": last is not None, "fresh": fresh, "age_min": round(age) if age is not None else None,
                    "model": model, "brand": brand}
    src = {"forecast": "model", "temp": "model", "wind": "model", "solar": "model", "rain": "model", "baro": "model"}
    w["sources"] = src
    if not fresh:
        return w

    for r in hist:
        r["_dt"] = datetime.fromisoformat(r["t"])
    midnight = datetime.combine(now.date(), datetime.min.time())
    today = [r for r in hist if r["_dt"] >= midnight]
    whole_day = bool(today) and today[0]["_dt"] <= midnight + timedelta(minutes=60)

    def pts(key, rows=today):
        return [(r[key], r["_dt"]) for r in rows if r.get(key) is not None]

    def near(key, minutes, tol=20):
        target = now - timedelta(minutes=minutes)
        best = None
        for r in hist:
            if r.get(key) is None:
                continue
            d = abs((r["_dt"] - target).total_seconds()) / 60
            if d <= tol and (best is None or d < best[0]):
                best = (d, r[key])
        return best[1] if best else None

    def lowhigh(key, cur_lo, cur_hi, conv=lambda x: x):
        p = [(conv(v), t) for v, t in pts(key)]
        if not p:
            return None
        lo, hi = min(p, key=lambda x: x[0]), max(p, key=lambda x: x[0])
        out = {"low": lo[0], "low_time": hour_label(lo[1]), "high": hi[0], "high_time": hour_label(hi[1])}
        if not whole_day:      # station started partway through today: keep the earlier estimate if it's more extreme
            if cur_lo[0] is not None and cur_lo[0] < lo[0]:
                out["low"], out["low_time"] = cur_lo
            if cur_hi[0] is not None and cur_hi[0] > hi[0]:
                out["high"], out["high_time"] = cur_hi
        return out

    r1 = lambda x, n=1: None if x is None else round(x, n)

    # temperature
    T = last.get("tempf")
    if T is not None:
        t = w["temp"]
        rh = last.get("humidity")
        lh = lowhigh("tempf", (t.get("low"), t.get("low_time")), (t.get("high"), t.get("high_time")))
        t.update({"now": r1(T), "low": r1(lh["low"]), "low_time": lh["low_time"],
                  "high": r1(lh["high"]), "high_time": lh["high_time"]})
        h1, h24 = near("tempf", 60), near("tempf", 1440, 30)
        if h1 is not None: t["per_hour"] = r1(T - h1)
        if h24 is not None: t["per_24h"] = r1(T - h24)
        t["range_low"] = r1(min(t["low"], t.get("range_low") if t.get("range_low") is not None else t["low"]), 0)
        t["range_high"] = r1(max(t["high"], t.get("range_high") if t.get("range_high") is not None else t["high"]), 0)
        if rh is not None:
            t["humidity"] = round(rh)
            t["dew"] = r1(dew_point_f(T, rh))
        t["feels"] = r1(feels_like_f(T, rh, last.get("wind") or 0))
        src["temp"] = "station"

    # wind
    if last.get("wind") is not None:
        wd = w["wind"]
        recent = [r["wind"] for r in hist if r.get("wind") is not None and r["_dt"] >= now - timedelta(minutes=10)]
        gusts = [v for v, _ in pts("gust")]
        wd.update({"now": r1(last["wind"]), "avg": r1(sum(recent) / len(recent)) if recent else r1(last["wind"]),
                   "beaufort": beaufort(last["wind"])})
        if last.get("gust") is not None: wd["gust"] = r1(last["gust"])
        mg = last.get("maxgust") if last.get("maxgust") is not None else (max(gusts) if gusts else None)
        if mg is not None: wd["max_gust"] = r1(mg)
        if last.get("winddir") is not None:
            wd["deg"] = round(last["winddir"])
            wd["dir"], wd["dir_words"] = compass(last["winddir"])
        if rapid and rapid.get("ts") and time.time() - rapid["ts"] < 60:     # Tempest: wind every 3 seconds
            wd["now"] = r1(rapid["wind"])
            wd["beaufort"] = beaufort(rapid["wind"])
            if rapid.get("winddir") is not None:
                wd["deg"] = round(rapid["winddir"])
                wd["dir"], wd["dir_words"] = compass(rapid["winddir"])
        src["wind"] = "station"

    # sun and UV
    if last.get("solar") is not None or last.get("uv") is not None:
        so = w["solar"]
        if last.get("solar") is not None:
            rad = last["solar"]
            so["radiation"] = round(rad)
            so["solar"] = "None" if rad < 1 else "Low" if rad < 200 else "Limited" if rad < 450 else "Moderate" if rad < 700 else "Strong"
            sp = pts("solar")
            if whole_day and len(sp) > 1:     # integrate W/m2 over today = kWh/m2 = peak sun hours
                wh = sum((a[0] + b[0]) / 2 * (b[1] - a[1]).total_seconds() / 3600 for a, b in zip(sp, sp[1:])
                         if (b[1] - a[1]).total_seconds() < 1800)
                so["sun_hours"] = r1(wh / 1000, 2)
        if last.get("uv") is not None:
            so["uv"] = r1(last["uv"])
            so["uv_level"] = uv_level(last["uv"])
        src["solar"] = "station"

    # rain
    if last.get("rain_day") is not None:
        ra = w["rain"]
        ra["today"] = r1(last["rain_day"], 2)
        y = daily.get((now.date() - timedelta(days=1)).isoformat())
        if y is not None: ra["yesterday"] = r1(y, 2)
        if last.get("rain_month") is not None: ra["month"] = r1(last["rain_month"], 2)
        if last.get("rain_year") is not None: ra["year"] = r1(last["rain_year"], 1)
        if last.get("rain_month") is None and since:      # e.g. Tempest: build totals from its daily rain
            td = now.date().isoformat()
            om_today = 0.0
            if _om_raw and td in _om_raw["daily"]["time"]:
                om_today = _om_raw["daily"]["precipitation_sum"][_om_raw["daily"]["time"].index(td)] or 0.0
            seen = {k: v for k, v in daily.items() if since < k < td}     # whole days the station measured
            seen[td] = last["rain_day"]

            def swap(prefix, estimate):    # estimate with the station's days swapped in
                days = {k: v for k, v in seen.items() if k.startswith(prefix)}
                est = om_today + sum(om_daily.get(k, 0) for k in days if k != td)
                return max(0.0, (estimate or 0) - est + sum(days.values()))
            ra["month"] = r1(swap(td[:7], ra.get("month")), 2)
            if ra.get("year") is not None:
                ra["year"] = r1(swap(td[:4], ra["year"]), 1)
        if last.get("rain_rate") is not None:
            ra["rate"] = r1(last["rain_rate"], 2)
            ra["raining"] = last["rain_rate"] > 0
        src["rain"] = "station"

    # barometer
    slp = sea_level_inhg(last)
    if slp is not None:
        b = w["baro"]
        for r in hist:
            r["_slp"] = sea_level_inhg(r)
        lh = lowhigh("_slp", (b.get("low"), b.get("low_time")), (b.get("high"), b.get("high_time")))
        b.update({"now": r1(slp, 3), "low": r1(lh["low"], 3), "low_time": lh["low_time"],
                  "high": r1(lh["high"], 3), "high_time": lh["high_time"]})
        p3 = near("_slp", 180, 30)
        if p3 is not None:
            trend = (slp - p3) / 3
            b["trend"] = r1(trend, 3)
            b["trend_word"] = ("Rising Rapidly" if trend > 0.02 else "Rising" if trend > 0.005 else
                               "Falling Rapidly" if trend < -0.02 else "Falling" if trend < -0.005 else "Steady")
            b["outlook"] = ("Stormy weather likely" if trend < -0.02 else
                            ("Change likely, possible rain" if slp < 30.1 else "Clouds increasing") if trend < -0.005 else
                            ("Improving, fair weather" if slp >= 29.8 else "Clearing") if trend > 0.005 else
                            "Conditions unchanged")
        src["baro"] = "station"

    # lightning (WH57 sensor, if added)
    if last.get("lightning_num") is not None:
        lt, km = last.get("lightning_time"), last.get("lightning_km")
        if last_strike and last_strike.get("ts") and (not lt or last_strike["ts"] > lt):   # Tempest strike event
            lt, km = last_strike["ts"], last_strike.get("km")
        w["lightning"] = {"count": int(last["lightning_num"]),
                          "miles": r1(km * 0.621371, 0) if km else None,
                          "time": hour_label(datetime.fromtimestamp(lt)) if lt else None}
    return w


def blank_weather():
    """Empty summary so the screen can still show station readings if Open-Meteo has never answered."""
    return {"place": WEATHER_PLACE, "updated": None, "is_day": True,
            "forecast": {"group": "unknown", "text": "Forecast unavailable", "temp": None, "wind": None, "wind_dir": "",
                         "low": None, "high": None, "low_high_day": "Today", "rain_chance": None,
                         "rain_chance_day": None, "for_time": "--"},
            "temp": {"now": None, "low": None, "low_time": "", "high": None, "high_time": "", "per_hour": None,
                     "per_24h": None, "range_low": None, "range_high": None, "feels": None, "humidity": None, "dew": None},
            "wind": {"now": None, "avg": None, "gust": None, "max_gust": None, "deg": 0, "dir": "", "dir_words": "",
                     "beaufort": ""},
            "solar": {"radiation": 0, "uv": 0, "uv_level": "Low", "sunrise": "", "sunset": "", "day_fraction": 0,
                      "left_hrs": 0, "left_mins": 0, "left_to": "", "sun_hours": None, "solar": ""},
            "rain": {"today": None, "yesterday": None, "month": None, "year": None, "rate": 0, "raining": False},
            "baro": {"now": None, "low": None, "low_time": "", "high": None, "high_time": "", "trend": 0,
                     "trend_word": "", "outlook": ""}}


class StationHandler(BaseHTTPRequestHandler):
    """Receives the gateway's uploads (any path; the README suggests /data/report/)."""
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(n, 65536)).decode("utf-8", errors="replace")
        form = {k: v[-1] for k, v in urllib.parse.parse_qs(body).items()}
        ok = station_ingest(form)
        self.send_response(200 if ok else 400)
        self.end_headers()
        self.wfile.write(b"OK" if ok else b"no readings")

    def do_GET(self):   # some setups send readings as a GET query string
        form = {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}
        ok = bool(form) and station_ingest(form)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK" if ok else b"Lake display: station receiver is running")

    def log_message(self, *args):
        pass


# ------------------------------------------------------------------- aviation ---
# METAR (current observation) and TAF (forecast) for METAR_STATION, from the
# National Weather Service's Aviation Weather Center (aviationweather.gov).

AWC_API = "https://aviationweather.gov/api/data/"
COVER_WORDS = {"FEW": "Few", "SCT": "Scattered", "BKN": "Broken", "OVC": "Overcast", "VV": "Obscured",
               "OVX": "Obscured", "CLR": "Clear", "SKC": "Clear", "NSC": "Clear", "NCD": "Clear", "CAVOK": "Clear"}
WX_WORDS = {"TS": "Thunderstorm", "SH": "Showers", "FZ": "Freezing", "BL": "Blowing", "DR": "Drifting",
            "MI": "Shallow", "BC": "Patches", "PR": "Partial", "VC": "Nearby",
            "RA": "Rain", "SN": "Snow", "DZ": "Drizzle", "PL": "Ice Pellets", "GR": "Hail", "GS": "Small Hail",
            "SG": "Snow Grains", "IC": "Ice Crystals", "UP": "Precip", "BR": "Mist", "FG": "Fog", "HZ": "Haze",
            "FU": "Smoke", "DU": "Dust", "SA": "Sand", "VA": "Ash", "SQ": "Squalls", "FC": "Funnel Cloud",
            "SS": "Sandstorm", "DS": "Duststorm", "PO": "Dust Whirls"}


def vis_miles(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).replace("+", "").replace("P", "").replace("SM", "").strip()
    try:
        if " " in t:                      # e.g. "1 1/2"
            a, b = t.split(" ", 1)
            return float(a) + vis_miles(b)
        if "/" in t:
            n, d = t.split("/")
            return float(n) / float(d)
        return float(t)
    except (ValueError, ZeroDivisionError):
        return None


def vis_text(v):
    if v is None:
        return "--"
    plus = isinstance(v, str) and "+" in v
    m = vis_miles(v)
    if m is None:
        return str(v)
    if m >= 10:
        return "10SM"                     # METARs top out at 10 miles
    whole, frac = int(m), round(m - int(m), 2)
    fr = {0.25: "1/4", 0.5: "1/2", 0.75: "3/4"}.get(frac)
    txt = (f"{whole} {fr}" if whole else fr) if fr else f"{m:g}"
    return f"{txt}{'+' if plus else ''}SM"


def ceiling_ft(clouds, vert_vis=None):
    bases = [c.get("base") for c in clouds or [] if c.get("cover") in ("BKN", "OVC", "VV", "OVX") and c.get("base") is not None]
    if vert_vis:
        bases.append(vert_vis)
    return min(bases) if bases else None


def flight_category(clouds, vis, vert_vis=None):
    ceil, v = ceiling_ft(clouds, vert_vis), vis_miles(vis)
    ceil = 99999 if ceil is None else ceil
    v = 99 if v is None else v
    if ceil < 500 or v < 1: return "LIFR"
    if ceil < 1000 or v < 3: return "IFR"
    if ceil <= 3000 or v <= 5: return "MVFR"
    return "VFR"


def clouds_text(clouds, vert_vis=None, layers_shown=1):
    if vert_vis:
        return f"Sky obscured, {vert_vis:,} ft"
    layers = [c for c in clouds or [] if c.get("cover")]
    if not layers or all(COVER_WORDS.get(c["cover"]) == "Clear" for c in layers):
        return "Clear"
    shown = [c for c in layers if c.get("base") is not None]
    ceil = [c for c in shown if c["cover"] in ("BKN", "OVC")]
    pick = (ceil[:1] + [c for c in shown if c not in ceil[:1]])[:layers_shown] if ceil else shown[:layers_shown]
    pick.sort(key=lambda c: c["base"])
    return " / ".join(f"{COVER_WORDS.get(c['cover'], c['cover'])} at {c['base']:,}" for c in pick) or "Clear"


def wind_text(wdir, wspd, wgst=None):
    if wspd is None:
        return "--"
    if wspd == 0:
        return "Calm"
    d = "VRB" if str(wdir).upper().startswith("V") else f"{int(wdir):03d}" if wdir is not None else "---"
    return f"{d} @ {int(wspd)} kt" + (f" G{int(wgst)}" if wgst else "")


def wx_words(wx):
    """Turn weather codes like '-SHRA BR' into words like 'Light Rain Showers, Mist'."""
    if not wx:
        return ""
    out = []
    for tok in str(wx).split():
        pre, phen, t = [], [], tok
        if t.startswith("+"): pre.append("Heavy"); t = t[1:]
        elif t.startswith("-"): pre.append("Light"); t = t[1:]
        if t.startswith("VC"): pre.insert(0, "Nearby"); t = t[2:]
        showers = thunder = False
        while t:
            code, t = t[:2], t[2:]
            if code == "SH": showers = True
            elif code == "TS": thunder = True
            else: phen.append(WX_WORDS.get(code, code))
        if showers:
            phen.append("Showers")
        if thunder:
            words = (["Nearby"] if "Nearby" in pre else []) + ["Thunderstorm"]
            rest = [p for p in pre if p != "Nearby"] + phen
            if rest:
                words += ["with"] + rest
        else:
            words = pre + phen
        out.append(" ".join(words))
    return ", ".join(out)


def density_altitude_ft(elev_ft, altim_inhg, temp_c):
    pa = elev_ft + (29.92 - altim_inhg) * 1000
    isa = 15 - 1.98 * pa / 1000
    return round((pa + 118.8 * (temp_c - isa)) / 10) * 10


def get_aviation():
    m = http_json(AWC_API + "metar", {"ids": METAR_STATION, "format": "json"})
    if not m:
        raise ValueError(f"no METAR for {METAR_STATION}")
    m = m[0]
    elev_ft = round((m.get("elev") or 0) * 3.28084)
    altim = m.get("altim")
    altim_in = None if altim is None else (altim * 0.0295300 if altim > 100 else altim)
    temp, dewp = m.get("temp"), m.get("dewp")
    metar = {
        "station": m.get("icaoId", METAR_STATION), "name": m.get("name", ""),
        "obs_time": datetime.fromtimestamp(m["obsTime"]).isoformat() if m.get("obsTime") else None,
        "category": m.get("fltCat") or flight_category(m.get("clouds"), m.get("visib"), m.get("vertVis")),
        "wind": wind_text(m.get("wdir"), m.get("wspd"), m.get("wgst")),
        "clouds": clouds_text(m.get("clouds"), m.get("vertVis")),
        "vis": vis_text(m.get("visib")),
        "altim": None if altim_in is None else round(altim_in, 2),
        "temp": temp, "dewp": dewp, "elev": elev_ft,
        "da": density_altitude_ft(elev_ft, altim_in, temp) if None not in (altim_in, temp) else None,
        "wx": wx_words(m.get("wxString")), "raw": m.get("rawOb", ""),
    }
    periods = []
    try:
        t = http_json(AWC_API + "taf", {"ids": METAR_STATION, "format": "json"})
        now = time.time()
        for f in (t[0].get("fcsts") if t else []) or []:
            if (f.get("timeTo") or 0) <= now:
                continue
            change = f.get("fcstChange") or ""
            label = {"TEMPO": "Temporarily", "BECMG": "Becoming", "PROB": f"{f.get('probability') or ''}% chance"}.get(change, "")
            if change == "TEMPO" and f.get("probability"):
                label = f"{f['probability']}% chance"
            has_sky = bool(f.get("clouds")) or f.get("vertVis")
            periods.append({
                "from": datetime.fromtimestamp(f["timeFrom"]).isoformat(), "to": datetime.fromtimestamp(f["timeTo"]).isoformat(),
                "change": label,
                "category": flight_category(f.get("clouds"), f.get("visib"), f.get("vertVis")) if (has_sky or f.get("visib")) else None,
                "wind": wind_text(f.get("wdir"), f.get("wspd"), f.get("wgst")) if f.get("wspd") is not None else None,
                "vis": vis_text(f.get("visib")) if f.get("visib") is not None else None,
                "clouds": clouds_text(f.get("clouds"), f.get("vertVis")) if has_sky else None,
                "wx": wx_words(f.get("wxString")),
            })
            if len(periods) == 5:
                break
    except Exception as e:
        print(f"TAF failed: {e}", flush=True)
    return {"metar": metar, "taf": periods}


# ------------------------------------------------------------ air traffic ---
# Live aircraft come from the free community ADS-B networks (adsb.lol, with
# airplanes.live as a backup). If an ADS-B receiver is ever added to the Pi,
# point LOCAL_ADSB_URL at its aircraft.json and it is used first.

TRAFFIC_FEEDS = ["https://api.adsb.lol/v2/point/{lat}/{lon}/{nm}",
                 "https://api.airplanes.live/v2/point/{lat}/{lon}/{nm}"]
ROUTE_API = "https://api.adsb.lol/api/0/routeset"
ROUTE_API2 = "https://api.adsbdb.com/v0/callsign/{cs}"
PHOTO_API = "https://api.planespotters.net/pub/photos/hex/{hex}"
PHOTO_API2 = "https://api.adsbdb.com/v0/aircraft/{hex}"   # backup: airport-data.com photos, strong on small planes

_traffic = {"t": 0, "data": None}
_traffic_lock = threading.Lock()
_trails = {}           # hex -> [(time, lat, lon), ...]
_route_cache = {}      # callsign -> (time, route or None)
_photo_cache = {}      # hex -> (time, photo or None)

AIRLINES = {
    "AAL": "American Airlines", "DAL": "Delta Air Lines", "UAL": "United Airlines", "SWA": "Southwest Airlines",
    "JBU": "JetBlue", "ASA": "Alaska Airlines", "NKS": "Spirit Airlines", "FFT": "Frontier Airlines",
    "AAY": "Allegiant Air", "SCX": "Sun Country", "MXY": "Breeze Airways", "HAL": "Hawaiian Airlines",
    "ENY": "Envoy (American Eagle)", "PDT": "Piedmont (American Eagle)", "JIA": "PSA (American Eagle)",
    "RPA": "Republic Airways", "SKW": "SkyWest", "EDV": "Endeavor (Delta Connection)",
    "ASH": "Mesa (United Express)", "GJS": "GoJet", "CPZ": "Compass Airlines", "QXE": "Horizon Air",
    "FDX": "FedEx", "UPS": "UPS", "GTI": "Atlas Air", "ABX": "ABX Air", "ATN": "Air Transport Intl",
    "5Y": "Atlas Air", "CKS": "Kalitta Air", "AMF": "Ameriflight", "MTN": "Mountain Air Cargo",
    "EJA": "NetJets", "LXJ": "Flexjet", "XOJ": "XOJET", "JRE": "JetReady", "TWY": "Solairus",
    "VJA": "VistaJet", "WWI": "Western Global", "ACA": "Air Canada", "JZA": "Jazz (Air Canada)",
    "WJA": "WestJet", "BAW": "British Airways", "VIR": "Virgin Atlantic", "DLH": "Lufthansa",
    "AFR": "Air France", "KLM": "KLM", "IBE": "Iberia", "EIN": "Aer Lingus", "UAE": "Emirates",
    "QTR": "Qatar Airways", "ETD": "Etihad", "THY": "Turkish Airlines", "AMX": "Aeromexico",
    "VOI": "Volaris", "CMP": "Copa Airlines", "AVA": "Avianca", "LAN": "LATAM", "ICE": "Icelandair",
    "RCH": "US Air Force (Air Mobility)", "CNV": "US Navy", "PAT": "US Army", "CGX": "US Coast Guard",
    "N": "Private",
}
AIRCRAFT_TYPES = {
    "A319": "Airbus A319", "A320": "Airbus A320", "A321": "Airbus A321", "A20N": "Airbus A320neo",
    "A21N": "Airbus A321neo", "A332": "Airbus A330-200", "A333": "Airbus A330-300", "A339": "Airbus A330-900neo",
    "A359": "Airbus A350-900", "A388": "Airbus A380", "BCS1": "Airbus A220-100", "BCS3": "Airbus A220-300",
    "B712": "Boeing 717", "B737": "Boeing 737-700", "B738": "Boeing 737-800", "B739": "Boeing 737-900",
    "B37M": "Boeing 737 MAX 7", "B38M": "Boeing 737 MAX 8", "B39M": "Boeing 737 MAX 9", "B752": "Boeing 757-200",
    "B753": "Boeing 757-300", "B762": "Boeing 767-200", "B763": "Boeing 767-300", "B764": "Boeing 767-400",
    "B744": "Boeing 747-400", "B748": "Boeing 747-8", "B772": "Boeing 777-200", "B77W": "Boeing 777-300ER",
    "B77L": "Boeing 777-200LR", "B788": "Boeing 787-8", "B789": "Boeing 787-9", "B78X": "Boeing 787-10",
    "MD11": "McDonnell Douglas MD-11", "CRJ2": "Bombardier CRJ200", "CRJ7": "Bombardier CRJ700",
    "CRJ9": "Bombardier CRJ900", "CRJX": "Bombardier CRJ1000", "E135": "Embraer ERJ-135", "E145": "Embraer ERJ-145",
    "E170": "Embraer 170", "E75L": "Embraer 175", "E75S": "Embraer 175", "E190": "Embraer 190", "E195": "Embraer 195",
    "E290": "Embraer E190-E2", "DH8D": "De Havilland Dash 8-400", "AT76": "ATR 72-600", "AT75": "ATR 72-500",
    "C172": "Cessna 172 Skyhawk", "C182": "Cessna 182 Skylane", "C152": "Cessna 152", "C150": "Cessna 150",
    "C206": "Cessna 206", "C208": "Cessna 208 Caravan", "C210": "Cessna 210 Centurion", "C310": "Cessna 310",
    "C340": "Cessna 340", "C414": "Cessna 414", "C421": "Cessna 421", "C25A": "Cessna Citation CJ2",
    "C25B": "Cessna Citation CJ3", "C25C": "Cessna Citation CJ4", "C510": "Cessna Citation Mustang",
    "C525": "Cessna CitationJet", "C560": "Cessna Citation V", "C56X": "Cessna Citation Excel",
    "C680": "Cessna Citation Sovereign", "C68A": "Cessna Citation Latitude", "C700": "Cessna Citation Longitude",
    "C750": "Cessna Citation X", "PA28": "Piper Cherokee", "P28A": "Piper Cherokee", "P28R": "Piper Arrow",
    "P28B": "Piper Dakota", "PA32": "Piper Saratoga", "PA34": "Piper Seneca", "PA44": "Piper Seminole",
    "PA46": "Piper Malibu", "P46T": "Piper Meridian", "PA18": "Piper Super Cub", "J3": "Piper Cub",
    "SR20": "Cirrus SR20", "SR22": "Cirrus SR22", "S22T": "Cirrus SR22T", "SF50": "Cirrus Vision Jet",
    "BE35": "Beechcraft Bonanza", "BE36": "Beechcraft Bonanza", "BE33": "Beechcraft Debonair",
    "BE58": "Beechcraft Baron", "BE55": "Beechcraft Baron", "BE9L": "Beechcraft King Air 90",
    "BE20": "Beechcraft King Air 200", "B350": "Beechcraft King Air 350", "BE40": "Beechjet 400",
    "M20P": "Mooney M20", "M20T": "Mooney M20 Turbo", "DA40": "Diamond DA40", "DA42": "Diamond DA42",
    "DA62": "Diamond DA62", "TBM7": "Daher TBM 700", "TBM8": "Daher TBM 850", "TBM9": "Daher TBM 900",
    "PC12": "Pilatus PC-12", "PC24": "Pilatus PC-24", "E50P": "Embraer Phenom 100", "E55P": "Embraer Phenom 300",
    "E545": "Embraer Legacy 450", "E550": "Embraer Praetor 600", "CL30": "Bombardier Challenger 300",
    "CL35": "Bombardier Challenger 350", "CL60": "Bombardier Challenger 600", "GLEX": "Bombardier Global Express",
    "GL5T": "Bombardier Global 5000", "GL7T": "Bombardier Global 7500", "LJ35": "Learjet 35", "LJ45": "Learjet 45",
    "LJ60": "Learjet 60", "LJ75": "Learjet 75", "GLF4": "Gulfstream IV", "GLF5": "Gulfstream V",
    "GLF6": "Gulfstream G650", "G280": "Gulfstream G280", "FA50": "Dassault Falcon 50", "FA7X": "Dassault Falcon 7X",
    "F900": "Dassault Falcon 900", "F2TH": "Dassault Falcon 2000", "HDJT": "HondaJet", "H25B": "Hawker 800",
    "EC35": "Airbus H135 helicopter", "EC45": "Airbus H145 helicopter", "EC30": "Airbus H130 helicopter",
    "AS50": "Airbus AS350 helicopter", "B06": "Bell 206 helicopter", "B407": "Bell 407 helicopter",
    "B429": "Bell 429 helicopter", "R22": "Robinson R22 helicopter", "R44": "Robinson R44 helicopter",
    "R66": "Robinson R66 helicopter", "S76": "Sikorsky S-76 helicopter", "H60": "Black Hawk helicopter",
    "A139": "Leonardo AW139 helicopter", "C130": "Lockheed C-130 Hercules", "C30J": "Lockheed C-130J Hercules",
    "C17": "Boeing C-17 Globemaster III", "C5M": "Lockheed C-5 Galaxy", "K35R": "Boeing KC-135",
    "KC46": "Boeing KC-46", "F16": "F-16 Fighting Falcon", "F18S": "F/A-18 Super Hornet", "F35": "F-35 Lightning II",
    "T38": "Northrop T-38 Talon", "T6": "Beechcraft T-6 Texan II", "B52": "Boeing B-52",
    "A306": "Airbus A300", "C177": "Cessna 177 Cardinal", "C180": "Cessna 180 Skywagon", "C185": "Cessna 185 Skywagon",
    "T206": "Cessna T206 Turbo Stationair", "COL4": "Cessna 400 Corvalis", "PA22": "Piper Tri-Pacer", "PA23": "Piper Aztec",
    "PA24": "Piper Comanche", "PA30": "Piper Twin Comanche", "PA31": "Piper Navajo", "BE23": "Beechcraft Musketeer",
    "BE24": "Beechcraft Sierra", "BE76": "Beechcraft Duchess", "AA5": "Grumman Tiger", "RV6": "Van's RV-6",
    "RV7": "Van's RV-7", "RV8": "Van's RV-8", "RV10": "Van's RV-10", "RV14": "Van's RV-14",
    "C72R": "Cessna 172RG Cutlass", "C77R": "Cessna 177RG Cardinal", "C82R": "Cessna 182RG Skylane",
    "C82S": "Cessna 182 Skylane", "C82T": "Cessna T182 Turbo Skylane", "P210": "Cessna P210 Centurion",
    "T210": "Cessna T210 Centurion", "C337": "Cessna Skymaster", "C402": "Cessna 402", "C404": "Cessna 404 Titan",
    "C441": "Cessna Conquest II", "C550": "Cessna Citation II", "C551": "Cessna Citation II", "C55B": "Cessna Citation Bravo",
    "C650": "Cessna Citation III", "C25M": "Cessna Citation M2", "P28T": "Piper Arrow (turbo)", "P32R": "Piper Saratoga",
    "P32T": "Piper Turbo Saratoga", "PA27": "Piper Aztec", "PA38": "Piper Tomahawk", "PA12": "Piper Super Cruiser",
    "PA20": "Piper Pacer", "PA25": "Piper Pawnee", "PA31T": "Piper Cheyenne", "PAY2": "Piper Cheyenne II",
    "BE19": "Beechcraft Sport", "BE95": "Beechcraft Travel Air", "BE60": "Beechcraft Duke", "BE10": "Beechcraft King Air 100",
    "BE30": "Beechcraft King Air 300", "B190": "Beechcraft 1900", "BE99": "Beechcraft 99", "PRM1": "Beechcraft Premier",
    "AEST": "Aerostar", "EA50": "Eclipse 500", "RV9": "Van's RV-9", "RV12": "Van's RV-12", "LNC4": "Lancair IV",
    "M20J": "Mooney M20J", "M20K": "Mooney M20K", "M20R": "Mooney Ovation", "DA20": "Diamond DA20",
    "GLAS": "Glasair", "CH7A": "Citabria", "BL8": "Decathlon", "A1": "Aviat Husky", "SR2T": "Cirrus SR22T",
}
CATEGORY_WORDS = {"A1": "Light aircraft", "A2": "Small aircraft", "A3": "Airliner", "A4": "Large airliner",
                  "A5": "Heavy jet", "A6": "High performance", "A7": "Helicopter", "B1": "Glider",
                  "B2": "Balloon", "B4": "Ultralight", "B6": "Drone"}


def nm_between(lat1, lon1, lat2, lon2):
    """Great-circle distance in nautical miles and bearing in degrees from point 1 to point 2."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    dist = 2 * 3440.065 * math.asin(min(1, math.sqrt(a)))
    brg = math.degrees(math.atan2(math.sin(dl) * math.cos(p2),
                                  math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)))
    return dist, (brg + 360) % 360


MILITARY_PREFIXES = {"RCH", "CNV", "PAT", "CGX", "NAVY", "VV", "AIO", "SPAR", "SAM", "EXEC", "ANG", "TOPCT", "DUKE", "REACH"}


def aircraft_kind(callsign, hexid, ac):
    """commercial (airline, cargo, charter, fractional jets), military, or private."""
    cs = (callsign or "").strip().upper()
    try:
        if 0xAE0000 <= int(hexid, 16) <= 0xAFFFFF or (ac.get("dbFlags") or 0) & 1:
            return "military"
    except ValueError:
        pass
    if any(cs.startswith(p) for p in MILITARY_PREFIXES) and not re.fullmatch(r"N\d.*", cs):
        return "military"
    if re.fullmatch(r"[A-Z]{3}\d[0-9A-Z]*", cs):
        return "commercial"
    return "private"


def airline_name(callsign, reg):
    cs = (callsign or "").strip().upper()
    if re.fullmatch(r"[A-Z]{3}\d[0-9A-Z]*", cs) and cs[:3] in AIRLINES:
        return AIRLINES[cs[:3]]
    if cs.startswith("N") and cs == (reg or "").upper():
        return "Private"
    return ""


def fetch_traffic_raw():
    if LOCAL_ADSB_URL:
        try:
            raw = json.loads(http(LOCAL_ADSB_URL, timeout=4))
            return raw.get("aircraft") or raw.get("ac") or [], "RECEIVER"
        except Exception as e:
            print(f"local ADS-B receiver not answering: {e}", flush=True)
    last = None
    for url in TRAFFIC_FEEDS:
        try:
            raw = json.loads(http(url.format(lat=TRAFFIC_LAT, lon=TRAFFIC_LON, nm=TRAFFIC_MAX_NM), timeout=8))
            return raw.get("ac") or raw.get("aircraft") or [], url.split("/")[2].replace("api.", "")
        except Exception as e:
            last = e
    raise RuntimeError(f"no air traffic feed answered: {last}")


def get_traffic():
    """Aircraft within TRAFFIC_MAX_NM of the house, refreshed at most every few seconds."""
    with _traffic_lock:
        now = time.time()
        if _traffic["data"] and now - _traffic["t"] < 4:
            return _traffic["data"]
        try:
            ac, source = fetch_traffic_raw()
            err = None
        except Exception as e:
            ac, source, err = [], None, str(e)
            print(f"air traffic: {e}", flush=True)
            if _traffic["data"] and now - _traffic["t"] < 60:   # ride out a brief outage
                return _traffic["data"]
        planes = []
        for a in ac:
            lat, lon = a.get("lat"), a.get("lon")
            if lat is None or lon is None or (a.get("seen_pos") or 0) > 60:
                continue
            dist, brg = nm_between(TRAFFIC_LAT, TRAFFIC_LON, lat, lon)
            if dist > TRAFFIC_MAX_NM:
                continue
            hexid = (a.get("hex") or "").lower().lstrip("~")
            alt = a.get("alt_baro", a.get("alt_geom"))
            cs = (a.get("flight") or "").strip()
            reg = (a.get("r") or "").strip()
            typ = (a.get("t") or "").strip().upper()
            trail = _trails.setdefault(hexid, [])
            if not trail or trail[-1][1:] != (lat, lon):
                trail.append((now, lat, lon))
            del trail[:-90]
            sq = str(a.get("squawk") or "")
            emerg = a.get("emergency") if a.get("emergency") not in (None, "none") else None
            if sq in ("7500", "7600", "7700"):
                emerg = emerg or {"7500": "hijack", "7600": "nordo", "7700": "general"}[sq]
            planes.append({
                "hex": hexid, "flight": cs, "reg": reg, "type": typ, "kind": aircraft_kind(cs, hexid, a),
                "typeName": (a.get("desc") or "").title() or AIRCRAFT_TYPES.get(typ, ""),
                "airline": a.get("ownOp") or airline_name(cs, reg),
                "cat": CATEGORY_WORDS.get(a.get("category") or "", ""),
                "alt": alt, "gs": a.get("gs"), "trk": a.get("track", a.get("true_heading")),
                "vr": a.get("baro_rate", a.get("geom_rate")), "squawk": sq, "emergency": emerg,
                "lat": lat, "lon": lon, "dist": round(dist, 2), "brg": round(brg),
                "trail": [[round(p[1], 5), round(p[2], 5)] for p in trail],
            })
        for h in [h for h, tr in _trails.items() if now - tr[-1][0] > 180]:   # forget planes gone 3+ min
            del _trails[h]
        for tr in _trails.values():
            while tr and now - tr[0][0] > 600:                               # trails cover the last 10 min
                tr.pop(0)
        planes.sort(key=lambda p: p["dist"])
        data = {"time": now, "source": source, "error": err, "home": [TRAFFIC_LAT, TRAFFIC_LON],
                "maxNm": TRAFFIC_MAX_NM, "aircraft": planes}
        _traffic.update(t=now, data=data)
        return data


def _airport(a):
    if not a:
        return None
    return {"icao": a.get("icao") or "", "iata": a.get("iata") or "",
            "name": a.get("name") or "", "city": a.get("location") or ""}


def _adsbdb_airport(a):
    if not a:
        return None
    return {"icao": a.get("icao_code") or "", "iata": a.get("iata_code") or "",
            "name": a.get("name") or "", "city": a.get("municipality") or ""}


def route_adsbdb(cs):
    """adsbdb.com: free callsign -> route lookup. Returns (route, answered)."""
    try:
        res = json.loads(http(ROUTE_API2.format(cs=urllib.parse.quote(cs)), timeout=8))
    except urllib.error.HTTPError as e:
        if e.code == 404:              # callsign not in the database (common for private flights)
            return None, True
        raise
    resp = res.get("response") if isinstance(res.get("response"), dict) else {}
    fr = resp.get("flightroute") or {}
    if fr.get("origin") and fr.get("destination"):
        return {"from": _adsbdb_airport(fr["origin"]), "to": _adsbdb_airport(fr["destination"]), "via": [],
                "airline": (fr.get("airline") or {}).get("name") or ""}, True
    return None, True


def route_adsblol(cs, lat, lon):
    body = json.dumps({"planes": [{"callsign": cs, "lat": lat or 0, "lng": lon or 0}]}).encode()
    req = urllib.request.Request(ROUTE_API, data=body, headers={"User-Agent": USER_AGENT,
                                                                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read()
    if not raw.strip():
        return None
    res = json.loads(raw)
    r = res[0] if isinstance(res, list) and res else None
    aps = (r or {}).get("_airports") or []
    if r and len(aps) >= 2 and r.get("plausible", 1):
        return {"from": _airport(aps[0]), "to": _airport(aps[-1]), "via": [_airport(x) for x in aps[1:-1]]}
    return None


def get_route(callsign, lat, lon):
    cs = (callsign or "").strip().upper()
    if not cs:
        return None
    hit = _route_cache.get(cs)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    route, answered = None, False
    try:
        route, answered = route_adsbdb(cs)
    except Exception as e:
        print(f"route lookup (adsbdb) for {cs}: {e}", flush=True)
    if not route:
        try:
            route = route_adsblol(cs, lat, lon)
            answered = True
        except Exception as e:
            print(f"route lookup (adsb.lol) for {cs}: {e}", flush=True)
    if answered:                       # remember the answer; after a network error, try again next tap
        _route_cache[cs] = (time.time(), route)
    return route


def photo_planespotters(hexid):
    res = json.loads(http(PHOTO_API.format(hex=hexid), timeout=8))
    p = (res.get("photos") or [None])[0]
    if p:
        src = (p.get("thumbnail_large") or p.get("thumbnail") or {}).get("src")
        if src:
            return {"src": src, "by": p.get("photographer") or "", "site": "Planespotters.net"}
    return None


_adsbdb_cache = {}   # hex -> (time, aircraft record or None)


def adsbdb_aircraft(hexid):
    """Registration database record (type, manufacturer, photo link). Raises on network trouble."""
    hit = _adsbdb_cache.get(hexid)
    if hit and time.time() - hit[0] < 86400:
        return hit[1]
    try:
        res = json.loads(http(PHOTO_API2.format(hex=hexid), timeout=8))
        ac = (res.get("response") or {}).get("aircraft") if isinstance(res.get("response"), dict) else None
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        ac = None
    _adsbdb_cache[hexid] = (time.time(), ac)
    return ac


def photo_adsbdb(hexid):
    ac = adsbdb_aircraft(hexid)
    src = (ac or {}).get("url_photo") or (ac or {}).get("url_photo_thumbnail")
    return {"src": src, "by": "", "site": "airport-data.com"} if src else None


def get_photo(hexid):
    if not hexid:
        return None
    hit = _photo_cache.get(hexid)
    if hit and time.time() - hit[0] < 86400:
        return hit[1]
    photo, answered = None, 0
    for name, fn in (("planespotters", photo_planespotters), ("adsbdb", photo_adsbdb)):
        try:
            photo = fn(hexid)
            answered += 1
        except Exception as e:
            print(f"photo lookup ({name}) for {hexid}: {e}", flush=True)
        if photo:
            break
    if photo or answered == 2:         # after a network error, try again next tap
        _photo_cache[hexid] = (time.time(), photo)
    return photo


# ------------------------------------------------------- stock photo bank ---
# When no photo of the exact aircraft exists, show a typical photo of its model.
# The Pi builds this bank itself in the background: one freely licensed photo per
# model, taken from the model's Wikipedia article (hosted on Wikimedia Commons),
# saved in data/stock with the photographer and license for the credit line.

STOCK_DIR = DATA_DIR / "stock"
WIKI_API = "https://en.wikipedia.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
STOCK_ARTICLES = {
    # airliners and cargo
    "A306": "Airbus A300", "A319": "Airbus A319", "A320": "Airbus A320 family", "A321": "Airbus A321",
    "A20N": "Airbus A320neo family", "A21N": "Airbus A321neo", "A332": "Airbus A330", "A333": "Airbus A330",
    "A339": "Airbus A330neo", "A359": "Airbus A350", "A388": "Airbus A380", "BCS1": "Airbus A220", "BCS3": "Airbus A220",
    "B712": "Boeing 717", "B737": "Boeing 737 Next Generation", "B738": "Boeing 737 Next Generation",
    "B739": "Boeing 737 Next Generation", "B37M": "Boeing 737 MAX", "B38M": "Boeing 737 MAX", "B39M": "Boeing 737 MAX",
    "B752": "Boeing 757", "B753": "Boeing 757", "B762": "Boeing 767", "B763": "Boeing 767", "B764": "Boeing 767",
    "B744": "Boeing 747-400", "B748": "Boeing 747-8", "B772": "Boeing 777", "B77W": "Boeing 777", "B77L": "Boeing 777",
    "B788": "Boeing 787 Dreamliner", "B789": "Boeing 787 Dreamliner", "B78X": "Boeing 787 Dreamliner",
    "MD11": "McDonnell Douglas MD-11", "CRJ2": "Bombardier CRJ100/200", "CRJ7": "Bombardier CRJ700 series",
    "CRJ9": "Bombardier CRJ700 series", "CRJX": "Bombardier CRJ700 series", "E135": "Embraer ERJ family",
    "E145": "Embraer ERJ family", "E170": "Embraer E-Jet family", "E75L": "Embraer E-Jet family",
    "E75S": "Embraer E-Jet family", "E190": "Embraer E-Jet family", "E195": "Embraer E-Jet family",
    "E290": "Embraer E-Jet E2 family", "DH8D": "De Havilland Canada Dash 8", "AT76": "ATR 72", "AT75": "ATR 72",
    # small planes
    "C150": "Cessna 150", "C152": "Cessna 152", "C172": "Cessna 172", "C177": "Cessna 177 Cardinal",
    "C180": "Cessna 180 Skywagon", "C182": "Cessna 182 Skylane", "C185": "Cessna 185 Skywagon",
    "C206": "Cessna 206", "T206": "Cessna 206", "C208": "Cessna 208 Caravan", "C210": "Cessna 210 Centurion",
    "C310": "Cessna 310", "C340": "Cessna 340", "C414": "Cessna 414", "C421": "Cessna 421", "COL4": "Cessna 400",
    "PA18": "Piper PA-18 Super Cub", "J3": "Piper J-3 Cub", "PA22": "Piper PA-22 Tri-Pacer", "PA23": "Piper PA-23",
    "PA24": "Piper PA-24 Comanche", "PA28": "Piper PA-28 Cherokee", "P28A": "Piper PA-28 Cherokee",
    "P28B": "Piper PA-28 Cherokee", "P28R": "Piper PA-28R Cherokee Arrow", "PA30": "Piper PA-30 Twin Comanche",
    "PA31": "Piper PA-31 Navajo", "PA32": "Piper PA-32", "PA34": "Piper PA-34 Seneca", "PA44": "Piper PA-44 Seminole",
    "PA46": "Piper PA-46", "P46T": "Piper PA-46", "SR20": "Cirrus SR20", "SR22": "Cirrus SR22", "S22T": "Cirrus SR22",
    "SF50": "Cirrus Vision SF50", "BE23": "Beechcraft Musketeer", "BE24": "Beechcraft Musketeer",
    "BE33": "Beechcraft Bonanza", "BE35": "Beechcraft Bonanza", "BE36": "Beechcraft Bonanza",
    "BE55": "Beechcraft Baron", "BE58": "Beechcraft Baron", "BE76": "Beechcraft Duchess",
    "BE9L": "Beechcraft King Air", "BE20": "Beechcraft Super King Air", "B350": "Beechcraft Super King Air",
    "M20P": "Mooney M20", "M20T": "Mooney M20", "DA40": "Diamond DA40 Diamond Star", "DA42": "Diamond DA42 Twin Star",
    "DA62": "Diamond DA62", "AA5": "Grumman American AA-5", "RV6": "Van's Aircraft RV-6", "RV7": "Van's Aircraft RV-7",
    "RV8": "Van's Aircraft RV-8", "RV10": "Van's Aircraft RV-10", "RV14": "Van's Aircraft RV-14",
    "TBM7": "Daher TBM", "TBM8": "Daher TBM", "TBM9": "Daher TBM", "PC12": "Pilatus PC-12",
    # business jets
    "PC24": "Pilatus PC-24", "C510": "Cessna Citation Mustang", "C525": "Cessna CitationJet/M2",
    "C25A": "Cessna CitationJet/M2", "C25B": "Cessna CitationJet/M2", "C25C": "Cessna CitationJet/M2",
    "C560": "Cessna Citation V", "C56X": "Cessna Citation Excel", "C680": "Cessna Citation Sovereign",
    "C68A": "Cessna Citation Latitude", "C700": "Cessna Citation Longitude", "C750": "Cessna Citation X",
    "E50P": "Embraer Phenom 100", "E55P": "Embraer Phenom 300", "E545": "Embraer EMB-550",
    "E550": "Embraer EMB-550", "CL30": "Bombardier Challenger 300",
    "CL35": "Bombardier Challenger 300", "CL60": "Bombardier Challenger 600 series",
    "GLEX": "Bombardier Global Express", "GL5T": "Bombardier Global Express", "GL7T": "Bombardier Global 7500",
    "LJ35": "Learjet 35", "LJ45": "Learjet 45", "LJ60": "Learjet 60", "LJ75": "Learjet 70/75",
    "GLF4": "Gulfstream IV", "GLF5": "Gulfstream V", "GLF6": "Gulfstream G650", "G280": "Gulfstream G280",
    "FA50": "Dassault Falcon 50", "FA7X": "Dassault Falcon 7X", "F900": "Dassault Falcon 900",
    "F2TH": "Dassault Falcon 2000", "HDJT": "Honda HA-420 HondaJet", "H25B": "Hawker 800", "BE40": "Hawker 400",
    # helicopters
    "EC30": "Eurocopter EC130", "EC35": "Eurocopter EC135", "EC45": "Eurocopter EC145",
    "AS50": "Eurocopter AS350 Écureuil", "B06": "Bell 206", "B407": "Bell 407", "B429": "Bell 429 GlobalRanger",
    "R22": "Robinson R22", "R44": "Robinson R44", "R66": "Robinson R66", "S76": "Sikorsky S-76",
    "H60": "Sikorsky UH-60 Black Hawk", "A139": "AgustaWestland AW139",
    # military
    "C130": "Lockheed C-130 Hercules", "C30J": "Lockheed Martin C-130J Super Hercules",
    "C17": "Boeing C-17 Globemaster III", "C5M": "Lockheed C-5 Galaxy", "K35R": "Boeing KC-135 Stratotanker",
    "KC46": "Boeing KC-46 Pegasus", "F16": "General Dynamics F-16 Fighting Falcon",
    "F18S": "Boeing F/A-18E/F Super Hornet", "F35": "Lockheed Martin F-35 Lightning II", "T38": "Northrop T-38 Talon",
    "T6": "Beechcraft T-6 Texan II", "B52": "Boeing B-52 Stratofortress",
    # more small planes and jets (ICAO codes that share a photo with a family above)
    "C72R": "Cessna 172", "C77R": "Cessna 177 Cardinal", "C82R": "Cessna 182 Skylane", "C82S": "Cessna 182 Skylane",
    "C82T": "Cessna 182 Skylane", "P210": "Cessna 210 Centurion", "T210": "Cessna 210 Centurion",
    "C337": "Cessna Skymaster", "C402": "Cessna 402", "C404": "Cessna 404 Titan", "C441": "Cessna 441 Conquest II",
    "C550": "Cessna Citation II", "C551": "Cessna Citation II", "C55B": "Cessna Citation II", "C650": "Cessna Citation III",
    "C25M": "Cessna CitationJet/M2", "P28T": "Piper PA-28 Cherokee", "P32R": "Piper PA-32R", "P32T": "Piper PA-32R",
    "PA27": "Piper PA-23", "PA38": "Piper PA-38 Tomahawk", "PA12": "Piper PA-12 Super Cruiser", "PA20": "Piper PA-20 Pacer",
    "PA25": "Piper PA-25 Pawnee", "PA31T": "Piper PA-31T Cheyenne", "PAY2": "Piper PA-31T Cheyenne",
    "BE19": "Beechcraft Musketeer", "BE95": "Beechcraft Travel Air", "BE60": "Beechcraft Duke",
    "BE10": "Beechcraft King Air", "BE30": "Beechcraft Super King Air", "B190": "Beechcraft 1900",
    "BE99": "Beechcraft Model 99", "PRM1": "Beechcraft Premier I", "AEST": "Ted Smith Aerostar", "EA50": "Eclipse 500",
    "RV9": "Van's Aircraft RV-9", "RV12": "Van's Aircraft RV-12", "LNC4": "Lancair IV", "M20J": "Mooney M20",
    "M20K": "Mooney M20", "M20R": "Mooney M20", "DA20": "Diamond DA20", "GLAS": "Glasair", "CH7A": "American Champion Citabria",
    "BL8": "American Champion Decathlon", "A1": "Aviat Husky", "SR2T": "Cirrus SR22",
}

_stock_lock = threading.Lock()


def _strip_html(t):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", t or "")).strip()


def _stock_name(title):
    return re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")


def fetch_stock(title):
    """Download the lead photo of a Wikipedia article plus its credit. Returns the saved record or None."""
    q = urllib.parse.urlencode({"action": "query", "format": "json", "redirects": 1, "prop": "pageimages",
                                "piprop": "thumbnail|name", "pithumbsize": 800, "titles": title})
    pages = json.loads(http(f"{WIKI_API}?{q}", timeout=10)).get("query", {}).get("pages", {})
    page = next(iter(pages.values()), {})
    thumb, fname = (page.get("thumbnail") or {}).get("source"), page.get("pageimage")
    if not thumb or not fname:
        return None
    # credit from Wikimedia Commons; files that exist only on Wikipedia are not freely licensed, so skip those
    q = urllib.parse.urlencode({"action": "query", "format": "json", "prop": "imageinfo",
                                "iiprop": "extmetadata", "titles": "File:" + fname})
    pages = json.loads(http(f"{COMMONS_API}?{q}", timeout=10)).get("query", {}).get("pages", {})
    info = (next(iter(pages.values()), {}).get("imageinfo") or [{}])[0].get("extmetadata") or {}
    lic = _strip_html((info.get("LicenseShortName") or {}).get("value"))
    if not lic or re.search(r"fair use|non-free", lic, re.I):
        return None
    artist = _strip_html((info.get("Artist") or {}).get("value"))[:80]
    img = http(thumb, timeout=20)
    ext = ".png" if img[:4] == b"\x89PNG" else ".jpg"
    name = _stock_name(title)
    STOCK_DIR.mkdir(exist_ok=True)
    (STOCK_DIR / (name + ext)).write_bytes(img)
    rec = {"file": name + ext, "by": artist, "license": lic, "title": title}
    (STOCK_DIR / (name + ".json")).write_text(json.dumps(rec))
    return rec


def stock_record(title, fetch=True):
    name = _stock_name(title)
    meta, fail = STOCK_DIR / (name + ".json"), STOCK_DIR / (name + ".none")
    if meta.exists():
        return json.loads(meta.read_text())
    if not fetch or (fail.exists() and time.time() - fail.stat().st_mtime < 7 * 86400):
        return None
    with _stock_lock:
        if meta.exists():
            return json.loads(meta.read_text())
        try:
            rec = fetch_stock(title)
        except Exception as e:
            print(f"stock photo for {title}: {e}", flush=True)
            return None              # network trouble: try again later
        if not rec:
            STOCK_DIR.mkdir(exist_ok=True)
            fail.write_text("no free photo")
        return rec


STOCK_BY_CATEGORY = {   # when the model is unknown, a typical photo of its size class
    "Light aircraft": ("Cessna 172", "light aircraft"), "Small aircraft": ("Cessna Citation Excel", "business jet"),
    "Airliner": ("Boeing 737 Next Generation", "airliner"), "Large airliner": ("Boeing 757", "airliner"),
    "Heavy jet": ("Boeing 777", "wide-body jet"), "Helicopter": ("Bell 407", "helicopter"),
}


def stock_photo(typ, cat=""):
    typ = (typ or "").upper()
    title, label = STOCK_ARTICLES.get(typ), typ
    if not title and cat in STOCK_BY_CATEGORY:
        title, label = STOCK_BY_CATEGORY[cat]
    rec = stock_record(title) if title else None
    if not rec:
        return None
    return {"src": "/stock/" + rec["file"], "by": rec["by"], "site": "Wikimedia Commons",
            "license": rec["license"], "stock": True, "label": label}


def stock_prefetch_loop():
    """Fill the bank quietly in the background, one model every few seconds."""
    time.sleep(60)
    for title in sorted(set(STOCK_ARTICLES.values())):
        if not (STOCK_DIR / (_stock_name(title) + ".json")).exists():
            stock_record(title)
            time.sleep(3)


def get_aircraft_details(hexid, callsign, lat, lon, typ="", cat=""):
    info = {}
    try:   # registration record fills in a model the plane didn't broadcast
        ac = adsbdb_aircraft(hexid) or {}
        info = {"type": (ac.get("icao_type") or "").upper(),
                "typeName": " ".join(x for x in (ac.get("manufacturer"), ac.get("type")) if x).strip()}
    except Exception as e:
        print(f"aircraft record for {hexid}: {e}", flush=True)
    typ = typ or info.get("type", "")
    if typ and not info.get("typeName"):
        info["typeName"] = AIRCRAFT_TYPES.get(typ, "")
    photo = get_photo(hexid) or stock_photo(typ, cat)
    return {"hex": hexid, "route": get_route(callsign, lat, lon), "photo": photo, "info": info}


def update_once():
    """Check the site. Charts are only re-downloaded when a new reading comes out."""
    global _status
    checked = datetime.now().isoformat(timespec="seconds")
    with _lock:
        old = dict(_status)
    try:
        week_html = get_period_page("week")
        reading = parse_page(week_html)
        new_reading = reading["reading_time"] != old.get("reading_time")
        charts_missing = any(not chart_file(r).exists() for r in RANGES)
        version = old.get("chart_version")
        if new_reading or charts_missing:
            for rng in RANGES:
                try:
                    html = week_html if rng == "week" else get_period_page(rng)
                    src = parse_page(html)["chart_src"]
                    if src:
                        save_chart(rng, src)
                except Exception as e:
                    print(f"[{checked}] {rng} chart failed: {e}", flush=True)
            version = str(int(time.time()))
        reading.pop("chart_src", None)
        new = dict(reading, full_pond_ft=FULL_POND_FT, last_checked=checked,
                   last_success=checked, chart_version=version, error=None)
        for k in ("water_temp_f", "water_temp_delta", "water_temp_time"):
            if k in old:
                new[k] = old[k]   # keep the last temperature if sml.today can't be reached
        print(f"[{checked}] {new['level_ft']} ft, {new['direction']} "
              f"{new['rate_ft_per_hr']} ft/hr (effective {new['reading_time']})"
              f"{'  charts updated' if version != old.get('chart_version') else ''}", flush=True)
    except Exception as e:
        print(f"[{checked}] update failed: {e}", flush=True)
        new = dict(old, last_checked=checked, error=str(e), full_pond_ft=FULL_POND_FT)
    try:
        new.update(get_water_temp())
    except Exception as e:
        print(f"[{checked}] water temperature failed: {e}", flush=True)
    try:
        new["aviation"] = get_aviation()
    except Exception as e:
        print(f"[{checked}] METAR failed: {e}", flush=True)
        if "aviation" in old:
            new["aviation"] = old["aviation"]
    try:
        new["weather"] = get_weather()
    except Exception as e:
        print(f"[{checked}] weather failed: {e}", flush=True)
        if "weather" in old:
            new["weather"] = old["weather"]
    with _lock:
        _status = new
    try:
        STATUS_FILE.write_text(json.dumps(new, indent=2))
    except OSError:
        pass


def updater_loop():
    while True:
        update_once()
        time.sleep(CHECK_EVERY_MIN * 60)


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Smith Mountain Lake</title>

<style>
  :root { --bg:#0b1d2e; --card:#12304a; --text:#f2f6fa; --muted:#9db3c7;
          --up:#5cd18a; --down:#ff8a65; --flat:#ffd166; --accent:#3d8bd9; }
  * { box-sizing:border-box; margin:0; padding:0; }
  html,body { height:100%; background:var(--bg); color:var(--text);
              font-family:"Helvetica Neue",Arial,sans-serif; overflow:hidden; cursor:none;
              -webkit-user-select:none; user-select:none; touch-action:none; }
  button { font:inherit; border:none; cursor:none; -webkit-tap-highlight-color:transparent; }
  .screen { position:absolute; inset:0; display:none; flex-direction:column;
            align-items:center; justify-content:center; padding:3vh 8vw 7vh; }
  .screen.show { display:flex; }

  /* ---- level screen ---- */
  #s-info { text-align:center; }
  .title { font-size:3.4vh; letter-spacing:.25em; text-transform:uppercase; color:var(--muted); }
  .level { font-size:24vh; font-weight:700; line-height:1; margin:1vh 0 .5vh; white-space:nowrap; }
  .level small { font-size:7vh; font-weight:400; color:var(--muted); margin-left:.6vw; }
  .trend { font-size:6.3vh; font-weight:600; display:flex; align-items:center; justify-content:center;
           gap:1.2vw; margin:1vh 0 4vh; }
  .trend .rate { font-weight:400; color:var(--text); white-space:nowrap; }
  .trend.rising { color:var(--up); } .trend.falling { color:var(--down); } .trend.steady { color:var(--flat); }
  .row { display:flex; gap:2vw; width:100%; }
  .box { background:var(--card); border-radius:1.6vh; padding:2.2vh 1.6vw; flex:1; }
  .box .lbl { font-size:2.5vh; text-transform:uppercase; letter-spacing:.12em; color:var(--muted); }
  .box .val { font-size:5.6vh; font-weight:600; margin-top:.6vh; white-space:nowrap; }
  .box .sub { font-size:2.9vh; color:var(--muted); margin-top:.4vh; white-space:nowrap; }

  /* ---- chart screens ---- */
  .chartscreen { gap:1.2vh; padding:2vh 8vw 6vh; }
  .chartscreen .ctitle { flex:0 0 auto; font-size:3vh; letter-spacing:.2em; text-transform:uppercase; color:var(--muted); }
  .chart { flex:1 1 auto; min-height:0; width:100%; display:flex; align-items:center; justify-content:center; }
  .chart img { height:100%; width:auto; max-width:100%; object-fit:contain; display:block;
              background:#fff; border-radius:1.2vh; }

  /* ---- weather screen (screen 5) ---- */
  #s-weather { padding:1.6vh 7vw 6.2vh; display:none; background:#000; }
  #s-weather.show { display:grid; }
  #s-weather { grid-template-columns:1fr 1fr 1fr; grid-template-rows:1fr 1fr; gap:1.2vh .9vw;
                align-items:stretch; justify-items:stretch; }
  .wp { border:.25vh solid #7fb2e5; border-radius:.6vh; padding:.9vh .8vw; position:relative;
        display:flex; flex-direction:column; justify-content:space-between; min-width:0; min-height:0; }
  .wp h3 { font-size:2.3vh; font-weight:700; text-align:center; color:#fff; margin-bottom:.4vh; }
  .wl { font-size:2.05vh; font-weight:700; color:#fff; }
  .wv { font-size:3.5vh; color:#d6e6ff; }
  .ws { font-size:1.9vh; color:#d6e6ff; }
  .blue { color:#4ea4ff !important; } .red { color:#ff6f6f !important; } .orange { color:#ffb24a !important; }
  .green { color:#6bf08f !important; } .yellowgreen { color:#c8f04a !important; }
  .cols { display:flex; justify-content:space-around; align-items:flex-start; text-align:center; }
  .cols > div { flex:1; }
  /* forecast */
  .fc-top { display:flex; gap:.6vw; }
  .fc-top .icon { width:10vh; height:10vh; flex:0 0 auto; }
  .fc-cond { display:flex; flex-direction:column; flex:1.1; }
  .fc-cond .row2 { display:flex; align-items:center; gap:.6vw; margin-top:.6vh; }
  .fc-cond .txt { font-size:2.3vh; color:#d6e6ff; line-height:1.3; }
  .fc-wind { flex:1; text-align:center; }
  .fc-bottom { display:flex; text-align:center; }
  .fc-bottom > div { flex:1; }
  .fc-lh { font-size:2.1vh; font-weight:700; margin-top:.3vh; }
  .fc-for { position:absolute; right:.8vw; bottom:.6vh; font-size:1.7vh; color:#d6e6ff; }
  /* temperature */
  .bigtemp { font-size:13vh; line-height:1; text-align:center; color:#6bf08f; }
  .tbar { display:flex; align-items:center; gap:.6vw; font-size:1.9vh; margin:0 .4vw; }
  .tbar .track { flex:1; height:1.1vh; border-radius:.6vh; position:relative;
                 background:linear-gradient(90deg,#4ea4ff,#7ff0ff 35%,#fff59a 65%,#ff8f5e); }
  .tbar .dot { position:absolute; top:50%; width:1.4vh; height:1.4vh; border-radius:50%; background:#fff;
               border:.25vh solid #333; transform:translate(-50%,-50%); }
  .trow { display:flex; text-align:center; }
  .trow > div { flex:1; }
  .trow .wv { font-size:3.3vh; }
  #t-hr { font-size:2.7vh; white-space:nowrap; align-self:center; }
  .trow { align-items:center; }
  /* wind */
  .wind-wrap { flex:1; position:relative; min-height:0; }
  .wind-wrap svg { position:absolute; inset:0; width:100%; height:100%; }
  .wind-corner { position:absolute; font-size:1.9vh; text-align:center; line-height:1.25; }
  .wind-side { position:absolute; top:50%; transform:translateY(-50%); text-align:center; font-size:3.4vh; color:#d6e6ff; line-height:1.15; }
  /* solar */
  .uvbadge { display:inline-block; font-size:1.9vh; font-weight:700; color:#000; padding:.2vh .5vw; border-radius:.4vh; vertical-align:middle; margin-left:.3vw; }
  .sunbar { position:relative; height:1.2vh; margin:1.6vh .3vw .8vh; border-radius:.3vh;
            background:linear-gradient(90deg,#3a5f9a 0 6%,#4ea4ff 6% 94%,#3a5f9a 94%); }
  .sunbar .sun { position:absolute; top:50%; transform:translate(-50%,-50%); font-size:3vh; color:#ffd23a; line-height:1; }
  /* rain */
  .rain-wrap { display:flex; flex:1; min-height:0; }
  .rain-grid { flex:1; display:grid; grid-template-columns:1fr 1fr; grid-template-rows:1fr 1fr; text-align:center; align-items:center; }
  .rain-tube { width:5.5vw; position:relative; }
  .rain-tube svg { position:absolute; inset:0; width:100%; height:100%; }
  .rain-foot { display:flex; justify-content:space-between; font-size:1.9vh; color:#d6e6ff; padding:0 .6vw; }
  .rainbox { display:flex; flex-direction:column; min-height:0; }
  .rainbox .wp { flex:0 0 72%; }
  .clock { flex:1; display:flex; flex-direction:column; align-items:center; justify-content:center;
           font-size:3.1vh; color:#fff; line-height:1.25; }
  /* barometer */
  .baro-wrap { flex:1; position:relative; min-height:0; margin-top:.6vh; }
  .baro-wrap svg { position:absolute; inset:0; width:100%; height:100%; }
  .src { position:absolute; top:-1.15vh; right:.8vw; font-size:1.35vh; font-weight:700; letter-spacing:.06em;
         text-transform:uppercase; padding:.15vh .5vw; border-radius:.5vh; background:#000; line-height:1.4; }
  .src.station { background:#1f7a3f; color:#eafff0; border:.15vh solid #1f7a3f; }
  .src.model { border:.15vh solid #c9922e; color:#ffc76b; }
  .lightning { font-size:2.1vh; color:#ffd23a; margin-top:.6vh; }
  .dot { display:inline-block; width:1.3vh; height:1.3vh; border-radius:50%; margin-right:.5vw; vertical-align:middle; }
  .dot.ok { background:#3fd46b; box-shadow:0 0 .8vh #3fd46b; } .dot.warn { background:#ffb24a; } .dot.info { background:#7fb2e5; }
  .wfoot { position:fixed; bottom:1.4vh; font-size:2vh; color:#d6e6ff; }
  .wfoot.left { left:7vw; } .wfoot.right { right:7vw; }
  .wfoot span { border:.2vh solid #2f5f8f; background:#0b2340; border-radius:.6vh; padding:.4vh 1vw; }

  /* ---- air traffic screen (screen 8) ---- */
  #s-traffic { padding:0; background:#04070b; overflow:hidden; }
  #t-map { position:absolute; left:6.5vw; right:33vw; top:0; bottom:0; overflow:hidden; background:#0a1016; }
  #t-map .layer { position:absolute; inset:0; }
  #t-map .layer img { position:absolute; user-select:none; -webkit-user-drag:none; pointer-events:none; }
  #t-base { filter:brightness(.5) saturate(.75) contrast(1.05); }
  #t-wx { opacity:.55; display:none; }
  #t-wx.on { display:block; }
  #t-svg { position:absolute; inset:0; width:100%; height:100%; }
  #t-svg text { font-family:inherit; paint-order:stroke; stroke:#000; stroke-width:.45vh; stroke-linejoin:round; }
  #t-svg .ring { fill:none; stroke:#7fd4ff; stroke-opacity:.45; stroke-width:2; }
  #t-svg .ringlbl { fill:#9fdcff; font-size:1.9vh; }
  #t-svg .tick { fill:#cfe9ff; font-size:2.2vh; font-weight:700; }
  #t-svg .ac { cursor:pointer; }
  #t-svg .lbl1 { fill:#fff; font-size:2.3vh; font-weight:700; }
  #t-svg .lbl2 { font-size:2vh; font-weight:600; }
  #t-svg .apt { fill:#8fe3ff; font-size:1.9vh; font-weight:700; }
  #t-svg .home { fill:#ff3b30; stroke:#fff; stroke-width:3; }
  #t-svg .homelbl { fill:#fff; font-size:2.4vh; font-weight:800; }
  #t-svg .sel-ring { fill:none; stroke:#fff; stroke-width:3; animation:selpulse 1.4s infinite; }
  @keyframes selpulse { 0%,100% { stroke-opacity:1; } 50% { stroke-opacity:.25; } }
  #t-svg .emerg path { animation:emflash .8s steps(2) infinite; }
  #t-svg .rotor { animation:rotorspin .45s linear infinite; }
  @keyframes rotorspin { to { transform:rotate(360deg); } }
  @keyframes emflash { 50% { fill:#fff; } }
  .tbox { position:absolute; background:rgba(8,14,22,.84); border:.2vh solid #2f5f8f; border-radius:1vh; color:#e8f0f8; }
  #t-head { left:1.2vw; top:1.6vh; padding:1vh 1.1vw; }
  #t-head .t1 { font-size:2.2vh; letter-spacing:.25em; color:#8fd0ff; font-weight:700; }
  #t-head .t2 { font-size:3.6vh; font-weight:700; margin-top:.3vh; }
  #t-head .t3 { font-size:1.9vh; color:#9fb3c8; margin-top:.3vh; }
  #t-range { left:1.2vw; bottom:2vh; display:flex; overflow:hidden; }
  #t-range button { min-width:7.4vh; height:6.6vh; padding:0 1vh; font-size:2.6vh; font-weight:700; background:transparent; color:#e8f0f8; }
  #t-range button + button { border-left:.2vh solid #2f5f8f; }
  #t-range button.on { background:#2f6fb0; color:#fff; }
  #t-range button.wx.on { background:#2e8b57; }
  #t-legend { right:1.2vw; top:1.6vh; padding:.8vh 1vw; font-size:1.7vh; }
  #t-legend .bar { width:22vh; height:1.3vh; border-radius:.6vh; margin:.6vh 0 .3vh;
    background:linear-gradient(90deg,#ff7a1a 0%,#ffd400 12%,#5fe05f 28%,#26d7e8 50%,#3b7bff 75%,#d45cff 100%); }
  #t-legend .ends { display:flex; justify-content:space-between; color:#9fb3c8; }
  #t-alert { left:1.2vw; top:14.8vh; padding:.8vh 1.1vw; font-size:2.4vh; font-weight:700; display:none; white-space:nowrap; }
  #t-alert.over { display:block; border-color:#ffd400; color:#ffe680; }
  #t-alert.emerg { display:block; background:#b3001b; border-color:#fff; color:#fff; animation:emflash2 1s steps(2) infinite; }
  @keyframes emflash2 { 50% { background:#5a000d; } }
  #t-msg { position:absolute; left:50%; top:50%; transform:translate(-50%,-50%); padding:1.5vh 2vw; font-size:2.8vh; display:none; }
  #t-attr { position:absolute; left:7vw; bottom:.4vh; font-size:1.4vh; color:#8a9bb0; }

  #t-panel { position:absolute; left:68vw; right:7.2vw; top:2vh; bottom:6.5vh; display:flex; flex-direction:column;
    background:#0b131c; border:.2vh solid #2f5f8f; border-radius:1.2vh; overflow:hidden; color:#e8f0f8; }
  .tseg { display:flex; margin:1.2vh .7vw; border:.2vh solid #2f5f8f; border-radius:1vh; overflow:hidden; flex:none; }
  .tseg button { flex:1 1 auto; padding:1.1vh .15vw .9vh; background:transparent; color:#8fd0ff; font-size:1.45vh; font-weight:700; letter-spacing:0; line-height:1.1; }
  .tseg button + button { border-left:.2vh solid #2f5f8f; }
  .tseg button small { display:block; font-size:1.6vh; font-weight:500; color:#9fb3c8; letter-spacing:0; margin-top:.2vh; }
  .tseg button.on { background:#2f6fb0; color:#fff; }
  .tseg button.on small { color:#dceaff; }
  #t-rows { border-top:.2vh solid #23405f; }
  .trow2 { display:grid; grid-template-columns:.7vh minmax(0,1fr) auto; column-gap:1vw; align-items:center;
    padding:1.15vh 1.2vw 1.15vh 0; border-bottom:.15vh solid #16283a; cursor:pointer; }
  .trow2:active, .trow2.sel { background:#16324f; }
  .trow2 .bar { align-self:stretch; border-radius:0 .4vh .4vh 0; }
  .trow2 .c1 { font-size:2.8vh; font-weight:700; line-height:1.1; }
  .trow2 .c1 small { font-size:1.9vh; font-weight:500; color:#9fb3c8; margin-left:.6vw; }
  .trow2 .c2 { font-size:1.9vh; color:#9fb3c8; margin-top:.2vh; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .trow2 .r1 { font-size:2.6vh; font-weight:700; text-align:right; white-space:nowrap; }
  .trow2 .r2 { font-size:1.9vh; color:#9fb3c8; text-align:right; margin-top:.2vh; white-space:nowrap; }
  .trow2.em { background:#4d0010; }
  #t-more { padding:1.2vh 1.2vw; font-size:1.9vh; color:#9fb3c8; }
  #t-empty { padding:4vh 1.2vw; font-size:2.4vh; color:#9fb3c8; text-align:center; }

  #t-detail { display:none; flex-direction:column; height:100%; }
  #t-panel.detail #t-list { display:none; }
  #t-panel.detail #t-detail { display:flex; }
  .dphoto { position:relative; width:100%; aspect-ratio:16/10; background:#111c27; flex:none; overflow:hidden; }
  .dphoto img { width:100%; height:100%; object-fit:cover; display:block; }
  .dphoto .none { position:absolute; inset:0; display:flex; flex-direction:column; align-items:center; justify-content:center; color:#56708a; font-size:2vh; gap:1vh; }
  .dphoto.bad img, .dphoto.bad .credit { display:none; }
  .typical { flex:none; padding:.6vh .9vw; font-size:1.7vh; font-weight:700; color:#ffd84a; background:#2a2410;
    border-bottom:.15vh solid rgba(255,216,74,.35); text-align:center; }
  .dphoto.bad::after { content:'Photo could not load'; position:absolute; inset:0; display:flex; align-items:center; justify-content:center; color:#56708a; font-size:2vh; }
  .dphoto .credit { position:absolute; left:0; right:0; bottom:0; padding:.4vh .7vw; font-size:1.4vh; color:#dde; background:linear-gradient(transparent,rgba(0,0,0,.75)); }
  .dclose { position:absolute; right:.8vw; top:1vh; width:6vh; height:6vh; border-radius:50%; background:rgba(0,0,0,.65);
    color:#fff; font-size:3.6vh; line-height:6vh; text-align:center; border:.2vh solid rgba(255,255,255,.5); }
  .dbody { padding:1.2vh 1.2vw 0; display:flex; flex-direction:column; gap:1vh; min-height:0; }
  .dtitle { display:flex; align-items:baseline; gap:.8vw; flex-wrap:wrap; }
  .dtitle b { font-size:4.6vh; line-height:1; }
  .dtitle .reg { font-size:2vh; padding:.2vh .6vw; border:.15vh solid #56708a; border-radius:.5vh; color:#cfe0f0; }
  .dsub { font-size:2.1vh; color:#9fb3c8; margin-top:-.3vh; }
  .droute { display:grid; grid-template-columns:1fr auto 1fr; align-items:center; background:#111c27; border-radius:.8vh; padding:1vh .8vw; }
  .droute .ap b { display:block; font-size:3.6vh; line-height:1; }
  .droute .ap span { display:block; font-size:1.6vh; color:#9fb3c8; margin-top:.4vh; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .droute .ap.to { text-align:right; }
  .droute .arrow { font-size:3.4vh; color:#8fd0ff; padding:0 .8vw; }
  .droute.none { display:block; font-size:2vh; color:#7f93a8; text-align:center; }
  .dgrid { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:.8vh .8vw; }
  .dgrid div { background:#111c27; border-radius:.8vh; padding:.7vh .7vw; }
  .dgrid small { display:block; font-size:1.55vh; letter-spacing:.12em; color:#8fa6bd; }
  .dgrid b { display:block; font-size:2.8vh; margin-top:.2vh; white-space:nowrap; }
  .dgrid b i { font-style:normal; font-size:1.9vh; color:#9fb3c8; font-weight:500; margin-left:.3vw; }
  .dgone { font-size:2vh; color:#ffb347; text-align:center; }
  /* ---- radar screen (screen 6) ---- */
  #s-radar { padding:0; background:#e8ecef; overflow:hidden; }
  #radar-map { position:absolute; inset:0; overflow:hidden; }
  #radar-map .layer { position:absolute; inset:0; }
  #radar-map .layer img { position:absolute; user-select:none; -webkit-user-drag:none; pointer-events:none; }
  #radar-map .frame { opacity:0; transition:opacity .25s; }
  #radar-map .frame.on { opacity:.72; }
  .rmark { position:absolute; left:50%; top:50%; transform:translate(-50%,-50%); width:2.2vh; height:2.2vh;
           border-radius:50%; background:#ff4d4d; border:.4vh solid #fff; box-shadow:0 0 1.2vh rgba(0,0,0,.8); }
  .rmark-label { position:absolute; left:calc(50% + 2vh); top:50%; transform:translateY(-50%); font-size:2.6vh; font-weight:700;
                 color:#fff; text-shadow:0 0 .6vh #000, 0 0 .6vh #000; }
  .rbox { position:absolute; background:rgba(8,14,22,.82); border:.2vh solid #2f5f8f; border-radius:1vh; color:#e8f0f8; }
  #r-info { left:8vw; top:2.5vh; padding:1.4vh 1.4vw; }
  #r-info .t1 { font-size:2.4vh; font-weight:700; letter-spacing:.06em; }
  #r-info .t2 { font-size:4.4vh; font-weight:700; margin-top:.4vh; }
  #r-info .t3 { font-size:2vh; color:#9db3c7; margin-top:.2vh; }
  .rprog { display:flex; gap:.4vw; margin-top:1vh; }
  .rprog span { width:2.2vw; height:.8vh; border-radius:.4vh; background:#2d4f6e; }
  .rprog span.on { background:#e8f0f8; }
  #r-legend { right:8vw; top:2.5vh; padding:1.2vh 1.2vw; width:22vw; font-size:2vh; }
  #r-legend .ramp { height:1.6vh; border-radius:.4vh; margin:.8vh 0 .4vh;
     background:linear-gradient(90deg,#04e9e7,#019ff4,#0300f4,#02fd02,#01c501,#008e00,#fdf802,#e5bc00,#fd9500,#fd0000,#d40000,#bc0000,#f800fd,#9854c6); }
  #r-legend .ends { display:flex; justify-content:space-between; color:#9db3c7; }
  #r-zoom { right:8vw; bottom:7vh; display:flex; flex-direction:column; overflow:hidden; }
  #r-zoom button { width:7vh; height:7vh; font-size:5vh; line-height:1; background:transparent; color:#e8f0f8; }
  #r-zoom button + button { border-top:.2vh solid #2f5f8f; }
  #r-attr { position:absolute; left:8vw; bottom:1vh; font-size:1.5vh; color:#e8f0f8; background:rgba(8,14,22,.7); padding:.3vh .6vw; border-radius:.6vh; }
  #r-msg { position:absolute; left:50%; top:62%; transform:translateX(-50%); font-size:2.4vh; color:#e8f0f8;
           background:rgba(8,14,22,.82); padding:1vh 1.4vw; border-radius:1vh; display:none; }

  /* ---- METAR / TAF screen (screen 7): retro LCD look ---- */
  /* VT323 pixel font, built in (SIL Open Font License 1.1, (c) 2011 The VT323 Project Authors) */
  @font-face { font-family:'VT323'; font-style:normal; font-weight:400; font-display:block;
               src:url(data:font/woff2;base64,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) format('woff2'); }
  #s-metar { padding:2.6vh 8vw 6.5vh; background:#000; justify-content:flex-start; align-items:stretch; gap:1.6vh;
             font-family:'VT323','DejaVu Sans Mono','Courier New',monospace; color:#f2f2f2; }
  #s-metar::after { content:''; position:absolute; inset:0; pointer-events:none;
                    background:repeating-linear-gradient(0deg, rgba(0,0,0,.18) 0 2px, transparent 2px 4px); }
  .lcd { background:#050505; border:.3vh solid #2a2a2a; border-radius:.8vh; padding:1.4vh 1.6vw; }
  .mbanner { display:grid; grid-template-columns:1.25fr 1fr 1fr 1.25fr; gap:.8vw; }
  .mtile { display:flex; flex-direction:column; align-items:center; justify-content:center; border-radius:.5vh;
           border:.3vh solid #000; outline:.2vh solid #3a3a3a; line-height:.9; }
  .mtile.id { background:#c9b81a; color:#111; font-size:13.5vh; }
  .mtile.time { background:#5d5d5d; color:#fff; font-size:10vh; }
  .mtile.time small { font-size:3.4vh; letter-spacing:.15em; margin-top:-.4vh; }
  .mtile.cat { color:#111; font-size:13.5vh; }
  .cat-VFR { background:#2fcf3a; } .cat-MVFR { background:#2f6bff; color:#fff !important; }
  .cat-IFR { background:#ff3030; color:#fff !important; } .cat-LIFR { background:#d61fd6; color:#fff !important; }
  .cat-none { background:#444; color:#ccc !important; }
  .mrows { display:flex; flex-direction:column; gap:0; font-size:7.4vh; line-height:1; }
  .mrow { display:grid; grid-template-columns:1fr 1fr 1fr; white-space:nowrap; }
  .mrow.full { display:block; }
  .ml { margin-right:.25em; }
  .ml.blue { color:#6d7dff; } .ml.green { color:#3fdc3f; } .ml.lav { color:#8f8cff; }
  .ml.orange { color:#ff8a1f; } .ml.violet { color:#c77dff; } .ml.yellow { color:#ffd84a; }
  .mu { font-size:.62em; margin-left:.08em; }
  .mraw { font-size:3.3vh; color:#8c8c8c; line-height:1.1; margin-top:.4vh; }
  .mstale { color:#ff5a5a !important; }
  .tafhead { font-size:3.4vh; color:#ffd84a; letter-spacing:.12em; display:flex; justify-content:space-between; }
  .taf { display:flex; flex-direction:column; gap:.6vh; flex:1; min-height:0; }
  .trow { display:grid; grid-template-columns:6vw 10.5vw 5.4vw 13.5vw 7.6vw 14.5vw 1fr; align-items:center; column-gap:.8vw;
          background:#070707; border:.2vh solid #2a2a2a; border-radius:.5vh; font-size:4.3vh; line-height:1.15;
          padding-right:.6vw; white-space:nowrap; overflow:hidden; }
  .trow.thead { background:none; border-color:transparent; font-size:3.2vh; letter-spacing:.08em; }
  .trow > * { overflow:hidden; text-overflow:ellipsis; text-align:left; }
  .taf { overflow:hidden; }
  .trow .tcat { text-align:center; color:#111; align-self:stretch; display:flex; align-items:center; justify-content:center; }
  .trow .ttag { color:#ffd84a; }
  .trow .twx { color:#ff8a1f; }
  .tnone { font-size:3.4vh; color:#8c8c8c; }

  /* ---- exit-to-desktop button (screen 2 only): press and hold 3 seconds ---- */
  .exitbtn { position:absolute; top:2vh; right:8.5vw; width:6.4vh; height:6.4vh; padding:0; border-radius:50%;
             background:rgba(18,48,74,.55); opacity:.55; touch-action:none; }
  .exitbtn svg { width:100%; height:100%; transform:rotate(-90deg); }
  .exitbtn .ring-bg { fill:none; stroke:#2d4f6e; stroke-width:3; }
  .exitbtn .ring { fill:none; stroke:#ff8a65; stroke-width:3.5; stroke-linecap:round;
                   stroke-dasharray:132; stroke-dashoffset:132; }
  .exitbtn .glyph { fill:none; stroke:#cfe0f0; stroke-width:2.6; stroke-linecap:round; stroke-linejoin:round;
                    transform:rotate(90deg); transform-origin:24px 24px; }
  .exitbtn.holding { opacity:1; }
  .exitbtn.holding .ring { transition:stroke-dashoffset 3s linear; stroke-dashoffset:0; }

  /* ---- navigation ---- */
  .nav { position:fixed; top:50%; transform:translateY(-50%); width:5.5vw; height:26vh;
         background:var(--card); color:var(--text); font-size:12vh; line-height:1; border-radius:2vh;
         display:flex; align-items:center; justify-content:center; opacity:.85; z-index:50; }
  .nav:active { background:var(--accent); }
  #prev { left:.8vw; } #next { right:.8vw; }
  #alert-pop { position:fixed; left:50%; top:2vh; transform:translate(-50%,-160%); z-index:60; display:flex; align-items:center; gap:1.8vw;
    width:86vw; padding:1.4vh 1.6vw; background:#c8102e; color:#fff; border:.35vh solid #fff; border-radius:1.6vh;
    box-shadow:0 1vh 4vh rgba(0,0,0,.6); transition:transform .35s; }
  #alert-pop.show { transform:translate(-50%,0); animation:appulse 1.6s infinite; }
  @keyframes appulse { 0%,100% { box-shadow:0 1vh 4vh rgba(0,0,0,.6), 0 0 0 0 rgba(255,60,60,.7); }
                       50% { box-shadow:0 1vh 4vh rgba(0,0,0,.6), 0 0 0 1.6vh rgba(255,60,60,0); } }
  #ap-icon { width:10vh; height:10vh; flex:none; }
  #ap-icon svg { width:100%; height:100%; }
  #ap-icon .rotor { animation:rotorspin .45s linear infinite; }
  .ap-text { flex:1; min-width:15vw; }
  #ap-model { font-size:2.2vh; font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  #ap-title { font-size:2.1vh; font-weight:800; letter-spacing:.12em; white-space:nowrap; }
  #ap-name { font-size:4vh; font-weight:800; line-height:1.15; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  #ap-info { display:flex; gap:1.8vw; flex:none; }
  #ap-info small { display:block; font-size:1.6vh; letter-spacing:.14em; font-weight:700; opacity:.85; }
  #ap-info b { display:block; font-size:3.3vh; font-weight:800; white-space:nowrap; line-height:1.15; }
  #ap-info i { font-style:normal; font-size:2.2vh; font-weight:600; }
  .ap-dir { display:flex; align-items:center; gap:.9vw; flex:none; padding:0 1.3vw; border-left:.2vh solid rgba(255,255,255,.45);
    border-right:.2vh solid rgba(255,255,255,.45); }
  #ap-arrow { width:9vh; height:9vh; }
  #ap-arrow svg { width:100%; height:100%; }
  #ap-hdg { font-size:3.3vh; font-weight:800; line-height:1.1; white-space:nowrap; }
  #ap-rel { font-size:2.2vh; font-weight:600; white-space:nowrap; margin-top:.3vh; }
  .ap-side { display:flex; flex-direction:column; align-items:flex-end; gap:.6vh; flex:none; }
  #ap-x { width:5.5vh; height:5.5vh; line-height:5.5vh; text-align:center; font-size:3vh; border-radius:50%; background:rgba(0,0,0,.3); border:.2vh solid rgba(255,255,255,.7); }
  #ap-more { font-size:1.8vh; font-weight:700; }
  .ap-tap { font-size:1.6vh; letter-spacing:.12em; opacity:.85; }
  .tseg button.flash { animation:tabflash 1s steps(2) infinite; }
  @keyframes tabflash { 0% { background:#c8102e; color:#fff; } 100% { background:transparent; } }
  .dots { position:fixed; bottom:2.6vh; left:0; right:0; display:flex; justify-content:center; gap:1.4vw; z-index:50; pointer-events:none; }
  .dots span { width:1.6vh; height:1.6vh; border-radius:50%; background:#2d4f6e; }
  .dots span.on { background:var(--text); }
  .foot { position:fixed; bottom:2.2vh; left:2vw; font-size:1.8vh; color:var(--muted); }
  .stale { color:var(--down); font-weight:600; }
</style></head>
<body>

<div class="screen show" id="s-info">
  <div class="title">Smith Mountain Lake</div>
  <div class="level"><span id="level">---.--</span><small>ft</small></div>
  <div class="trend steady" id="trend"><span id="arrow">&#9679;</span><span id="dir">Loading</span><span class="rate" id="rate"></span></div>
  <div class="row">
    <div class="box"><div class="lbl">Reading taken</div>
      <div class="val" id="time">--</div><div class="sub" id="date"></div></div>
    <div class="box"><div class="lbl">Full pond</div>
      <div class="val" id="full">795.00 ft</div><div class="sub" id="diff"></div></div>
    <div class="box"><div class="lbl">Water temp</div>
      <div class="val" id="wt">--</div><div class="sub" id="wtc"></div></div>
  </div>
</div>
<div class="screen chartscreen" id="s-week"><div class="ctitle">Past Week</div><div class="chart"><img data-r="week" alt=""></div>
  <button class="exitbtn" id="exitbtn" aria-label="Exit to desktop (press and hold)">
    <svg viewBox="0 0 48 48"><circle class="ring-bg" cx="24" cy="24" r="21"/><circle class="ring" id="exitring" cx="24" cy="24" r="21"/>
      <g class="glyph"><path d="M21 15h-5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h5"/><path d="M26 18l6 6-6 6"/><path d="M32 24H20"/></g></svg>
  </button></div>
<div class="screen chartscreen" id="s-month"><div class="ctitle">Past Month</div><div class="chart"><img data-r="month" alt=""></div></div>
<div class="screen chartscreen" id="s-year"><div class="ctitle">Past Year</div><div class="chart"><img data-r="year" alt=""></div></div>

<div class="screen" id="s-weather">
  <div class="wp" id="w-fc"><span class="src model" data-src="forecast"></span>
    <h3>Forecast</h3>
    <div class="fc-top">
      <div class="fc-cond"><div class="wl" style="text-align:center">Conditions</div>
        <div class="row2"><svg class="icon" id="fc-icon" viewBox="0 0 100 100"></svg><div class="txt" id="fc-text">--</div></div></div>
      <div class="fc-wind"><div class="wl">Wind Speed</div><div class="wv" id="fc-wind">--</div></div>
    </div>
    <div class="fc-bottom">
      <div><div class="wl">Temperature</div><div class="wv" id="fc-temp">--</div>
        <div class="fc-lh"><span class="blue" id="fc-lo"></span>&nbsp; <span class="red" id="fc-hi"></span></div></div>
      <div><div class="wl">Rainfall</div><div class="wv" id="fc-rain">--</div><div class="ws" id="fc-rainday"></div></div>
    </div>
    <div style="height:1.6vh"></div>
    <div class="fc-for" id="fc-for"></div>
  </div>

  <div class="wp" id="w-temp"><span class="src model" data-src="temp"></span>
    <h3>Outdoor Temperature (&deg;F)</h3>
    <div class="bigtemp" id="t-now">--</div>
    <div class="tbar"><span class="blue" id="t-rlo"></span><div class="track"><div class="dot" id="t-dot"></div></div><span class="red" id="t-rhi"></span></div>
    <div><div class="trow"><div class="wv blue" id="t-lo"></div><div class="wv red" id="t-hr"></div><div class="wv red" id="t-hi"></div></div>
    <div class="trow ws"><div id="t-lot"></div><div class="blue" id="t-24"></div><div id="t-hit"></div></div></div>
    <div><div class="trow"><div class="wl">Feels Like</div><div class="wl">Humidity</div><div class="wl">Dew Point</div></div>
    <div class="trow"><div class="wv" id="t-feel"></div><div class="wv" id="t-hum"></div><div class="wv" id="t-dew"></div></div></div>
  </div>

  <div class="wp" id="w-wind"><span class="src model" data-src="wind"></span>
    <h3>Wind Speed</h3>
    <div class="wind-wrap">
      <svg viewBox="0 0 300 210" preserveAspectRatio="xMidYMid meet" id="wind-svg"></svg>
      <div class="wind-corner" style="left:0;top:0"><span class="ws">Avg <span class="orange" id="w-avg"></span></span><br><span class="ws">Wind</span></div>
      <div class="wind-corner" style="right:0;top:0"><span class="ws">Max <span class="orange" id="w-max"></span></span><br><span class="ws">Gust</span></div>
      <div class="wind-side" style="left:.4vw"><span id="w-l"></span><br><span style="font-size:2.3vh">mph</span></div>
      <div class="wind-side" style="right:.4vw"><span id="w-r"></span><br><span style="font-size:2.3vh">mph</span></div>
      <div class="wind-corner" style="left:0;bottom:0"><span class="ws" id="w-bf"></span></div>
      <div class="wind-corner" style="right:0;bottom:0"><span class="ws">Direction: <span class="yellowgreen" id="w-dir"></span></span></div>
    </div>
  </div>

  <div class="wp" id="w-solar"><span class="src model" data-src="solar"></span>
    <h3>Solar &nbsp;|&nbsp; UV</h3>
    <div class="cols"><div><div class="wl">Radiation</div><div class="wv" id="s-rad"></div></div>
      <div><div class="wl">UV Index</div><div class="wv"><span id="s-uv"></span><span class="uvbadge" id="s-uvl"></span></div></div></div>
    <div><div class="cols" style="justify-content:space-between"><div class="wl" style="text-align:left">Sunrise</div><div class="wl" style="text-align:right">Sunset</div></div>
    <div class="sunbar"><div class="sun" id="s-sun">&#9728;</div></div>
    <div class="cols" style="justify-content:space-between"><div class="ws" style="text-align:left" id="s-rise"></div><div class="ws" style="text-align:right" id="s-set"></div></div></div>
    <div class="cols"><div><div class="wl">Daytime</div>
        <div class="wv"><span id="s-lh"></span><span style="font-size:1.8vh"> hrs </span><span id="s-lm"></span><span style="font-size:1.8vh"> mins</span></div>
        <div class="ws">Till <span class="orange" id="s-to"></span></div></div>
      <div><div class="wl">Peak Sun Hours</div><div class="wv" id="s-psh"></div><div class="ws">Solar: <span class="blue" id="s-sol"></span></div></div></div>
  </div>

  <div class="rainbox">
    <div class="wp" id="w-rain"><span class="src model" data-src="rain"></span>
      <h3>Rainfall</h3>
      <div class="rain-wrap">
        <div class="rain-grid">
          <div><div class="wl">Today</div><div class="wv" id="r-today"></div></div>
          <div><div class="wl">Yesterday</div><div class="wv" id="r-yest"></div></div>
          <div><div class="wl">Month</div><div class="wv" id="r-month"></div></div>
          <div><div class="wl">Year</div><div class="wv" id="r-year"></div></div>
        </div>
        <div class="rain-tube"><svg viewBox="0 0 60 160" preserveAspectRatio="xMidYMid meet" id="rain-svg"></svg></div>
      </div>
      <div class="rain-foot"><span id="r-state"></span><span id="r-rate"></span></div>
    </div>
    <div class="clock"><div id="c-date"></div><div id="c-time"></div><div class="lightning" id="w-lightning" style="display:none"></div></div>
  </div>

  <div class="wp" id="w-baro"><span class="src model" data-src="baro"></span>
    <h3>Barometer</h3>
    <div class="cols"><div><div class="wl">Low</div><div class="ws blue" id="b-lo"></div><div class="ws" id="b-lot"></div></div>
      <div><div class="wl">High</div><div class="ws red" id="b-hi"></div><div class="ws" id="b-hit"></div></div>
      <div><div class="wl">Trend</div><div class="ws orange" id="b-tw"></div><div class="ws" id="b-tr"></div></div></div>
    <div class="ws" style="text-align:center;margin-top:.5vh" id="b-out"></div>
    <div class="baro-wrap"><svg viewBox="0 0 300 170" preserveAspectRatio="xMidYMid meet" id="baro-svg"></svg></div>
  </div>
  <div class="wfoot left"><span id="w-moon"></span></div>
  <div class="wfoot right"><span id="w-place"></span></div>
</div>

<div class="screen" id="s-radar">
  <div id="radar-map">
    <div class="layer" id="r-base"></div>
    <div id="r-frames"></div>
    <div class="rmark"></div><div class="rmark-label" id="r-place"></div>
  </div>
  <div class="rbox" id="r-info"><div class="t1">RADAR</div><div class="t2" id="r-time">--</div>
    <div class="t3" id="r-ago"></div><div class="rprog" id="r-prog"></div></div>
  <div class="rbox" id="r-legend"><div>Rain intensity</div><div class="ramp"></div>
    <div class="ends"><span>Light</span><span>Moderate</span><span>Heavy</span></div></div>
  <div class="rbox" id="r-zoom"><button id="r-in">+</button><button id="r-out">&minus;</button></div>
  <div id="r-msg">Radar unavailable &mdash; check the internet connection</div>
  <div id="r-attr">Radar: NWS NEXRAD via Iowa Environmental Mesonet &middot; Map: USGS The National Map</div>
</div>

<div class="screen" id="s-metar">
  <div class="mbanner">
    <div class="mtile id" id="m-id">----</div>
    <div class="mtile time"><span id="m-local">--:--</span><small>LOCAL</small></div>
    <div class="mtile time"><span id="m-obs">--:--</span><small>METAR</small></div>
    <div class="mtile cat cat-none" id="m-cat">---</div>
  </div>
  <div class="lcd mrows">
    <div class="mrow full"><span class="ml blue">Wind:</span><span id="m-wind">--</span></div>
    <div class="mrow full"><span class="ml green">Clouds:</span><span id="m-clouds">--</span></div>
    <div class="mrow full" id="m-wxrow" style="display:none"><span class="ml yellow">Wx:</span><span id="m-wx"></span></div>
    <div class="mrow"><div><span class="ml blue">Vis:</span><span id="m-vis">--</span></div>
      <div><span class="ml lav">Alt:</span><span id="m-alt">--</span></div>
      <div><span class="ml lav">Temp:</span><span id="m-temp">--</span></div></div>
    <div class="mrow"><div><span class="ml orange">Elev:</span><span id="m-elev">--</span></div>
      <div><span class="ml violet">DA:</span><span id="m-da">--</span></div>
      <div><span class="ml lav">DewP:</span><span id="m-dew">--</span></div></div>
    <div class="mraw" id="m-raw"></div>
  </div>
  <div class="tafhead"><span>TAF FORECAST</span><span id="m-tafname"></span></div>
  <div class="taf" id="m-taf"><div class="tnone">Forecast loading&hellip;</div></div>
</div>

<button class="nav" id="prev">&#8249;</button>
<button class="nav" id="next">&#8250;</button>
<div class="dots" id="dots"></div>
<div id="alert-pop"><div id="ap-icon"></div><div class="ap-text"><div id="ap-title"></div><div id="ap-name"></div><div id="ap-model"></div></div>
  <div id="ap-info"></div>
  <div class="ap-dir"><div id="ap-arrow"></div><div><div id="ap-hdg"></div><div id="ap-rel"></div></div></div>
  <div class="ap-side"><div id="ap-x">&#10005;</div><div id="ap-more"></div><div class="ap-tap">TAP TO VIEW</div></div></div>
<div class="foot" id="foot"><span id="status"></span></div>
<div class="screen" id="s-traffic">
  <div id="t-map">
    <div class="layer" id="t-base"></div>
    <div class="layer" id="t-wx"></div>
    <svg id="t-svg"></svg>
    <div class="tbox" id="t-head"><div class="t1">AIR TRAFFIC</div><div class="t2" id="t-count">--</div><div class="t3" id="t-src"></div></div>
    <div class="tbox" id="t-alert"></div>
    <div class="tbox" id="t-range"></div>
    <div class="tbox" id="t-legend">Altitude (ft)<div class="bar"></div><div class="ends"><span>GND</span><span>10k</span><span>20k</span><span>40k+</span></div></div>
    <div class="tbox" id="t-msg">Air traffic unavailable &mdash; check the internet connection</div>
  </div>
  <div id="t-panel">
    <div id="t-list"><div class="tseg" id="t-seg"></div><div id="t-rows"></div></div>
    <div id="t-detail"></div>
  </div>
  <div id="t-attr">Aircraft: adsb.lol community ADS-B network &middot; Photos: Planespotters.net &middot; Map: USGS &middot; Not for navigation</div>
</div>

<script>
const RESET_MIN = __RESET__, AUTO_CYCLE_SEC = __CYCLE__;
const SCREENS = ['info', 'week', 'month', 'year', 'weather', 'radar', 'metar', 'traffic'];
let idx = 0, version = '', resetTimer = null;
const chartUrl = window.chartUrl || ((r, v) => `/chart/${r}.gif?v=${v}`);
const getStatus = window.getStatus || (async () => (await fetch('/api/status', {cache:'no-store'})).json());
const $ = id => document.getElementById(id);

$('dots').innerHTML = SCREENS.map(() => '<span></span>').join('');
function show(i) {
  idx = (i + SCREENS.length) % SCREENS.length;
  SCREENS.forEach((n, k) => $('s-' + n).classList.toggle('show', k === idx));
  [...$('dots').children].forEach((d, k) => d.classList.toggle('on', k === idx));
  $('foot').style.display = idx === 0 ? '' : 'none';     // lake reading warnings belong to the level screen
  if (SCREENS[idx] === 'radar') startRadar(); else stopRadar();
  if (SCREENS[idx] === 'traffic') startTraffic(); else stopTraffic();
  if (typeof checkAlerts === 'function' && $('alert-pop')) checkAlerts();
}
function loadCharts() {
  document.querySelectorAll('img[data-r]').forEach(img => img.src = chartUrl(img.dataset.r, version));
}
function touched() {   // after a while with no taps, go back to the level screen
  clearTimeout(resetTimer);
  if (RESET_MIN > 0) resetTimer = setTimeout(() => show(0), RESET_MIN * 60000);
}
$('next').addEventListener('click', () => { show(idx + 1); touched(); });
$('prev').addEventListener('click', () => { show(idx - 1); touched(); });
document.addEventListener('keydown', e => {
  if (e.key === 'ArrowRight' || e.key === ' ') { show(idx + 1); touched(); }
  if (e.key === 'ArrowLeft') { show(idx - 1); touched(); }
});
let x0 = null;   // swipe left/right
document.addEventListener('pointerdown', e => { x0 = e.clientX; });
document.addEventListener('pointerup', e => {
  if (x0 === null) return;
  const dx = e.clientX - x0; x0 = null;
  if (Math.abs(dx) > window.innerWidth * 0.12) { show(idx + (dx < 0 ? 1 : -1)); touched(); }
});
if (AUTO_CYCLE_SEC > 0) setInterval(() => show(idx + 1), AUTO_CYCLE_SEC * 1000);


// ---------------------------------------------------------------- weather screen
const ICONS = {
  sun: '<circle cx="50" cy="50" r="17" fill="#ffd23a"/>' + [...Array(8)].map((_, i) => {
    const a = i * Math.PI / 4, x1 = 50 + 25 * Math.cos(a), y1 = 50 + 25 * Math.sin(a), x2 = 50 + 38 * Math.cos(a), y2 = 50 + 38 * Math.sin(a);
    return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="#ffd23a" stroke-width="6" stroke-linecap="round"/>`; }).join(''),
  moon: '<path d="M62 18a34 34 0 1 0 22 48A28 28 0 0 1 62 18z" fill="#f3e9b5"/>',
  cloud: '<path d="M28 74h46a16 16 0 0 0 0-32 22 22 0 0 0-42-4 18 18 0 0 0-4 36z" fill="#cfd8e3"/>',
  drops: '<g stroke="#4ea4ff" stroke-width="5" stroke-linecap="round"><line x1="36" y1="80" x2="32" y2="94"/><line x1="52" y1="80" x2="48" y2="94"/><line x1="68" y1="80" x2="64" y2="94"/></g>',
  snow: '<g fill="#fff"><circle cx="34" cy="88" r="4"/><circle cx="50" cy="92" r="4"/><circle cx="66" cy="88" r="4"/></g>',
  bolt: '<path d="M54 74l-12 18h10l-6 14 18-22H54l6-10z" fill="#ffd23a"/>',
  fog: '<g stroke="#cfd8e3" stroke-width="6" stroke-linecap="round"><line x1="16" y1="40" x2="84" y2="40"/><line x1="22" y1="56" x2="78" y2="56"/><line x1="16" y1="72" x2="84" y2="72"/></g>',
};
function skyIcon(group, isDay) {
  const body = isDay ? ICONS.sun : ICONS.moon;
  switch (group) {
    case 'clear': return body;
    case 'partly': return `<g transform="translate(-12,-14) scale(.85)">${body}</g><g transform="translate(6,8)">${ICONS.cloud}</g>`;
    case 'cloudy': return `<g transform="translate(0,-8)">${ICONS.cloud}</g>`;
    case 'rain': return `<g transform="translate(0,-14)">${ICONS.cloud}</g>${ICONS.drops}`;
    case 'snow': return `<g transform="translate(0,-14)">${ICONS.cloud}</g>${ICONS.snow}`;
    case 'storm': return `<g transform="translate(0,-18)">${ICONS.cloud}</g>${ICONS.bolt}`;
    case 'fog': return ICONS.fog;
    default: return ICONS.cloud;
  }
}
function moonPhase(d) {
  const syn = 29.530588853, ref = Date.UTC(2000, 0, 6, 18, 14);
  const age = (((d - ref) / 864e5) % syn + syn) % syn;
  const names = ['New Moon', 'Waxing Crescent', 'First Quarter', 'Waxing Gibbous', 'Full Moon', 'Waning Gibbous', 'Last Quarter', 'Waning Crescent'];
  const icons = ['&#127761;', '&#127762;', '&#127763;', '&#127764;', '&#127765;', '&#127766;', '&#127767;', '&#127768;'];
  const i = Math.floor((age / syn) * 8 + 0.5) % 8;
  return icons[i] + ' ' + names[i];
}
const sgn = x => (x > 0 ? '+' : x < 0 ? '-' : '±') + Math.abs(x).toFixed(1);
const fx = (x, n = 1) => x == null ? '--' : Number(x).toFixed(n);
function polar(cx, cy, r, deg) { const a = (deg - 90) * Math.PI / 180; return [cx + r * Math.cos(a), cy + r * Math.sin(a)]; }
function arc(cx, cy, r, a0, a1) {
  const [x0, y0] = polar(cx, cy, r, a0), [x1, y1] = polar(cx, cy, r, a1);
  return `M${x0},${y0} A${r},${r} 0 ${a1 - a0 > 180 ? 1 : 0} 1 ${x1},${y1}`;
}
function drawWind(w) {
  const cx = 150, cy = 105, r = 92;
  let ticks = '';
  for (let a = 0; a < 360; a += 10) {
    const [x0, y0] = polar(cx, cy, r - (a % 90 ? 4 : 8), a), [x1, y1] = polar(cx, cy, r, a);
    ticks += `<line x1="${x0}" y1="${y0}" x2="${x1}" y2="${y1}" stroke="#7fb2e5" stroke-width="${a % 90 ? 1 : 2}"/>`;
  }
  const [px, py] = polar(cx, cy, r + 2, w.deg), [b1x, b1y] = polar(cx, cy, r - 16, w.deg - 7), [b2x, b2y] = polar(cx, cy, r - 16, w.deg + 7);
  const parts = w.dir_words.replace('Northwest', 'North West').replace('Northeast', 'North East')
                 .replace('Southwest', 'South West').replace('Southeast', 'South East').split(' ');
  const words = parts.length > 1
    ? `<tspan fill="#fff">${parts.slice(0, -1).join(' ')} </tspan><tspan fill="#c8f04a">${parts[parts.length - 1]}</tspan>`
    : `<tspan fill="#fff">${parts[0]}</tspan>`;
  $('wind-svg').innerHTML = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#9bc4ee" stroke-width="3"/>${ticks}
    <polygon points="${px},${py} ${b1x},${b1y} ${b2x},${b2y}" fill="#ff8f7a"/>
    <text x="${cx}" y="${cy - 30}" text-anchor="middle" fill="#d6e6ff" font-size="24">${w.deg}&#176;</text>
    <text x="${cx}" y="${cy + 8}" text-anchor="middle" fill="#d6e6ff" font-size="28">${fx(w.now)} mph</text>
    <text x="${cx}" y="${cy + 40}" text-anchor="middle" font-size="18">${words}</text>`;
}
function drawRain(rate) {
  const top = 12, bot = 150, h = bot - top, frac = Math.min(1, rate / 1.0);
  let ticks = '';
  for (let i = 0; i <= 10; i++) {
    const y = bot - h * i / 10, len = i % 5 ? 6 : 10;
    ticks += `<line x1="40" y1="${y}" x2="${40 + len}" y2="${y}" stroke="#ff8f7a" stroke-width="1.5"/>`;
  }
  $('rain-svg').innerHTML = `<rect x="22" y="${top}" width="16" height="${h}" rx="3" fill="#0b1a2e" stroke="#7fb2e5" stroke-width="1.5"/>
    <rect x="24" y="${bot - h * frac}" width="12" height="${h * frac}" fill="#4ea4ff"/>${ticks}
    <text x="12" y="${(top + bot) / 2}" fill="#d6e6ff" font-size="12" text-anchor="middle" transform="rotate(-90 12 ${(top + bot) / 2})">Rain Rate</text>`;
}
function drawBaro(b) {
  const cx = 150, cy = 112, r = 88, a0 = -120, a1 = 120, lo = 28, hi = 31;
  const v = Math.max(lo, Math.min(hi, b.now)), av = a0 + (a1 - a0) * (v - lo) / (hi - lo);
  const [px, py] = polar(cx, cy, r + 9, av), [b1x, b1y] = polar(cx, cy, r + 22, av - 5), [b2x, b2y] = polar(cx, cy, r + 22, av + 5);
  const [lx, ly] = polar(cx, cy, r, a0), [hx, hy] = polar(cx, cy, r, a1);
  $('baro-svg').innerHTML = `<path d="${arc(cx, cy, r, a0, a1)}" fill="none" stroke="#4e7fb8" stroke-width="10" stroke-linecap="round"/>
    <path d="${arc(cx, cy, r, a0, av)}" fill="none" stroke="#9bc4ee" stroke-width="10" stroke-linecap="round"/>
    <polygon points="${px},${py} ${b1x},${b1y} ${b2x},${b2y}" fill="#ff8f7a"/>
    <text x="${cx}" y="${cy - 26}" text-anchor="middle" fill="#fff" font-size="17" font-weight="700">SLP</text>
    <text x="${cx}" y="${cy + 6}" text-anchor="middle" fill="#d6e6ff" font-size="30">${b.now.toFixed(3)}</text>
    <text x="${cx}" y="${cy + 28}" text-anchor="middle" fill="#d6e6ff" font-size="15">inHg</text>
    <text x="${lx}" y="${ly + 22}" text-anchor="middle" fill="#fff" font-size="14" font-weight="700">28.0</text>
    <text x="${hx}" y="${hy + 22}" text-anchor="middle" fill="#fff" font-size="14" font-weight="700">31.0</text>`;
}
const UVCOLOR = {Low: '#5fd35f', Moderate: '#ffe600', High: '#ff9a1f', 'Very High': '#ff4b4b', Extreme: '#b46cff'};
function renderWeather(W) {
  if (!W) return;
  const F = W.forecast, T = W.temp, Wd = W.wind, S = W.solar, R = W.rain, B = W.baro;
  $('fc-icon').innerHTML = skyIcon(F.group, W.is_day);
  $('fc-text').textContent = F.text;
  $('fc-wind').textContent = `${fx(F.wind, 0)} mph ${F.wind_dir}`;
  $('fc-temp').innerHTML = `${fx(F.temp, 0)}&deg;F`;
  $('fc-lo').innerHTML = `L: ${fx(F.low, 0)}&deg;F`; $('fc-hi').innerHTML = `H: ${fx(F.high, 0)}&deg;F`;
  $('fc-rain').textContent = `${F.rain_chance ?? '--'}%`;
  $('fc-rainday').textContent = `${F.low_high_day === 'Tomorrow' ? 'Tomorrow' : 'Daily'}: ${F.rain_chance_day ?? '--'}%`;
  $('fc-for').textContent = `Forecast for ${F.for_time}`;

  $('t-now').innerHTML = `${fx(T.now)}&deg;`;
  $('t-rlo').innerHTML = `${fx(T.range_low, 0)}&deg;`; $('t-rhi').innerHTML = `${fx(T.range_high, 0)}&deg;`;
  const span = Math.max(1, T.range_high - T.range_low);
  $('t-dot').style.left = (Math.max(0, Math.min(1, (T.now - T.range_low) / span)) * 100) + '%';
  $('t-lo').innerHTML = `${fx(T.low)}&deg;`; $('t-hi').innerHTML = `${fx(T.high)}&deg;`;
  $('t-lot').textContent = T.low_time; $('t-hit').textContent = T.high_time;
  $('t-hr').innerHTML = T.per_hour == null ? '' : `${sgn(T.per_hour)}&deg; / hr`;
  $('t-hr').className = 'wv ' + (T.per_hour < 0 ? 'blue' : 'red');
  $('t-24').innerHTML = T.per_24h == null ? '' : `${sgn(T.per_24h)}&deg; / 24hr`;
  $('t-24').className = T.per_24h < 0 ? 'blue' : 'red';
  $('t-feel').innerHTML = `${fx(T.feels)}&deg;`; $('t-hum').textContent = `${T.humidity}%`; $('t-dew').innerHTML = `${fx(T.dew)}&deg;`;

  drawWind(Wd);
  $('w-avg').textContent = `${fx(Wd.avg)} mph`; $('w-max').textContent = `${fx(Wd.max_gust)} mph`;
  $('w-l').textContent = fx(Wd.avg); $('w-r').textContent = fx(Wd.gust);
  $('w-bf').textContent = Wd.beaufort; $('w-dir').textContent = Wd.dir;

  $('s-rad').innerHTML = `${S.radiation} W/m&sup2;`;
  $('s-uv').textContent = fx(S.uv); $('s-uvl').textContent = S.uv_level;
  $('s-uvl').style.background = UVCOLOR[S.uv_level] || '#ffe600';
  $('s-rise').textContent = S.sunrise; $('s-set').textContent = S.sunset;
  const sun = $('s-sun');
  sun.style.display = W.is_day ? '' : 'none';
  sun.style.left = (6 + 88 * S.day_fraction) + '%';
  $('s-lh').textContent = S.left_hrs; $('s-lm').textContent = S.left_mins; $('s-to').textContent = S.left_to;
  $('s-psh').textContent = fx(S.sun_hours, 2); $('s-sol').textContent = S.solar;

  $('r-today').textContent = `${fx(R.today, 2)}"`; $('r-yest').textContent = `${fx(R.yesterday, 2)}"`;
  $('r-month').textContent = `${fx(R.month, 2)}"`; $('r-year').textContent = `${fx(R.year, 1)}"`;
  $('r-state').textContent = R.raining ? 'Currently Raining' : 'Currently Dry';
  $('r-rate').textContent = `${R.rate ? fx(R.rate, 2) : 0} in/hr`;
  drawRain(R.rate || 0);

  $('b-lo').textContent = fx(B.low, 3); $('b-lot').textContent = B.low_time;
  $('b-hi').textContent = fx(B.high, 3); $('b-hit').textContent = B.high_time;
  $('b-tw').textContent = B.trend_word; $('b-tr').textContent = `${fx(B.trend, 3)} inHg/hr`;
  $('b-out').textContent = B.outlook;
  drawBaro(B);
  // where the numbers came from
  const srcs = W.sources || {};
  document.querySelectorAll('.src[data-src]').forEach(el => {
    const v = el.dataset.src === 'forecast' ? 'model' : (srcs[el.dataset.src] || 'model');
    el.className = 'src ' + v;
    el.textContent = v === 'station' ? 'Station' : 'Open-Meteo';
  });
  const st = W.station || {};
  const age = m => m < 90 ? `${m} min` : m < 2880 ? `${Math.round(m / 60)} hr` : `${Math.round(m / 1440)} days`;
  let txt, cls;
  const brand = st.brand && st.brand !== 'Station' ? st.brand + ' station' : 'Weather station';
  if (st.fresh) { txt = `${brand} &middot; live`; cls = 'ok'; }
  else if (st.seen) { txt = `${brand} offline ${age(st.age_min || 0)} &middot; using Open-Meteo`; cls = 'warn'; }
  else { txt = 'Open-Meteo estimates'; cls = 'info'; }
  $('w-place').innerHTML = `<i class="dot ${cls}"></i>${txt} &middot; ${W.place}`;
  const L = W.lightning, lt = $('w-lightning');
  if (L) {
    lt.style.display = '';
    lt.innerHTML = L.count ? `&#9889; ${L.count} strike${L.count === 1 ? '' : 's'} today` +
      (L.miles != null ? ` &middot; last ${L.miles} mi` : '') + (L.time ? ` at ${L.time}` : '') : '&#9889; No lightning today';
  } else lt.style.display = 'none';
}
function tickClock() {
  const d = new Date();
  $('c-date').textContent = d.toLocaleDateString([], {weekday:'short', month:'short', day:'numeric'}) + ' ' + d.getFullYear();
  $('c-time').textContent = d.toLocaleTimeString([], {hour:'numeric', minute:'2-digit', second:'2-digit'});
  $('w-moon').innerHTML = moonPhase(d);
}
tickClock();
setInterval(tickClock, 1000);

// ---------------------------------------------------------------- radar screen
// Radar tiles load only while this screen is showing, and refresh every 5 minutes.
const RADAR = {lat: __RLAT__, lon: __RLON__, zoom: __RZOOM__, label: '__RLABEL__'};
const R_OFFSETS = [50, 40, 30, 20, 10, 0];          // minutes before the latest scan
const R_SCALE = 2;                                   // draw tiles at 2x so map labels are readable on the hi-res screen
const IEM = 'https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/nexrad-n0q-900913';
let rz = RADAR.zoom, rValid = null, rFrame = 0, rAnim = null, rPoll = null, rActive = false;

function mercPx(lat, lon, z) {
  const n = 256 * 2 ** z, s = Math.sin(lat * Math.PI / 180);
  return [(lon + 180) / 360 * n, (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * n];
}
function fillTiles(el, urlFor) {
  const W = el.clientWidth || innerWidth, H = el.clientHeight || innerHeight, T = 256 * R_SCALE, n = 2 ** rz;
  const [cx, cy] = mercPx(RADAR.lat, RADAR.lon, rz).map(v => v * R_SCALE);
  const ox = cx - W / 2, oy = cy - H / 2;
  let html = '';
  for (let ty = Math.floor(oy / T); ty <= Math.floor((oy + H) / T); ty++) {
    if (ty < 0 || ty >= n) continue;
    for (let tx = Math.floor(ox / T); tx <= Math.floor((ox + W) / T); tx++) {
      const x = ((tx % n) + n) % n;
      html += `<img src="${urlFor(rz, x, ty)}" style="left:${Math.round(tx * T - ox)}px;top:${Math.round(ty * T - oy)}px;width:${T}px;height:${T}px" alt="">`;
    }
  }
  el.innerHTML = html;
}
const usgs = (z, x, y) => `https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/${z}/${y}/${x}`;
const radarUrl = (off, stamp) => (z, x, y) =>
  `${IEM}${off ? '-m' + String(off).padStart(2, '0') + 'm' : ''}/${z}/${x}/${y}.png?v=${stamp}`;

function drawRadarFrames() {
  const stamp = rValid ? rValid.getTime() : Date.now();
  $('r-frames').innerHTML = R_OFFSETS.map(() => '<div class="layer frame"></div>').join('');
  [...$('r-frames').children].forEach((el, i) => fillTiles(el, radarUrl(R_OFFSETS[i], stamp)));
  $('r-prog').innerHTML = R_OFFSETS.map(() => '<span></span>').join('');
}
function drawMap() {
  fillTiles($('r-base'), usgs);
  drawRadarFrames();
  showFrame(R_OFFSETS.length - 1);
}
function showFrame(i) {
  rFrame = i;
  [...$('r-frames').children].forEach((el, k) => el.classList.toggle('on', k === i));
  [...$('r-prog').children].forEach((el, k) => el.classList.toggle('on', k <= i));
  const off = R_OFFSETS[i];
  if (rValid) {
    const t = new Date(rValid.getTime() - off * 60000);
    $('r-time').textContent = t.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
    const ago = Math.round((Date.now() - t.getTime()) / 60000);
    $('r-ago').textContent = i === R_OFFSETS.length - 1 ? `Latest scan · ${ago} min ago` : `${ago} min ago`;
  } else {
    $('r-time').textContent = off ? `-${off} min` : 'Latest';
    $('r-ago').textContent = '';
  }
}
function animate() {
  clearTimeout(rAnim);
  const last = rFrame === R_OFFSETS.length - 1;
  rAnim = setTimeout(() => { showFrame(last ? 0 : rFrame + 1); animate(); }, last ? 2500 : 650);
}
async function pollRadar() {
  try {
    const j = await (await fetch('https://mesonet.agron.iastate.edu/data/gis/images/4326/USCOMP/n0q_0.json', {cache: 'no-store'})).json();
    const v = new Date(j.meta.valid);
    $('r-msg').style.display = 'none';
    if (!rValid || v.getTime() !== rValid.getTime()) { rValid = v; drawRadarFrames(); showFrame(rFrame); }
  } catch (e) {
    $('r-msg').style.display = 'block';
    if (!$('r-frames').children.length) drawRadarFrames();
  }
}
function startRadar() {
  if (rActive) return;
  rActive = true;
  $('r-place').textContent = RADAR.label;
  fillTiles($('r-base'), usgs);
  pollRadar().then(() => { if (!$('r-frames').children.length) drawRadarFrames(); showFrame(R_OFFSETS.length - 1); animate(); });
  rPoll = setInterval(pollRadar, 5 * 60000);
}
function stopRadar() {
  if (!rActive) return;
  rActive = false;
  clearTimeout(rAnim); clearInterval(rPoll);
  $('r-frames').innerHTML = '';     // stop downloading tiles while the screen is hidden
  rz = RADAR.zoom;                  // back to the normal zoom next time
}
function zoomRadar(dz) {
  const nz = Math.max(6, Math.min(10, rz + dz));
  if (nz === rz) return;
  rz = nz; drawMap(); animate(); touched();
}
$('r-in').addEventListener('click', e => { e.stopPropagation(); zoomRadar(1); });
$('r-out').addEventListener('click', e => { e.stopPropagation(); zoomRadar(-1); });

// ---------------------------------------------------------------- exit to desktop
(() => {
  const b = $('exitbtn');
  let t = null;
  const cancel = () => { clearTimeout(t); t = null; b.classList.remove('holding'); };
  b.addEventListener('pointerdown', e => {
    e.stopPropagation(); e.preventDefault();
    b.classList.add('holding');
    t = setTimeout(() => { b.classList.remove('holding'); fetch('/api/exit-kiosk', {method: 'POST'}); }, 3000);
  });
  ['pointerup', 'pointerleave', 'pointercancel'].forEach(ev => b.addEventListener(ev, e => { e.stopPropagation(); cancel(); }));
  b.addEventListener('click', e => e.stopPropagation());
})();

// ---------------------------------------------------------------- METAR / TAF screen
const hh = d => d.getMinutes() ? hhmm(d) : String(d.getHours()).padStart(2, '0');
const hhmm = d => String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
function renderMetar(A) {
  if (!A || !A.metar) return;
  const M = A.metar;
  $('m-id').textContent = M.station;
  const cat = $('m-cat');
  cat.textContent = M.category || '---';
  cat.className = 'mtile cat cat-' + (M.category || 'none');
  if (M.obs_time) {
    const t = new Date(M.obs_time);
    $('m-obs').textContent = hhmm(t);
    $('m-obs').classList.toggle('mstale', (Date.now() - t.getTime()) > 2 * 3.6e6);
  }
  $('m-wind').textContent = M.wind;
  $('m-clouds').textContent = M.clouds;
  $('m-wxrow').style.display = M.wx ? '' : 'none';
  $('m-wx').textContent = M.wx || '';
  $('m-vis').textContent = M.vis;
  $('m-alt').textContent = M.altim != null ? M.altim.toFixed(2) : '--';
  $('m-temp').textContent = M.temp != null ? M.temp.toFixed(1) + 'C' : '--';
  $('m-dew').textContent = M.dewp != null ? M.dewp.toFixed(1) + 'C' : '--';
  $('m-elev').innerHTML = M.elev != null ? `${M.elev.toLocaleString()}<span class="mu">FT</span>` : '--';
  $('m-da').innerHTML = M.da != null ? `${M.da > 0 ? '+' : ''}${M.da.toLocaleString()}<span class="mu">FT</span>` : '--';
  $('m-raw').textContent = M.raw || '';
  $('m-tafname').textContent = (M.name || '').replace(/, US$/, '');
  const T = A.taf || [];
  const today = new Date().getDate();
  const head = `<div class="trow thead"><div></div><div class="ml yellow">HOURS</div><div></div><div class="ml blue">WIND KT</div>
    <div class="ml blue">VIS</div><div class="ml green">SKY</div><div class="ml orange">WEATHER</div></div>`;
  $('m-taf').innerHTML = T.length ? head + T.map(p => {
    const f = new Date(p.from), to = new Date(p.to);
    const day = f.getDate() !== today ? ' ' + f.toLocaleDateString([], {weekday: 'short'}) : '';
    const tag = p.change === 'Temporarily' ? 'TEMPO' : p.change === 'Becoming' ? 'BECMG' : (p.change || '').replace(' chance', '');
    return `<div class="trow"><div class="tcat cat-${p.category || 'none'}">${p.category || '--'}</div>
      <div>${day ? `<span class="mu">${day.trim()}</span> ` : ''}${hh(f)}&ndash;${hh(to)}</div>
      <div class="ttag">${tag}</div>
      <div>${(p.wind || '').replace(' kt', '')}</div>
      <div>${p.vis || ''}</div>
      <div>${p.clouds ? p.clouds.replace(' at ', ' ') : ''}</div>
      <div class="twx">${(p.wx || '').replace(/Thunderstorm/g, 'T-storm').replace(/ with /g, ', ')}</div></div>`;
  }).join('') : '<div class="tnone">No forecast available right now</div>';
}
setInterval(() => { $('m-local').textContent = hhmm(new Date()); }, 1000);

const fmtTime = d => d.toLocaleTimeString([], {hour:'numeric', minute:'2-digit'});
const fmtDate = d => d.toLocaleDateString([], {weekday:'short', month:'short', day:'numeric', year:'numeric'});
async function refresh() {
  const st = $('status');
  try {
    const s = await getStatus();
    if (s.level_ft != null) {
      $('level').textContent = s.level_ft.toFixed(2);
      $('trend').className = 'trend ' + s.direction;
      $('arrow').innerHTML = s.direction === 'rising' ? '&#9650;' : s.direction === 'falling' ? '&#9660;' : '&#9679;';
      $('dir').textContent = s.direction.charAt(0).toUpperCase() + s.direction.slice(1);
      $('rate').textContent = s.direction === 'steady' ? '' :
        `${s.rate_ft_per_hr.toFixed(2)} ft/hr (${(s.rate_ft_per_hr * 12).toFixed(1)} in/hr)`;
      const diff = s.level_ft - s.full_pond_ft;
      $('full').textContent = s.full_pond_ft.toFixed(2) + ' ft';
      $('diff').textContent = Math.abs(diff) < 0.005 ? 'At full pond' :
        `${Math.abs(diff).toFixed(2)} ft ${diff < 0 ? 'below' : 'above'} full pond`;
    }
    if (s.water_temp_f != null) {
      $('wt').innerHTML = s.water_temp_f.toFixed(1) + '&deg;F';
      const old = s.water_temp_time && (Date.now() - new Date(s.water_temp_time).getTime()) > 3 * 3.6e6;
      const dl = s.water_temp_delta || 0;
      $('wtc').innerHTML = old ? 'No recent reading' : dl === 0 ? 'Steady' :
        `${dl < 0 ? '&#8595;' : '&#8593;'} ${Math.abs(dl).toFixed(1)}&deg; per hour`;
    }
    if (s.reading_time) {
      const d = new Date(s.reading_time);
      $('time').textContent = fmtTime(d);
      $('date').textContent = fmtDate(d);
      const ageHrs = (Date.now() - d.getTime()) / 3.6e6;
      if (ageHrs > 3) { st.textContent = 'No new reading for ' + Math.floor(ageHrs) + ' hours'; st.className = 'stale'; }
      else { st.textContent = ''; st.className = ''; }
    }
    if (s.chart_version !== version) { version = s.chart_version || ''; loadCharts(); }
    try { renderWeather(s.weather); } catch (e) { console.log('weather', e); }
    try { renderMetar(s.aviation); } catch (e) { console.log('metar', e); }
  } catch (e) {
    st.textContent = 'Display offline'; st.className = 'stale';
  }
}
show(0);
loadCharts();
refresh();
setInterval(refresh, 20 * 1000);   // often enough for a Tempest's live wind
// ---------------------------------------------------------------- air traffic screen
// Polls the Pi every 5 s only while this screen is showing. Between polls each
// aircraft is moved along its track once a second so the map stays smooth.
const TRAF = {lat: __TLAT__, lon: __TLON__, range: __TRANGE__, label: '__RLABEL__'};
const T_RANGES = [2.5, 5, 10, 25, 50];
const AIRPORTS = [['KROA', 37.3255, -79.9754], ['W91', 37.1086, -79.5925], ['KLYH', 37.3267, -79.2004],
                  ['W90', 36.9862, -79.7465], ['KMTV', 36.6303, -80.0184], ['KBCB', 37.2076, -80.4078]];
const getTraffic = window.getTraffic || (async () => (await fetch('/api/traffic', {cache: 'no-store'})).json());
const getDetails = window.getDetails || (async a => (await fetch(
  `/api/aircraft?hex=${a.hex}&cs=${encodeURIComponent(a.flight || '')}&type=${encodeURIComponent(a.type || '')}&cat=${encodeURIComponent(a.cat || '')}&lat=${a.lat}&lon=${a.lon}`, {cache: 'no-store'})).json());
var tRange = 10, tWx = false, tActive = false, tPoll = null, tTick = null;   // var: show() can run before this line
var tData = null, tFetched = 0, tSel = null, tGeo = null, tDetails = {}, tFilter = 'all';
const isHeli = a => /helicopter/i.test((a.cat || '') + ' ' + (a.typeName || ''));
const T_FILTERS = [['all', 'NEARBY'], ['commercial', 'COMMERCIAL'], ['private', 'PRIVATE'], ['military', 'MILITARY'], ['heli', 'HELO']];
const T_FN = {all: () => true, commercial: a => a.kind === 'commercial', private: a => a.kind === 'private',
              military: a => a.kind === 'military', heli: isHeli};
const tMatch = a => T_FN[tFilter](a);
// ---- helicopter / military alerts (every screen)
const ALERT = {nm: __ALERTNM__, heli: __ALERTHELI__, mil: __ALERTMIL__};
var tSeen = {};                                   // hex -> time it was acknowledged
const alerting = a => ALERT.nm > 0 && a.alt !== 'ground' && a.alt != null && a.dist <= ALERT.nm &&
                      ((ALERT.heli && isHeli(a)) || (ALERT.mil && a.kind === 'military'));
const unseen = a => !(tSeen[a.hex] && Date.now() - tSeen[a.hex] < 3 * 3600e3);
const markSeen = a => { tSeen[a.hex] = Date.now(); };
if (T_RANGES.includes(TRAF.range)) tRange = TRAF.range;

const ALT_STOPS = [[0, [255, 122, 26]], [2000, [255, 212, 0]], [5000, [95, 224, 95]], [12000, [38, 215, 232]],
                   [25000, [59, 123, 255]], [40000, [212, 92, 255]]];
function altColor(alt) {
  if (alt === 'ground' || alt == null) return '#a0a0a0';
  if (alt <= 0) return 'rgb(255,122,26)';
  for (let i = 1; i < ALT_STOPS.length; i++) {
    const [a1, c1] = ALT_STOPS[i - 1], [a2, c2] = ALT_STOPS[i];
    if (alt <= a2) { const f = (alt - a1) / (a2 - a1); return `rgb(${c1.map((v, k) => Math.round(v + (c2[k] - v) * f))})`; }
  }
  return 'rgb(212,92,255)';
}
const fmtAlt = a => a === 'ground' ? 'Ground' : a == null ? '---' :
  a >= 18000 ? 'FL' + String(Math.round(a / 100)).padStart(3, '0') : a.toLocaleString() + ' ft';
const fmtAltShort = a => a === 'ground' ? 'GND' : a == null ? '' :
  a >= 18000 ? 'FL' + Math.round(a / 100) : (Math.round(a / 100) * 100).toLocaleString() + "'";
const vArrow = vr => vr > 300 ? '▲' : vr < -300 ? '▼' : '';
const cmp16 = d => ['N','NNE','NE','ENE','E','ESE','SE','SSE','S','SSW','SW','WSW','W','WNW','NW','NNW'][Math.round(((d % 360) + 360) % 360 / 22.5) % 16];
const nmTxt = d => d < 10 ? d.toFixed(1) : Math.round(d);
const nameOf = a => a.flight || a.reg || a.hex.toUpperCase();
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));

function tGeometry() {
  const el = $('t-map'), W = el.clientWidth || innerWidth * .605, H = el.clientHeight || innerHeight;
  const R = Math.min(W, H) / 2 - 3.5 * innerHeight / 100;
  const pxPerNm = R / tRange, cosl = Math.cos(TRAF.lat * Math.PI / 180);
  const native = z => 256 * 2 ** z / (360 * 60 * cosl);
  const z = Math.max(3, Math.min(16, Math.floor(Math.log2(pxPerNm / native(0)))));
  const s = pxPerNm / native(z);
  const [cx, cy] = mercPx(TRAF.lat, TRAF.lon, z).map(v => v * s);
  return {W, H, R, z, s, cx, cy, pxPerNm,
    xy: (lat, lon) => { const [x, y] = mercPx(lat, lon, z); return [x * s - cx + W / 2, y * s - cy + H / 2]; }};
}
function tTiles(el, urlFor) {
  const g = tGeo, T = 256 * g.s, n = 2 ** g.z, ox = g.cx - g.W / 2, oy = g.cy - g.H / 2;
  let html = '';
  for (let ty = Math.floor(oy / T); ty <= Math.floor((oy + g.H) / T); ty++) {
    if (ty < 0 || ty >= n) continue;
    for (let tx = Math.floor(ox / T); tx <= Math.floor((ox + g.W) / T); tx++) {
      html += `<img src="${urlFor(g.z, ((tx % n) + n) % n, ty)}" style="left:${(tx * T - ox).toFixed(1)}px;top:${(ty * T - oy).toFixed(1)}px;width:${Math.ceil(T) + 1}px;height:${Math.ceil(T) + 1}px" alt="">`;
    }
  }
  el.innerHTML = html;
}
const imagery = (z, x, y) => `https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/${z}/${y}/${x}`;
const wxTile = (z, x, y) => `${IEM}/${z}/${x}/${y}.png?v=${Math.floor(Date.now() / 300000)}`;

function tLayout() {
  tGeo = tGeometry();
  tTiles($('t-base'), imagery);
  if (tWx) tTiles($('t-wx'), wxTile); else $('t-wx').innerHTML = '';
  $('t-range').innerHTML = T_RANGES.map(r => `<button data-r="${r}" class="${r === tRange ? 'on' : ''}">${r}</button>`).join('') +
    `<button class="wx ${tWx ? 'on' : ''}" data-wx="1">WX</button>`;
  tDraw();
}

// where each aircraft is right now, moved forward along its track since the last poll
function tNow(a) {
  const dt = Math.min(20, (Date.now() - tFetched) / 1000);
  if (!a.gs || a.trk == null || a.alt === 'ground' || dt <= 0) return [a.lat, a.lon];
  const d = a.gs * dt / 3600 / 60, t = a.trk * Math.PI / 180;
  return [a.lat + d * Math.cos(t), a.lon + d * Math.sin(t) / Math.cos(a.lat * Math.PI / 180)];
}
const PLANE = 'M0,-17 L2.6,-11 L2.6,-4 L16,4 L16,7.5 L2.6,3.5 L2,12 L6,15.5 L6,18 L0,16 L-6,18 L-6,15.5 L-2,12 L-2.6,3.5 L-16,7.5 L-16,4 L-2.6,-4 L-2.6,-11 Z';
// helicopter seen from above, nose up: body, tail boom, tail rotor, and a spinning two-blade main rotor
const HELI_BODY = 'M0,-10 C4.2,-10 4.8,-4 4.3,1 C3.9,4.2 2.2,6 0,6 C-2.2,6 -3.9,4.2 -4.3,1 C-4.8,-4 -4.2,-10 0,-10 Z ' +
                  'M-1.2,5 L1.2,5 L1.2,15 L-1.2,15 Z M-4.5,14.2 L4.5,14.2 L4.5,16.8 L-4.5,16.8 Z';
const HELI_ROTOR = '<g transform="translate(0,-3)"><g class="rotor">' +
  '<path d="M-20,-1.6 L20,-1.6 L20,1.6 L-20,1.6 Z M-1.6,-20 L1.6,-20 L1.6,20 L-1.6,20 Z" fill="#f2f6fa" fill-opacity=".9" stroke="#000" stroke-width="1.2"/>' +
  '<circle r="3" fill="#f2f6fa" stroke="#000" stroke-width="1.2"/></g></g>';

function tDraw() {
  if (!tGeo) return;
  const g = tGeo, H = innerHeight / 100, C = [g.W / 2, g.H / 2];
  let svg = '';
  // range rings and compass marks
  [0.5, 1].forEach(f => {
    const r = g.R * f;
    svg += `<circle class="ring" cx="${C[0]}" cy="${C[1]}" r="${r}"/>`;
    svg += `<text class="ringlbl" x="${C[0] + r * .707 + 6}" y="${C[1] - r * .707 - 6}">${tRange * f} NM</text>`;
  });
  [['N', 0], ['E', 90], ['S', 180], ['W', 270]].forEach(([l, d]) => {
    const t = d * Math.PI / 180, x = C[0] + (g.R + 2.2 * H) * Math.sin(t), y = C[1] - (g.R + 2.2 * H) * Math.cos(t);
    svg += `<text class="tick" x="${x}" y="${y}" text-anchor="middle" dominant-baseline="middle">${l}</text>`;
  });
  AIRPORTS.forEach(([id, la, lo]) => {
    const [x, y] = g.xy(la, lo);
    if (x < -50 || y < -50 || x > g.W + 50 || y > g.H + 50) return;
    svg += `<g transform="translate(${x},${y})"><circle r="${.9 * H}" fill="none" stroke="#8fe3ff" stroke-width="3"/>` +
           `<line x1="${-1.5 * H}" x2="${1.5 * H}" stroke="#8fe3ff" stroke-width="3" transform="rotate(-35)"/>` +
           `<text class="apt" x="${1.6 * H}" y="${-.9 * H}">${id}</text></g>`;
  });
  svg += `<circle class="home" cx="${C[0]}" cy="${C[1]}" r="${1.1 * H}"/><text class="homelbl" x="${C[0] + 1.8 * H}" y="${C[1] + 2.6 * H}">${esc(TRAF.label)}</text>`;

  const list = tData ? tData.aircraft : [];
  const shown = list.filter(a => a.dist <= tRange * 1.45);
  // label the closest aircraft first and skip any label that would land on top of another one
  const labelled = new Map(), boxes = [[C[0] - 1.5 * H, C[1] - 1.5 * H, C[0] + 6 * H, C[1] + 3.6 * H]];   // keep the house label clear
  const order = shown.filter(a => a.hex === tSel).concat(shown.filter(a => a.hex !== tSel && a.dist <= tRange && tMatch(a)));
  order.forEach(a => {
    const [x, y] = g.xy(...tNow(a)), w = Math.max(nameOf(a).length, 11) * 1.25 * H;
    const sides = x > g.W - 17 * H ? [-1] : [1, -1];          // right of the plane if there's room, else left
    for (const side of sides) {
      const bx = side > 0 ? x + 2.6 * H : x - 2.6 * H - w, box = [bx, y - 2.6 * H, bx + w, y + 2.5 * H];
      const hit = boxes.some(o => box[0] < o[2] && box[2] > o[0] && box[1] < o[3] && box[3] > o[1]);
      if (labelled.size < 16 && (!hit || (a.hex === tSel && side === sides[sides.length - 1]))) {
        labelled.set(a.hex, side); boxes.push(box); break;
      }
    }
  });
  // trails first so the planes draw on top
  shown.forEach(a => {
    if (!a.trail || a.trail.length < 2) return;
    const pts = a.trail.concat([tNow(a)]).map(p => g.xy(p[0], p[1]).map(v => v.toFixed(1)).join(',')).join(' ');
    const on = a.hex === tSel;
    svg += `<polyline points="${pts}" fill="none" stroke="${altColor(a.alt)}" stroke-width="${on ? 4 : 2.5}" stroke-opacity="${on ? .95 : .5}" stroke-linejoin="round"/>`;
  });
  shown.slice().reverse().forEach(a => {
    const [lat, lon] = tNow(a), [x, y] = g.xy(lat, lon);
    if (x < -40 || y < -40 || x > g.W + 40 || y > g.H + 40) return;
    const col = a.emergency ? '#ff2a2a' : altColor(a.alt), sel = a.hex === tSel, sc = (sel ? 1.25 : 1) * H / 11;
    const heli = /helicopter/i.test(a.cat + ' ' + a.typeName);
    svg += `<g class="ac${a.emergency ? ' emerg' : ''}" data-hex="${a.hex}" opacity="${tMatch(a) || sel || a.emergency ? 1 : .3}" transform="translate(${x.toFixed(1)},${y.toFixed(1)})">` +
      `<circle r="${4 * H}" fill="transparent"/>` +
      (sel ? `<circle class="sel-ring" r="${3.2 * H}"/>` : '') +
      (heli ? `<g transform="rotate(${a.trk || 0}) scale(${sc * 1.25})"><path d="${HELI_BODY}" fill="${col}" stroke="#000" stroke-width="1" transform="scale(1.5)"/>${a.alt === 'ground' ? HELI_ROTOR.replace(' class="rotor"', ' transform="rotate(45)"') : HELI_ROTOR}</g>`
            : `<path d="${PLANE}" fill="${col}" stroke="#000" stroke-width="1.6" transform="rotate(${a.trk || 0}) scale(${sc * 1.25})"/>`);
    if (labelled.has(a.hex)) {
      const lx = labelled.get(a.hex) * 2.6 * H, an = lx < 0 ? ' text-anchor="end"' : '';
      svg += `<text class="lbl1" x="${lx}" y="${-.4 * H}"${an}>${esc(nameOf(a))}</text>` +
             `<text class="lbl2" x="${lx}" y="${1.9 * H}"${an} fill="${col}">${fmtAltShort(a.alt)}${vArrow(a.vr)}${a.gs ? ' ' + Math.round(a.gs) + 'kt' : ''}</text>`;
    }
    svg += '</g>';
  });
  $('t-svg').innerHTML = svg;
}

function tRenderList() {
  const all = tData ? tData.aircraft.filter(a => a.dist <= tRange) : [];
  $('t-count').textContent = `${all.length} aircraft within ${tRange} NM`;
  $('t-seg').innerHTML = T_FILTERS.map(([k, label]) =>
    `<button data-f="${k}" class="${k === tFilter ? 'on' : ''}${k !== 'all' && k !== tFilter && tAlertsFor(k).length ? ' flash' : ''}">${label}<small>${tData ? all.filter(T_FN[k]).length : ''}</small></button>`).join('');
  const list = all.filter(tMatch), what = {all: 'aircraft', commercial: 'commercial flights', private: 'private aircraft', military: 'military aircraft', heli: 'helicopters'}[tFilter];
  const max = 9;
  $('t-rows').innerHTML = list.slice(0, max).map(a => `
    <div class="trow2${a.emergency ? ' em' : ''}${a.hex === tSel ? ' sel' : ''}" data-hex="${a.hex}">
      <div class="bar" style="background:${a.emergency ? '#ff2a2a' : altColor(a.alt)}"></div>
      <div><div class="c1">${esc(nameOf(a))}<small>${esc(a.type || '')}</small></div>
        <div class="c2">${esc(a.airline || a.typeName || a.cat || '')}</div></div>
      <div><div class="r1">${fmtAltShort(a.alt) || '---'} ${vArrow(a.vr)}</div>
        <div class="r2">${nmTxt(a.dist)} NM ${cmp16(a.brg)}</div></div>
    </div>`).join('') +
    (list.length > max ? `<div id="t-more">+ ${list.length - max} more on the map</div>` : '') +
    (!list.length && tData ? `<div id="t-empty">No ${what} within ${tRange} NM right now.<br>Try a wider range.</div>` : '');
  // alert banner: emergencies first, then anything low and close overhead
  const em = (tData ? tData.aircraft : []).find(a => a.emergency);
  const over = all.find(a => a.dist <= 2 && a.alt !== 'ground' && a.alt != null && a.alt < 10000);
  const al = $('t-alert');
  if (em) { al.className = 'tbox emerg'; al.textContent = `⚠ EMERGENCY ${em.squawk ? 'SQUAWK ' + em.squawk : ''} · ${nameOf(em)} · ${nmTxt(em.dist)} NM ${cmp16(em.brg)}`; }
  else if (over) { al.className = 'tbox over'; al.textContent = `✈ Overhead now: ${nameOf(over)} · ${fmtAlt(over.alt)} · ${nmTxt(over.dist)} NM`; }
  else al.className = 'tbox';
  if (tData) {
    const src = tData.source === 'RECEIVER' ? 'Own ADS-B receiver' : (tData.source || 'no feed');
    $('t-src').textContent = `${new Date(tData.time * 1000).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit', second: '2-digit'})} · ${src}`;
  }
  if (tSel) tRenderDetail();
}

function tRenderDetail() {
  const a = tData && tData.aircraft.find(p => p.hex === tSel), d = tDetails[tSel] || {}, last = tDetails[tSel + ':last'];
  const p = a || last;
  if (!p) { tClose(); return; }
  if (a) tDetails[tSel + ':last'] = a;
  const ph = d.photo;
  const r = d.route;
  const ap = (x, cls) => `<div class="ap ${cls}"><b>${esc(x.iata || x.icao)}</b><span>${esc(x.city || x.name)}</span></div>`;
  const vr = p.vr == null ? '---' : Math.abs(p.vr) < 100 ? 'Level' : `${p.vr > 0 ? '▲' : '▼'} ${Math.abs(Math.round(p.vr / 10) * 10).toLocaleString()}<i>fpm</i>`;
  $('t-detail').innerHTML = `
    <div class="dphoto">${ph ? `<img src="${esc(ph.src)}" alt="" referrerpolicy="no-referrer" onerror="this.parentNode.classList.add('bad')"><div class="credit">${ph.stock ? '' : 'Photo: '}${ph.by ? '© ' + esc(ph.by) + ' / ' : ''}${esc(ph.site || 'Planespotters.net')}${ph.license ? ' · ' + esc(ph.license) : ''}</div>`
      : `<div class="none"><svg viewBox="-20 -20 40 40" width="70"><path d="${PLANE}" fill="#2a3e52"/></svg>${'loading' in d ? 'Looking for a photo…' : 'No photo available'}</div>`}
      <div class="dclose" id="t-close">✕</div></div>
    ${ph && ph.stock ? `<div class="typical">Typical ${esc(ph.label || p.type)} photo \u00B7 not this exact aircraft</div>` : ''}
    <div class="dbody">
      <div><div class="dtitle"><b style="color:${p.emergency ? '#ff4d4d' : '#fff'}">${esc(nameOf(p))}</b>${p.reg && p.reg !== p.flight ? `<span class="reg">${esc(p.reg)}</span>` : ''}</div>
        <div class="dsub">${esc([p.airline || (r && r.airline), p.typeName || (d.info && d.info.typeName) || p.type || p.cat].filter(Boolean).join(' · ') || 'Aircraft ' + p.hex.toUpperCase())}</div></div>
      ${r && r.from && r.to ? `<div class="droute">${ap(r.from, 'from')}<div class="arrow">→</div>${ap(r.to, 'to')}</div>`
        : `<div class="droute none">${'loading' in d ? 'Looking up the route…' : p.squawk === '1200' ? 'VFR flight · no flight plan filed'
            : p.kind === 'private' ? 'Private flight · route not public' : 'Route not published'}</div>`}
      <div class="dgrid">
        <div><small>ALTITUDE</small><b style="color:${altColor(p.alt)}">${fmtAlt(p.alt)}</b></div>
        <div><small>VERTICAL</small><b>${vr}</b></div>
        <div><small>SPEED${p.gs != null ? ' \u00B7 ' + Math.round(p.gs) + ' KT' : ''}</small><b>${p.gs != null ? Math.round(p.gs * 1.15078) + '<i>mph</i>' : '---'}</b></div>
        <div><small>HEADING</small><b>${p.trk != null ? Math.round(p.trk) + '°<i>' + cmp16(p.trk) + '</i>' : '---'}</b></div>
        <div><small>FROM ${esc(TRAF.label)}</small><b>${nmTxt(p.dist)}<i>NM ${cmp16(p.brg)}</i></b></div>
        <div><small>SQUAWK</small><b style="color:${p.emergency ? '#ff4d4d' : '#fff'}">${esc(p.squawk || '---')}${p.emergency ? '<i>EMERG</i>' : ''}</b></div>
      </div>
      ${a ? '' : '<div class="dgone">Out of range — showing the last position seen</div>'}
    </div>`;
  $('t-close').addEventListener('click', e => { e.stopPropagation(); tClose(); });
}
function tAlertsFor(k) {   // unacknowledged helicopters / military planes that belong under tab k
  return (tData ? tData.aircraft : []).filter(a => alerting(a) && unseen(a) && T_FN[k](a) &&
    ((k === 'heli' && isHeli(a)) || (k === 'military' && a.kind === 'military')));
}
async function tSelect(hex) {
  tSel = hex; touched();
  const sa = tData && tData.aircraft.find(p => p.hex === hex); if (sa) markSeen(sa);
  $('t-panel').classList.add('detail');
  const a = tData.aircraft.find(p => p.hex === hex);
  if (!tDetails[hex]) {
    tDetails[hex] = {loading: true};
    tRenderDetail(); tDraw();
    try { tDetails[hex] = await getDetails(a); } catch (e) { tDetails[hex] = {}; }
    if (tSel === hex) tRenderDetail();
  } else { tRenderDetail(); tDraw(); }
  tDraw();
}
function tClose() { tSel = null; $('t-panel').classList.remove('detail'); tRenderList(); tDraw(); }

async function tRefresh() {
  try {
    tData = await getTraffic(); tFetched = Date.now();
    $('t-msg').style.display = tData.error && !tData.aircraft.length ? 'block' : 'none';
  } catch (e) { $('t-msg').style.display = 'block'; }
  tRenderList(); tDraw(); checkAlerts();
}
function startTraffic() {
  if (tActive) return;
  tActive = true;
  tLayout(); tRefresh();
  tPoll = setInterval(tRefresh, 5000);
  tTick = setInterval(tDraw, 1000);
}
function stopTraffic() {
  if (!tActive) return;
  tActive = false;
  clearInterval(tPoll); clearInterval(tTick);
  $('t-base').innerHTML = ''; $('t-wx').innerHTML = '';
  if (tSel) tClose();
}
$('t-range').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  e.stopPropagation(); touched();
  if (b.dataset.wx) tWx = !tWx; else tRange = +b.dataset.r;
  tLayout(); tRenderList();
});
$('t-svg').addEventListener('click', e => {
  const g = e.target.closest('.ac'); if (!g) return;
  e.stopPropagation(); tSelect(g.dataset.hex);
});
$('t-seg').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  e.stopPropagation(); touched();
  tFilter = b.dataset.f;
  if (tFilter === 'heli' || tFilter === 'military') tAlertsFor(tFilter).forEach(markSeen);
  tRenderList(); tDraw();
});
$('t-rows').addEventListener('click', e => {
  const r = e.target.closest('.trow2'); if (!r) return;
  e.stopPropagation(); tSelect(r.dataset.hex);
});
addEventListener('resize', () => { if (tActive) tLayout(); });

function checkAlerts() {
  const box = $('alert-pop');
  const list = (tData ? tData.aircraft : []).filter(a => alerting(a) && unseen(a)).sort((x, y) => x.dist - y.dist);
  if (SCREENS[idx] === 'traffic' || !list.length) { box.classList.remove('show'); box.dataset.hex = ''; return; }
  const a = list[0], heli = isHeli(a), mil = a.kind === 'military';
  box.dataset.hex = a.hex;
  $('ap-icon').innerHTML = heli
    ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0})"><path d="${HELI_BODY}" fill="#fff" transform="scale(1.5)"/>` +
      `<g transform="translate(0,-3)"><g class="rotor"><path d="M-20,-1.6 L20,-1.6 L20,1.6 L-20,1.6 Z M-1.6,-20 L1.6,-20 L1.6,20 L-1.6,20 Z" fill="#fff"/></g></g></g></svg>`
    : `<svg viewBox="-24 -24 48 48"><circle r="21" fill="none" stroke="#fff" stroke-width="3"/>` +
      `<path d="M0,-17 L4,-5.5 L16.2,-5.3 L6.5,2 L10,13.8 L0,6.8 L-10,13.8 L-6.5,2 L-16.2,-5.3 L-4,-5.5 Z" fill="#fff"/></svg>`;
  $('ap-title').textContent = (mil && heli ? 'MILITARY HELICOPTER' : heli ? 'HELICOPTER' : 'MILITARY AIRCRAFT') + ' NEARBY';
  $('ap-name').textContent = nameOf(a);
  $('ap-model').textContent = [(a.typeName || a.type || '').replace(/ helicopter$/i, ''), a.airline].filter(Boolean).join(' \u00B7 ');
  $('ap-info').innerHTML = [[`FROM ${esc(TRAF.label)}`, `${nmTxt(a.dist)}<i> NM ${cmp16(a.brg)}</i>`],
    ['ALTITUDE', a.alt >= 18000 ? fmtAltShort(a.alt) : (a.alt || 0).toLocaleString() + '<i> ft</i>'],
    ['SPEED', a.gs ? Math.round(a.gs * 1.15078) + '<i> mph</i>' : '---']]
    .map(([k, v]) => `<div><small>${k}</small><b>${v}</b></div>`).join('');
  $('ap-more').textContent = list.length > 1 ? `+${list.length - 1} more` : '';
  // direction of travel, and whether it is closing on the house
  if (a.trk != null) {
    const toHome = (a.brg + 180) % 360, off = Math.abs(((a.trk - toHome) % 360 + 540) % 360 - 180);
    $('ap-arrow').innerHTML = `<svg viewBox="-24 -24 48 48"><circle r="22" fill="rgba(0,0,0,.25)" stroke="#fff" stroke-width="2"/>` +
      `<text y="-14.5" text-anchor="middle" font-size="7" font-weight="700" fill="#fff">N</text>` +
      `<path d="M0,-15 L8,8 L0,3 L-8,8 Z" fill="#fff" transform="rotate(${a.trk})"/></svg>`;
    $('ap-hdg').textContent = `Heading ${cmp16(a.trk)}`;
    $('ap-rel').textContent = off < 45 ? `\u25B6 Toward ${TRAF.label}` : off > 135 ? `Moving away from ${TRAF.label}` : `Passing by ${TRAF.label}`;
    $('alert-pop').querySelector('.ap-dir').style.display = '';
  } else $('alert-pop').querySelector('.ap-dir').style.display = 'none';
  box.classList.add('show');
}
async function alertPoll() {   // keeps watching while other screens are showing
  if (tActive || ALERT.nm <= 0) return;
  try { tData = await getTraffic(); tFetched = Date.now(); } catch (e) { return; }
  checkAlerts();
}
setInterval(alertPoll, 15000); setTimeout(alertPoll, 3000);
$('alert-pop').addEventListener('click', e => {
  e.stopPropagation(); touched();
  const hex = $('alert-pop').dataset.hex, a = tData && tData.aircraft.find(p => p.hex === hex);
  if (e.target.closest('#ap-x')) { if (a) markSeen(a); checkAlerts(); return; }
  if (!a) return;
  show(SCREENS.indexOf('traffic'));
  if (tRange < a.dist) { tRange = T_RANGES.find(r => r >= a.dist) || 50; tLayout(); }
  tSelect(hex);
});

setTimeout(() => location.reload(), 24 * 3600 * 1000);  // keep the browser fresh
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path.split("?")[0] == "/api/exit-kiosk":
            self._send(200, "text/plain", b"closing")
            # close the full-screen browser so the desktop shows; a reboot brings the display back
            threading.Timer(0.5, lambda: subprocess.run(["pkill", "-f", "chromium"], check=False)).start()
        else:
            self._send(404, "text/plain", b"not found")

    def do_GET(self):
        path = self.path.split("?")[0]
        m = re.fullmatch(r"/chart/(week|month|year)\.gif", path)
        if path == "/":
            page = (PAGE.replace("__RESET__", str(RETURN_TO_DEFAULT_MIN))
                        .replace("__CYCLE__", str(AUTO_CYCLE_SEC))
                        .replace("__WLAT__", str(WEATHER_LAT)).replace("__WLON__", str(WEATHER_LON))
                        .replace("__WPLACE__", WEATHER_PLACE.replace("'", ""))
                        .replace("__RZOOM__", str(RADAR_ZOOM))
                        .replace("__RLAT__", str(RADAR_LAT)).replace("__RLON__", str(RADAR_LON))
                        .replace("__RLABEL__", RADAR_LABEL.replace("'", ""))
                        .replace("__TRANGE__", str(TRAFFIC_RANGE_NM))
                        .replace("__ALERTNM__", str(ALERT_RANGE_NM))
                        .replace("__ALERTHELI__", "true" if ALERT_HELICOPTERS else "false")
                        .replace("__ALERTMIL__", "true" if ALERT_MILITARY else "false")
                        .replace("__TLAT__", str(TRAFFIC_LAT)).replace("__TLON__", str(TRAFFIC_LON)))
            self._send(200, "text/html; charset=utf-8", page.encode())
        elif path == "/api/status":
            with _lock:
                st = dict(_status)
            try:
                st["weather"] = merge_station(st.get("weather"))
            except Exception as e:
                print(f"station merge failed: {e}", flush=True)
            body = json.dumps(st).encode()
            self._send(200, "application/json", body)
        elif path == "/api/traffic":
            self._send(200, "application/json", json.dumps(get_traffic()).encode())
        elif path == "/api/aircraft":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            g = lambda k: (q.get(k) or [""])[0]
            try:
                lat, lon = float(g("lat") or 0), float(g("lon") or 0)
            except ValueError:
                lat = lon = 0
            hexid = re.sub(r"[^0-9a-f]", "", g("hex").lower())[:6]
            cs = re.sub(r"[^0-9A-Za-z]", "", g("cs"))[:8]
            typ = re.sub(r"[^0-9A-Za-z]", "", g("type"))[:5]
            cat = re.sub(r"[^A-Za-z ]", "", g("cat"))[:20]
            self._send(200, "application/json", json.dumps(get_aircraft_details(hexid, cs, lat, lon, typ, cat)).encode())
        elif re.fullmatch(r"/stock/[A-Za-z0-9_]+\.(jpg|png)", path) and (STOCK_DIR / path[7:]).exists():
            self._send(200, "image/png" if path.endswith(".png") else "image/jpeg", (STOCK_DIR / path[7:]).read_bytes(),
                       cache="max-age=604800")
        elif m and chart_file(m.group(1)).exists():
            self._send(200, "image/gif", chart_file(m.group(1)).read_bytes())
        else:
            self._send(404, "text/plain", b"not found")

    def _send(self, code, ctype, body, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    global _status
    if STATUS_FILE.exists():  # show the last reading right away after a reboot
        try:
            _status = json.loads(STATUS_FILE.read_text())
        except Exception:
            pass
    station_load()
    threading.Thread(target=updater_loop, daemon=True).start()
    threading.Thread(target=stock_prefetch_loop, daemon=True).start()
    if STATION_PORT:
        try:
            st_srv = ThreadingHTTPServer(("0.0.0.0", STATION_PORT), StationHandler)
            threading.Thread(target=st_srv.serve_forever, daemon=True).start()
            print(f"Weather station receiver listening on port {STATION_PORT}", flush=True)
        except OSError as e:
            print(f"Couldn't start the station receiver on port {STATION_PORT}: {e}", flush=True)
    if TEMPEST_UDP_PORT:
        def run_udp():
            try:
                tempest_udp_loop()
            except OSError as e:
                print(f"Couldn't listen for a Tempest hub on port {TEMPEST_UDP_PORT}: {e}", flush=True)
        threading.Thread(target=run_udp, daemon=True).start()
    if TEMPEST_TOKEN and TEMPEST_STATION_ID:
        threading.Thread(target=tempest_cloud_loop, daemon=True).start()
    print(f"Lake display running at http://localhost:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


def stock_check():
    """python3 lakewatch.py --stock  : build the stock photo bank now and report on each model."""
    titles = sorted(set(STOCK_ARTICLES.values()))
    ok = 0
    for i, title in enumerate(titles, 1):
        name = _stock_name(title)
        (STOCK_DIR / (name + ".none")).unlink(missing_ok=True)
        rec = stock_record(title)
        ok += bool(rec)
        print(f"{i:3}/{len(titles)}  {'OK  ' if rec else 'NONE'}  {title}" + (f"  ({rec['license']})" if rec else ""), flush=True)
        time.sleep(0.5)
    print(f"\n{ok} of {len(titles)} models have a stock photo.")


if __name__ == "__main__":
    import sys
    if "--stock" in sys.argv:
        stock_check()
    else:
        main()
