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

import base64
import hashlib
import hmac
import secrets
import json
import math
import re
import subprocess
import threading
import time
from zoneinfo import ZoneInfo
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeout
import socket

_getaddrinfo = socket.getaddrinfo


V4_FIRST_HOSTS = {"raw.githubusercontent.com"}


def _getaddrinfo_v4_first(host, *args, **kw):
    """For GitHub's file server, try IPv4 addresses before IPv6. Python tries each address in turn and
    waits out the full timeout on each one, so half-working IPv6 can stall a download for a minute.
    Every other site connects the normal way."""
    res = _getaddrinfo(host, *args, **kw)
    if host in V4_FIRST_HOSTS:
        res = sorted(res, key=lambda r: r[0] != socket.AF_INET)
    return res


socket.getaddrinfo = _getaddrinfo_v4_first

# ---------------------------------------------------------------- settings ---
SITE = "http://www.smithmountainlakelevel.com"
WATER_TEMP_URL = "https://www.sml.today/data.js"   # water temperature backup (one sml.today sensor)
# Water temperature, first choice: the marina sensors behind sml.plus / lakelevels.org (SML+).
# currenttemps.php = latest reading per sensor; water_temp_data.php = hourly history (for the trend).
SMLPLUS_TEMPS_URL = "https://app.sml.plus/sml/data/currenttemps.php"
SMLPLUS_HISTORY_URL = "https://app.sml.plus/sml/data/water_temp_data.php?days=1"
LAKE_TZ = ZoneInfo("America/New_York")
WATER_TEMP_MAX_AGE_H = 3    # older than this counts as stale (same 3 hours the screens use)
WEATHER_LAT, WEATHER_LON = 37.2318, -79.8106          # Hardy, VA (weather screen)
WEATHER_PLACE = "Hardy, VA"
METAR_STATION = "KROA"                                # airport for the METAR/TAF screen (Roanoke)
RADAR_ZOOM = 8                                        # radar screen zoom: 7 = wide region ... 10 = close-up
RADAR_LAT, RADAR_LON = 37.19986, -79.77435            # radar map is centered on the red dot here
RADAR_LABEL = "STB"                                   # name shown next to the red dot
TRAFFIC_LAT, TRAFFIC_LON = RADAR_LAT, RADAR_LON         # air traffic screen is centered on the house
TRAFFIC_RANGE_NM = 25                                 # starting range for the air traffic screen (2.5, 5, 10, 25 or 50)
TRAFFIC_MAX_NM = 50                                   # farthest aircraft fetched
ALERT_RANGE_NM = 25            # pop-up on every screen when a helicopter or military aircraft is this close (0 = off)
ALERT_HELICOPTERS = True
ALERT_MILITARY = True
LOCAL_ADSB_URL = ""            # optional: an ADS-B receiver on the Pi, e.g. "http://localhost/tar1090/data/aircraft.json"
FULL_POND_FT = 795.00          # Smith Mountain Lake normal full pond (AEP)
LEESVILLE_FULL_FT = 613.00     # Leesville Lake normal full pond (AEP)
FLOW_CHECK_MIN = 15            # Project Flow screen: how often to ask USGS and AEP for new numbers
USGS_API_KEY = ""              # optional, free from api.waterdata.usgs.gov (put it in local_settings.py)
FIXED_DOCK_FT = 797.00         # chart line: water this high reaches fixed docks
RECORD_LOW_FT, RECORD_LOW_YEAR = 787.60, 1970   # lowest level on record (shown on the chart screen)
CHECK_EVERY_MIN = 10           # the site itself updates about once an hour
AUTO_CYCLE_SEC = 0             # flip to the next screen on its own every N seconds (0 = only when tapped)
RETURN_TO_DEFAULT_MIN = 10     # go back to the first (weather) screen this many minutes after the last tap (0 = never)
PORT = 8080
STATION_PORT = 8081            # Ecowitt gateway "Customized" upload port (see README)
STATION_STALE_MIN = 10         # treat the station as offline if nothing arrives for this long
STATION_ELEVATION_FT = 860     # STB: ground ~851 ft (USGS) + pole; None = use Open-Meteo's elevation for Hardy
TEMPEST_UDP_PORT = 50222       # Tempest hub's local broadcasts (no account needed); 0 = off
TEMPEST_MULTICAST_GROUP = ""   # leave blank unless a Tempest hub is found to send to a multicast group address
TEMPEST_TOKEN = ""             # optional: Tempest personal access token, for official rain totals and a cloud backup
TEMPEST_STATION_ID = ""        # optional: the Tempest station ID number that goes with the token
DATA_DIR = Path(__file__).resolve().parent / "data"
PHONE_PORT = 8090             # phone app (iPhone home-screen web app); 0 = off
PHONE_PIN = ""                # PIN to open the phone app; required before turning on access from outside the house
USER_AGENT = "Lakewatch/1.2 (+https://github.com/mdlong754/lakewatch)"   # Planespotters requires a contact URL here
# Private settings (PIN, tokens) go in local_settings.py next to this file, e.g.
#   PHONE_PIN = "2580"
# That file is never replaced by update.sh, so these survive updates.
_LOCAL = Path(__file__).resolve().parent / "local_settings.py"
if _LOCAL.exists():
    exec(_LOCAL.read_text())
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


LEVEL_HISTORY_FILE = DATA_DIR / "level_history.json"
LEVEL_HISTORY_DAYS = 400       # keep a little over a year for the 1Y chart and "this year's" low/high
_history_lock = threading.Lock()


# Starter history so the chart screen isn't empty while the Pi collects its own readings.
# The Pi's own readings take over each range once they cover it.
SEED_LEVELS = [   # (first reading, seconds between readings, levels): traced from lakelevels.org's 1Y, 30D, 7D and 1D charts, Dec 14, 2026
    (1765756800, 21600, [   # Dec 14, 2025 on, every 6 hours
        792.47, 792.50, 792.34, 792.20, 791.87, 791.87, 791.88, 791.72, 791.55, 791.46, 791.41, 791.64, 791.62, 791.60,
        791.55, 791.52, 791.57, 791.70, 791.88, 791.96, 792.01, 792.06, 792.06, 792.06, 792.09, 792.11, 792.36, 792.40,
        792.48, 792.51, 792.53, 792.23, 792.04, 791.59, 791.65, 791.71, 791.80, 791.85, 791.85, 791.87, 791.88, 791.98,
        792.04, 792.01, 791.97, 791.92, 791.88, 791.85, 792.01, 792.03, 792.06, 792.02, 791.99, 791.74, 791.70, 791.62,
        791.71, 791.80, 792.08, 792.16, 792.36, 792.36, 792.36, 792.09, 791.95, 792.06, 792.04, 792.01, 792.03, 792.04,
        792.23, 792.28, 792.34, 792.29, 792.25, 792.08, 792.11, 792.16, 792.16, 792.16, 792.16, 792.16, 792.15, 791.83,
        791.53, 791.53, 791.54, 791.55, 791.55, 791.55, 791.24, 791.08, 791.22, 791.36, 791.53, 791.63, 791.69, 791.66,
        791.64, 791.62, 791.53, 791.47, 791.38, 791.40, 791.45, 791.35, 791.27, 791.20, 791.28, 791.45, 791.62, 791.78,
        791.99, 792.08, 792.08, 792.02, 791.95, 791.86, 791.81, 791.55, 791.44, 791.31, 791.41, 791.47, 791.62, 791.70,
        791.81, 791.97, 792.08, 792.18, 792.06, 791.85, 791.88, 791.90, 792.04, 792.11, 792.25, 792.24, 792.23, 792.17,
        792.15, 792.08, 792.04, 791.99, 791.99, 791.99, 791.99, 791.93, 791.85, 791.74, 791.67, 791.50, 791.26, 790.89,
        791.02, 791.12, 791.34, 791.43, 791.57, 791.63, 791.67, 791.55, 791.52, 791.45, 791.52, 791.59, 791.59, 791.59,
        791.24, 791.31, 791.40, 791.59, 791.69, 791.78, 791.76, 791.73, 791.68, 791.66, 791.57, 791.46, 791.29, 791.23,
        791.19, 791.34, 791.46, 791.67, 791.67, 791.67, 791.29, 791.31, 791.36, 791.38, 791.40, 791.27, 791.22, 790.89,
        790.90, 790.92, 790.95, 790.96, 790.78, 790.88, 791.01, 791.12, 791.19, 791.24, 791.25, 791.27, 791.28, 791.29,
        791.31, 791.20, 791.01, 791.08, 791.13, 791.19, 791.14, 791.05, 791.06, 791.08, 791.15, 791.19, 791.26, 791.19,
        791.12, 791.08, 791.06, 791.06, 790.94, 790.77, 790.73, 790.71, 790.99, 790.99, 790.98, 790.96, 790.94, 790.92,
        790.74, 790.40, 790.23, 790.08, 790.49, 790.52, 790.59, 790.60, 790.61, 790.70, 790.75, 791.05, 791.09, 791.15,
        791.21, 791.24, 791.34, 791.34, 791.34, 790.61, 790.14, 790.38, 790.51, 790.71, 790.89, 791.03, 791.01, 790.91,
        790.71, 790.71, 790.71, 790.87, 790.91, 791.01, 791.17, 791.33, 791.36, 791.38, 791.45, 791.51, 791.59, 791.86,
        792.01, 792.18, 792.10, 791.99, 791.94, 791.90, 792.02, 792.02, 792.01, 791.59, 791.27, 791.33, 791.37, 791.47,
        791.54, 791.60, 791.80, 791.87, 792.04, 792.04, 792.04, 792.02, 792.01, 792.29, 792.40, 792.53, 792.60, 792.64,
        792.99, 792.99, 792.99, 792.86, 792.78, 792.50, 792.39, 792.22, 792.05, 791.92, 792.08, 792.14, 792.25, 792.25,
        792.25, 792.18, 792.23, 792.34, 792.28, 792.22, 792.02, 791.92, 791.90, 791.95, 792.01, 792.05, 792.08, 792.16,
        792.16, 792.16, 792.22, 792.25, 792.48, 792.48, 792.48, 792.35, 792.25, 792.36, 792.40, 792.50, 792.51, 792.51,
        792.30, 792.33, 792.39, 792.40, 792.41, 792.14, 792.01, 791.99, 792.08, 792.20, 792.45, 792.60, 792.71, 792.74,
        792.79, 792.89, 792.95, 793.18, 793.22, 793.30, 793.25, 793.21, 793.27, 793.27, 793.27, 793.01, 792.78, 792.83,
        792.85, 792.92, 792.89, 792.86, 792.78, 792.74, 793.00, 793.00, 793.00, 792.94, 792.90, 792.81, 793.02, 793.32,
        793.44, 793.53, 793.49, 793.61, 793.81, 793.81, 793.81, 793.32, 793.17, 792.86, 792.88, 792.90, 793.03, 793.09,
        793.28, 793.28, 793.28, 793.12, 793.04, 793.23, 793.18, 793.13, 792.96, 792.86, 793.20, 793.20, 793.20, 793.11,
        793.06, 792.92, 792.99, 793.11, 793.21, 793.30, 793.23, 793.30, 793.44, 793.43, 793.42, 793.22, 793.13, 792.78,
        792.80, 792.83, 792.94, 793.00, 792.99, 793.03, 793.09, 793.12, 793.14, 793.04, 792.98, 792.88, 792.95, 793.00,
        793.42, 793.42, 793.42, 793.32, 793.23, 793.00, 792.92, 792.76, 792.95, 793.13, 793.13, 793.13, 792.51, 792.43,
        792.34, 792.48, 792.55, 792.69, 792.67, 792.64, 792.55, 792.50, 792.50, 792.67, 792.93, 792.93, 792.93, 793.00,
        793.05, 793.13, 793.08, 793.04, 792.86, 792.83, 792.76, 792.83, 792.90, 792.90, 792.90, 791.94, 791.93, 791.92,
        792.14, 792.25, 792.55, 792.54, 792.53, 792.26, 792.09, 792.16, 792.21, 792.29, 792.29, 792.29, 792.04, 792.18,
        792.43, 792.50, 792.57, 792.48, 792.43, 792.32, 792.17, 792.02, 791.63, 791.45, 791.57, 791.69, 791.83, 791.84,
        791.85, 791.20, 791.25, 791.31, 791.39, 791.45, 791.48, 791.41, 791.31, 791.50, 791.64, 791.76, 791.78, 791.81,
        791.83, 791.85, 791.81, 791.79, 791.74, 791.52, 791.29, 791.33, 791.34, 791.40, 791.01, 790.56, 790.56, 790.56,
        790.56, 790.87, 791.31, 791.32, 791.33, 791.26, 791.21, 791.15, 791.06, 790.99, 790.75, 790.84, 791.01, 791.25,
        791.47, 791.66, 791.65, 791.62, 791.58, 791.53, 791.43, 791.38, 791.22, 790.92, 790.56, 790.08, 789.82, 789.86,
        789.99, 790.17, 790.31, 790.40, 790.38, 790.45, 790.57, 790.57, 790.57, 790.50, 790.47, 790.42, 790.35, 790.29,
        790.63, 790.62, 790.61, 790.46, 790.31, 790.18, 790.12, 790.22, 790.24, 790.26, 790.27, 790.28, 790.31, 790.31,
        790.31, 790.40, 790.45, 790.56, 790.46, 790.31, 790.36, 790.40, 790.57, 790.63, 790.75, 790.75, 790.75, 790.63,
        790.58, 790.47, 790.46, 790.45, 790.50, 790.52, 790.07, 790.13, 790.21, 790.20, 790.19, 789.66, 789.70, 789.75,
        789.84, 789.89, 789.89, 789.87, 789.84, 789.88, 789.91, 790.03, 790.09, 790.21, 790.26, 790.31, 790.15, 790.21,
        790.35, 790.35, 790.35, 790.28, 790.24, 790.15, 790.22, 790.31, 790.34, 790.36, 790.10, 790.14, 790.21, 790.20,
        790.19, 789.58, 789.62, 789.70, 790.03, 790.29, 790.54, 790.50, 790.43, 790.46, 790.49, 790.70, 790.76, 790.92,
        790.98, 791.05, 791.03, 791.03, 790.99, 790.98, 790.96, 791.00, 791.03, 791.03, 791.02, 791.01, 791.01, 791.01,
        790.99, 790.99, 790.98, 790.97, 790.96, 790.77, 790.79, 790.84, 790.83, 790.82, 790.73, 790.70, 790.71, 790.77,
        790.84, 790.84, 790.84, 790.71, 790.74, 790.78, 790.70, 790.64, 790.38, 790.32, 790.22, 790.39, 790.50, 790.50,
        790.48, 790.43, 790.50, 790.56, 790.49, 790.43, 790.31, 790.31, 790.31, 790.42, 790.47, 790.47, 790.37, 790.26,
        790.36, 790.42, 790.29, 790.38, 790.49, 790.49, 790.49, 790.40, 790.36, 790.29, 790.30, 790.31, 790.40, 790.39,
        790.38, 790.23, 790.10, 790.26, 790.28, 790.33, 790.26, 790.19, 790.12, 790.08, 790.28, 790.27, 790.26, 789.96,
        789.80, 789.87, 789.97, 790.08, 790.16, 790.21, 790.03, 790.01, 789.98, 790.03, 790.07, 790.12, 790.07, 790.00,
        789.95, 789.91, 790.05, 790.04, 790.03, 789.69, 789.37, 789.51, 789.58, 790.00, 790.01, 790.03, 790.02, 790.01,
        790.01, 790.02, 790.03, 790.03, 790.03, 790.00, 789.96, 789.89, 789.92, 789.94, 789.77, 789.73, 789.66, 789.69,
        789.72, 789.73, 789.67, 789.54, 789.56, 789.58, 789.69, 789.73, 789.33, 789.34, 789.35, 789.45, 789.51, 789.72,
        789.72, 789.73, 789.64, 789.58, 789.72, 789.68, 789.63, 789.42, 789.26, 788.93, 789.03, 789.23, 789.29, 789.35,
        789.24, 789.33, 789.52, 789.52, 789.52, 789.43, 789.38, 789.31, 789.45, 789.61, 789.62, 789.63, 789.33, 789.42,
        789.54, 789.68, 789.77, 789.86, 789.86, 789.87, 789.88, 789.89, 789.89, 789.79, 789.61, 789.62, 789.63, 789.72,
        789.75, 789.84, 789.84, 789.84, 789.70, 789.63, 789.80, 789.70, 789.58, 789.28, 789.12, 789.33, 789.49, 789.70,
        789.77, 789.82, 789.80, 789.78, 789.75, 789.66, 789.59, 789.17, 789.24, 789.37, 789.56, 789.73, 789.98, 789.97,
        789.96, 789.96, 789.96, 789.94, 789.93, 789.86, 789.90, 789.94, 789.87, 789.82, 789.65, 789.67, 789.70, 789.88,
        790.00, 790.00, 789.77, 789.40, 789.51, 789.59, 790.00, 790.04, 790.12, 790.16, 790.21, 790.22, 790.21, 790.19,
        790.17, 790.15, 790.11, 790.08, 790.01, 790.07, 790.14, 790.14, 790.14, 789.61, 789.68, 789.77, 789.94, 790.05,
        790.14, 790.12, 790.10, 790.05, 790.01, 790.03, 790.08, 790.19, 790.19, 790.19, 789.91, 789.97, 790.12, 790.12,
        790.12, 789.91, 789.80, 790.03, 790.13, 790.24, 790.24, 790.24, 790.31, 790.31, 790.31, 790.25, 790.21, 790.26,
        790.29, 790.35, 790.38, 790.40, 790.40, 790.27, 790.01, 790.17, 790.31, 790.31, 790.27, 790.19, 790.29, 790.40,
        790.39, 790.38, 790.14, 790.08, 790.01, 790.14, 790.21, 790.21, 790.24, 790.29, 790.29, 790.29, 790.24, 790.22,
        790.17, 790.22, 790.26, 790.40, 790.39, 790.38, 789.98, 789.61, 789.76, 789.82, 790.08, 790.19, 790.31, 790.31,
        790.31, 789.49, 789.50, 789.51, 789.65, 789.73, 790.00, 790.07, 790.17, 790.26, 790.33, 790.21, 790.10, 789.93,
        789.97, 790.00, 790.12, 790.15, 790.22, 790.21, 790.21, 789.96, 789.86, 790.00, 790.03, 790.07, 790.03, 790.01,
        790.00, 790.06, 790.14, 790.13, 790.12, 790.08, 790.10, 790.14, 790.07, 790.03, 789.87, 789.90, 789.94, 790.04,
        790.12, 790.12, 790.08, 790.01, 790.05, 790.08, 790.02, 790.00, 789.72, 789.74, 789.77, 789.90, 789.96, 789.94,
        789.91, 789.86, 789.91, 789.94, 789.80, 789.80, 789.79, 789.84, 789.87, 789.94, 789.94, 789.93, 789.85, 789.79,
        789.89, 789.89, 789.89, 789.86, 789.82, 789.89, 789.93, 789.91, 789.88, 789.86, 789.83, 789.82, 789.75, 789.68,
        789.58, 789.62, 789.65, 789.65, 789.65, 789.65, 789.66, 789.66, 789.52, 789.44, 789.30, 789.24, 789.19, 789.40,
        789.40, 789.40, 789.33, 789.26, 789.33, 789.37, 789.44, 789.42, 789.40, 789.31, 789.26, 789.47, 789.47, 789.47,
        789.32, 789.23, 789.35, 789.32, 789.28, 789.27, 789.26, 789.44, 789.47, 789.52, 789.52, 789.52, 789.51, 789.50,
        789.49, 789.43, 789.37, 789.42, 789.44, 789.45, 789.37, 789.26, 789.26, 789.26, 789.37, 789.42, 789.49, 789.50,
        789.51, 789.45, 789.43, 789.40, 789.33, 789.28, 789.37, 789.37, 789.37, 789.37, 789.37, 789.35, 789.32, 789.24,
        789.22, 789.19, 789.28, 789.31, 789.30, 789.17, 789.02, 789.03, 789.03, 789.19, 789.21, 789.23, 789.23, 789.23,
        789.23, 789.23, 789.23, 789.15, 789.09, 789.16, 789.16, 789.16, 789.12, 789.09, 789.14, 789.16, 789.19, 789.19,
        789.19, 789.14, 789.12, 789.26, 789.29, 789.33, 789.29, 789.26, 789.31, 789.34, 789.38, 789.37, 789.37, 789.12,
        789.10, 789.07, 789.08, 789.09, 788.83, 788.86, 788.91, 789.01, 789.10, 789.14, 789.15, 789.16, 789.37, 789.59,
        789.95, 790.12, 790.50, 790.56, 790.63, 790.68, 790.71, 790.78, 790.80, 790.82, 790.82, 790.82, 790.84, 790.86,
        790.89, 790.91, 790.92, 790.94, 790.94, 790.94, 790.98, 791.01, 791.03, 791.03, 791.03, 791.02, 791.01, 791.01,
        791.01, 791.01, 791.01, 791.01, 791.02, 791.03, 791.05, 791.05, 791.05, 791.05, 791.05, 791.05, 791.05, 791.06,
        791.03, 791.01, 791.03, 791.03, 791.03, 790.85, 790.68, 790.71, 790.73, 790.77, 790.77, 790.78, 790.77, 790.77,
        790.75, 790.69, 790.63, 790.74, 790.80, 790.82, 790.75, 790.66, 790.68, 790.70, 790.78, 790.78, 790.78, 790.70,
        790.63, 790.84, 790.84, 790.84, 790.82, 790.80, 790.86, 790.89, 790.84, 790.82, 790.80, 790.82, 790.84, 790.91,
        790.91, 790.91, 790.80, 790.73, 790.82, 790.85, 790.91, 790.91, 790.91, 790.35, 790.42, 790.56, 790.59, 790.63,
        790.35, 790.39, 790.49, 790.62, 790.75, 790.85, 790.89, 790.82, 790.78, 790.75, 790.76, 790.77, 790.89, 790.86,
        790.82, 790.82, 790.82, 790.98, 790.82, 790.59, 790.56, 790.54, 790.68, 790.65, 790.61, 790.52, 790.45, 790.42,
        790.47, 790.57, 790.73, 790.89, 790.82, 790.78, 790.54, 790.55, 790.56, 790.71]),
    (1794693600, 7200, [   # Nov 14, 2026 on, every 2 hours
        790.50, 790.54, 790.55, 790.61, 790.65, 790.71, 790.75, 790.79, 790.77, 790.77, 790.76, 790.76, 790.77, 790.75,
        790.71, 790.74, 790.74, 790.73, 790.74, 790.76, 790.62, 790.50, 790.53, 790.55, 790.51, 790.57, 790.61, 790.66,
        790.68, 790.57, 790.54, 790.58, 790.56, 790.50, 790.55, 790.55, 790.60, 790.61, 790.45, 790.33, 790.34, 790.34,
        790.36, 790.43, 790.34, 790.37, 790.38, 790.39, 790.41, 790.48, 790.45, 790.30, 790.37, 790.37, 790.43, 790.35,
        790.28, 790.35, 790.39, 790.38, 790.42, 790.37, 790.48, 790.23, 790.22, 790.27, 790.32, 790.24, 790.30, 790.30,
        790.31, 790.35, 790.39, 790.33, 790.28, 790.22, 790.24, 790.29, 790.31, 790.29, 790.32, 790.32, 790.34, 790.41,
        790.45, 790.50, 790.39, 790.37, 790.35, 790.44, 790.43, 790.37, 790.37, 790.36, 790.41, 790.43, 790.46, 790.49,
        790.54, 790.48, 790.57, 790.61, 790.39, 790.49, 790.46, 790.42, 790.44, 790.52, 790.55, 790.56, 790.57, 790.60,
        790.61, 790.59, 790.48, 790.36, 790.28, 790.30, 790.28, 790.32, 790.26, 790.29, 790.36, 790.39, 790.37, 790.37,
        790.37, 790.24, 790.22, 790.24, 790.28, 790.29, 790.30, 790.25, 790.18, 790.18, 790.14, 790.15, 790.16, 790.19,
        790.22, 790.24, 790.27, 790.45, 790.51, 790.62, 790.74, 790.83, 791.01, 791.13, 791.25, 791.34, 791.46, 791.56,
        791.65, 791.72, 791.80, 791.87, 791.94, 791.94, 792.00, 792.06, 792.12, 792.13, 792.19, 792.25, 792.26, 792.33,
        792.31, 792.37, 792.42, 792.48, 792.48, 792.52, 792.51, 792.52, 792.53, 792.54, 792.54, 792.54, 792.56, 792.56,
        792.58, 792.59, 792.59, 792.61, 792.59, 792.63, 792.66, 792.63, 792.67, 792.69, 792.75, 792.75, 792.70, 792.72,
        792.64, 792.41, 792.38, 792.39, 792.40, 792.37, 792.39, 792.39, 792.39, 792.40, 792.56, 792.40, 792.40, 792.43,
        792.46, 792.48, 792.52, 792.59, 792.58, 792.59, 792.58, 792.59, 792.58, 792.62, 792.65, 792.68, 792.70, 792.75,
        792.79, 792.83, 792.83, 792.85, 792.81, 792.88, 792.89, 792.81, 792.63, 792.59, 792.47, 792.45, 792.48, 792.48,
        792.46, 792.49, 792.50, 792.49, 792.50, 792.52, 792.51, 792.52, 792.50, 792.57, 792.60, 792.66, 792.70, 792.70,
        792.72, 792.74, 792.78, 792.78, 792.80, 792.80, 792.82, 792.80, 792.87, 792.91, 792.93, 792.98, 792.99, 793.00,
        792.99, 793.05, 793.07, 793.11, 793.17, 793.20, 793.24, 793.28, 793.29]),
    (1796673600, 3600, [   # Dec 7, 2026 on, hourly
        793.13, 793.16, 793.17, 793.18, 793.23, 793.25, 793.26, 793.28, 793.29, 793.31, 793.34, 793.33, 793.34, 793.36,
        793.37, 793.39, 793.40, 793.40, 793.41, 793.42, 793.43, 793.43, 793.43, 793.43, 793.44, 793.45, 793.45, 793.47,
        793.47, 793.47, 793.48, 793.49, 793.50, 793.50, 793.50, 793.52, 793.52, 793.53, 793.54, 793.54, 793.55, 793.55,
        793.56, 793.57, 793.57, 793.57, 793.57, 793.58, 793.59, 793.59, 793.60, 793.61, 793.61, 793.61, 793.61, 793.61,
        793.61, 793.61, 793.61, 793.61, 793.61, 793.61, 793.63, 793.66, 793.66, 793.65, 793.67, 793.67, 793.67, 793.68,
        793.68, 793.68, 793.69, 793.69, 793.69, 793.70, 793.70, 793.70, 793.71, 793.71, 793.71, 793.71, 793.72, 793.75,
        793.76, 793.76, 793.76, 793.77, 793.77, 793.77, 793.78, 793.77, 793.77, 793.77, 793.77, 793.78, 793.78, 793.79,
        793.80, 793.83, 793.82, 793.82, 793.82, 793.82, 793.80, 793.80, 793.80, 793.80, 793.80, 793.81, 793.81, 793.80,
        793.80, 793.81, 793.80, 793.80, 793.80, 793.81, 793.82, 793.82, 793.82, 793.82, 793.83, 793.82, 793.83, 793.82,
        793.83, 793.83, 793.83, 793.83]),
    (1797138900, 900, [   # Dec 13, 2026 on, every 15 minutes
        793.84, 793.84, 793.84, 793.83, 793.84, 793.83, 793.84, 793.84, 793.84, 793.84, 793.84, 793.84, 793.84, 793.84,
        793.84, 793.83, 793.84, 793.84, 793.85, 793.84, 793.85, 793.84, 793.84, 793.85, 793.84, 793.84, 793.84, 793.84,
        793.85, 793.84, 793.84, 793.84, 793.84, 793.85, 793.86, 793.84, 793.85, 793.86, 793.86, 793.85, 793.86, 793.86,
        793.86, 793.85, 793.86, 793.86, 793.86, 793.86, 793.85, 793.86, 793.86, 793.87, 793.86, 793.86, 793.88, 793.86,
        793.87, 793.86, 793.86, 793.86, 793.87, 793.86, 793.86, 793.86, 793.68, 793.67, 793.73, 793.68, 793.60, 793.63,
        793.59, 793.63, 793.54, 793.54, 793.58, 793.55, 793.55, 793.50, 793.49, 793.51, 793.47, 793.47, 793.47, 793.51,
        793.48, 793.51, 793.51, 793.50, 793.52, 793.52, 793.51, 793.49, 793.52, 793.51, 793.51, 793.50, 793.49, 793.52,
        793.52, 793.50, 793.50, 793.50, 793.51, 793.52, 793.53, 793.52, 793.51, 793.50, 793.52, 793.51, 793.51, 793.52,
        793.53, 793.52, 793.51, 793.53, 793.51, 793.53, 793.51, 793.51, 793.53, 793.49, 793.53, 793.51, 793.50, 793.54,
        793.57, 793.51, 793.53, 793.55, 793.55, 793.54, 793.54, 793.55, 793.53, 793.56, 793.58, 793.57, 793.59, 793.56,
        793.62, 793.62, 793.59, 793.61, 793.59, 793.61, 793.61, 793.62, 793.64, 793.62, 793.63, 793.66, 793.66, 793.64,
        793.64, 793.65, 793.64, 793.69]),
]
SEED_YEAR = {"year": 2026, "low": [1783440000, 788.64]}   # 2026 low, Jul 7 (lakelevels.org)


def history_seed():
    pts = [[t0 + i * step, v] for t0, step, vals in SEED_LEVELS for i, v in enumerate(vals)]
    have = {t for t, v in history_load()}
    new = [p for p in pts if p[0] not in have]
    if new:
        history_add(new)


def history_load():
    """Saved lake readings as a sorted list of [unix seconds, level ft]."""
    try:
        pts = json.loads(LEVEL_HISTORY_FILE.read_text())
        return sorted([int(t), float(v)] for t, v in pts)
    except (OSError, ValueError, TypeError):
        return []


def history_add(points):
    """Merge readings ([unix seconds, ft], ...) into the saved history. Returns how many were new."""
    with _history_lock:
        have = {t: v for t, v in history_load()}
        n = len(have)
        for t, v in points:
            if 700 < v < 820:                      # ignore anything that can't be a real SML reading
                have[int(t)] = round(float(v), 2)
        cutoff = time.time() - LEVEL_HISTORY_DAYS * 86400
        pts = sorted([t, v] for t, v in have.items() if t >= cutoff)
        tmp = LEVEL_HISTORY_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(pts, separators=(",", ":")))
        tmp.replace(LEVEL_HISTORY_FILE)
        return len(have) - n


def get_water_temp_smlplus():
    """Average of the SML+ marina surface sensors (about 3 ft deep) that reported in the last
    3 hours, the same "current average" lakelevels.org shows. Times are lake (Eastern) time."""
    sensors = json.loads(http(SMLPLUS_TEMPS_URL))
    now = datetime.now()
    fresh = []
    for x in sensors:
        try:
            t = (datetime.strptime(x["Oberservation_Time"], "%Y-%m-%d %H:%M:%S")   # their spelling
                 .replace(tzinfo=LAKE_TZ).astimezone().replace(tzinfo=None))      # -> Pi's local time
            f = float(x["Temp_Fahrenheit"])
        except (KeyError, TypeError, ValueError):
            continue
        if (now - t).total_seconds() <= WATER_TEMP_MAX_AGE_H * 3600 and 32 <= f <= 100:
            fresh.append((x.get("Project"), f, t))
    if not fresh:
        raise ValueError("no SML+ surface sensor has reported in the last 3 hours")
    delta = 0.0
    try:   # trend: average change per hour over the last 3 hours, for the same sensors
        hist = json.loads(http(SMLPLUS_HISTORY_URL)).get("readings") or []
        rates = []
        for proj, _, _ in fresh:
            pts = sorted((r["dt"], float(r["f"])) for r in hist if r.get("Project") == proj)
            if len(pts) >= 4:
                rates.append((pts[-1][1] - pts[-4][1]) / 3)
        if rates:
            delta = round(sum(rates) / len(rates), 1)
    except Exception as e:
        print(f"SML+ water temperature trend failed: {e}", flush=True)
    return {
        "water_temp_f": round(sum(f for _, f, _ in fresh) / len(fresh), 2),
        "water_temp_delta": delta,
        "water_temp_time": max(t for _, _, t in fresh).isoformat(timespec="seconds"),
        "water_temp_source": f"SML+ ({len(fresh)} sensor{'s' if len(fresh) != 1 else ''})",
    }


def get_water_temp_smltoday():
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
        "water_temp_source": "sml.today",
    }


def get_water_temp():
    """SML+ marina sensors first; sml.today only if SML+ fails. Raises if both fail."""
    try:
        return get_water_temp_smlplus()
    except Exception as e:
        print(f"SML+ water temperature failed ({e}); trying sml.today", flush=True)
    return get_water_temp_smltoday()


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
                 "https://api.airplanes.live/v2/point/{lat}/{lon}/{nm}",
                 "https://opendata.adsb.fi/api/v2/lat/{lat}/lon/{lon}/dist/{nm}"]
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
    "R66": "Robinson R66 helicopter", "S76": "Sikorsky S-76 helicopter", "H60": "Black Hawk helicopter", "H47": "Boeing CH-47 Chinook helicopter", "H46": "Boeing Vertol CH-46 / 107 helicopter", "B234": "Boeing 234 Chinook helicopter",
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


SIZE_BY_CATEGORY = {"A1": "light", "A2": "small", "A3": "airliner", "A4": "airliner", "A5": "heavy",
                    "A6": "fighter", "A7": "heli", "B1": "glider", "B4": "light"}
_HEAVY_TYPES = re.compile(r"^(B74|B76|B77|B78|A30|A33|A34|A35|A38|MD11|DC10|C17$|C5M|KC10|K35|E3TF|E3CF|E6B|IL76|A400|B52)")
_JETLINER_TYPES = re.compile(r"^(A31|A32|A2[01]N|A22|BCS|B71|B72|B73|B75|B3[789]|B39|E1[3-9]|E17|E19|E29|E75|E7|CRJ|DC9|MD[89]|F100|BA46|RJ|C130|C30J|P8|AT[4-7]|DH8|SF34|SB20)")
_SMALL_TYPES = re.compile(r"^(C5[0-9]|C6[0-9]|C7[05]0|C25|CL[36]|GL|GLF|LJ|E5[05]|E35|FA|F2TH|F900|H25|PRM|HDJT|SF50|PC12|PC24|TBM|BE[249]|B350|BE20|BE30|BE40|P180|PAY|MU2|SW4|C208|C210T|EA50|EPIC|KODI)")
_FIGHTER_TYPES = re.compile(r"^(F1[4-8]|F22|F35|FA18|A10$|T38|T6$|T45|EUFI|F5|AV8|HAWK|L39)")


def size_class(category, typ, kind):
    """Which map icon to draw: light, small, airliner, heavy, fighter, glider or heli."""
    if category in SIZE_BY_CATEGORY:
        return SIZE_BY_CATEGORY[category]
    t = (typ or "").upper()
    if AIRCRAFT_TYPES.get(t, "").lower().find("helicopter") >= 0 or TANDEM_TYPES.match(t):
        return "heli"
    for rx, size in ((_HEAVY_TYPES, "heavy"), (_FIGHTER_TYPES, "fighter"), (_JETLINER_TYPES, "airliner"), (_SMALL_TYPES, "small")):
        if t and rx.match(t):
            return size
    return "airliner" if kind == "commercial" else "light"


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


_feed_rest = {}    # feed url -> time it may be asked again after turning us away


def fetch_traffic_raw():
    if LOCAL_ADSB_URL:
        try:
            raw = json.loads(http(LOCAL_ADSB_URL, timeout=4))
            return raw.get("aircraft") or raw.get("ac") or [], "RECEIVER"
        except Exception as e:
            print(f"local ADS-B receiver not answering: {e}", flush=True)
    errors = []
    now = time.time()
    feeds = [u for u in TRAFFIC_FEEDS if _feed_rest.get(u, 0) <= now] or TRAFFIC_FEEDS
    for url in feeds:
        host = url.split("/")[2]
        try:
            raw = json.loads(http(url.format(lat=TRAFFIC_LAT, lon=TRAFFIC_LON, nm=TRAFFIC_MAX_NM), timeout=8))
            if errors:
                print(f"air traffic: using {host} ({'; '.join(errors)})", flush=True)
            return raw.get("ac") or raw.get("aircraft") or [], host.replace("api.", "").replace("opendata.", "")
        except Exception as e:
            errors.append(f"{host}: {e}")
            if isinstance(e, urllib.error.HTTPError) and e.code in (403, 429):
                _feed_rest[url] = time.time() + 300   # it's asking us to slow down: leave it alone for 5 min
    raise RuntimeError("no air traffic feed answered: " + "; ".join(errors))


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
                "size": size_class(a.get("category") or "", typ, aircraft_kind(cs, hexid, a)),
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
            "name": a.get("name") or "", "city": a.get("location") or "",
            "lat": a.get("lat"), "lon": a.get("lon")}


def _adsbdb_airport(a):
    if not a:
        return None
    return {"icao": a.get("icao_code") or "", "iata": a.get("iata_code") or "",
            "name": a.get("name") or "", "city": a.get("municipality") or "",
            "lat": a.get("latitude"), "lon": a.get("longitude")}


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
    if r and len(aps) >= 2:          # one entry per leg: CLT-BDL-CLT gives CLT>BDL and BDL>CLT
        return [{"from": _airport(x), "to": _airport(y), "via": []} for x, y in zip(aps, aps[1:])]
    return None


VRS_BASE = "https://raw.githubusercontent.com/vradarserver/standing-data/main"
VRS_DIR = DATA_DIR / "routes"
_vrs_mem = {}      # file path -> (loaded time, parsed rows)


def _vrs_file(rel, max_age):
    """Fetch a VRS standing-data CSV from GitHub, keep a copy, and reuse it until it's max_age seconds old."""
    local = VRS_DIR / rel.replace("/", "_")
    fresh = local.exists() and time.time() - local.stat().st_mtime < max_age
    if not fresh:
        try:
            raw = http(f"{VRS_BASE}/{rel}", timeout=8)
            VRS_DIR.mkdir(exist_ok=True)
            local.write_bytes(raw)
        except urllib.error.HTTPError as e:
            if e.code == 404:           # no such file: remember that, so we don't ask again on every tap
                VRS_DIR.mkdir(exist_ok=True)
                local.write_bytes(b"")
                return []
            if not local.exists():
                raise
        except Exception:
            if not local.exists():      # offline with no copy yet
                raise
    hit = _vrs_mem.get(rel)
    if hit and hit[0] >= local.stat().st_mtime:
        return hit[1]
    import csv, io
    if local.stat().st_size == 0:
        return []
    rows = list(csv.DictReader(io.StringIO(local.read_text(encoding="utf-8-sig"))))
    _vrs_mem[rel] = (local.stat().st_mtime, rows)
    return rows


def _vrs_airport(icao):
    icao = (icao or "").upper()
    if len(icao) < 2:
        return None
    for r in _vrs_file(f"airports/schema-01/{icao[0]}/{icao[:2]}.csv", 30 * 86400):
        if r.get("Code") == icao or r.get("ICAO") == icao:
            try:
                la, lo = float(r["Latitude"]), float(r["Longitude"])
            except (KeyError, TypeError, ValueError):
                la = lo = None
            return {"icao": r.get("ICAO") or icao, "iata": r.get("IATA") or "", "name": r.get("Name") or "",
                    "city": r.get("Location") or "", "lat": la, "lon": lo}
    return {"icao": icao, "iata": "", "name": "", "city": "", "lat": None, "lon": None}


def route_vrs(cs):
    """Virtual Radar Server standing data (the community route list most trackers use).

    Lists every leg a flight number flies, e.g. DAL2699 = KMSP-KRDU-KMSP, refreshed daily."""
    m = re.match(r"^([A-Z]{3})\d", cs)
    if not m:
        return []
    code = m.group(1)
    for r in _vrs_file(f"routes/schema-01/{code[0]}/{code}-all.csv", 86400):
        if r.get("Callsign") == cs:
            codes = [c for c in (r.get("AirportCodes") or "").split("-") if c]
            with ThreadPoolExecutor(4) as ex:
                aps = list(ex.map(_vrs_airport, codes))
            return [{"from": a, "to": b, "via": []} for a, b in zip(aps, aps[1:]) if a and b]
    return []


VRS_PREWARM_AIRLINES = ["AAL", "DAL", "UAL", "SWA", "JBU", "NKS", "FFT", "AAY", "ASA", "RPA", "EDV", "ENY",
                        "PDT", "JIA", "SKW", "GJS", "ASH", "CPZ", "QXE", "UCA", "AWI", "MXY", "BRZ", "EJA",
                        "LXJ", "FDX", "UPS", "GTI", "ABX", "ATN", "ACA", "JZA", "WJA", "BAW", "VIR", "DLH",
                        "AFR", "KLM", "CMP", "AMX", "VOI", "TAI", "RCH", "XOJ", "TWY", "DPJ", "VJA"]


def vrs_prewarm_loop():
    """Download route lists for common airlines and all US airport files ahead of time (and once a
    day after that), so tapping a plane reads files already on the Pi instead of waiting on GitHub."""
    time.sleep(20)
    while True:
        files = [f"routes/schema-01/{c[0]}/{c}-all.csv" for c in VRS_PREWARM_AIRLINES]
        files += [f"airports/schema-01/K/K{c}.csv" for c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
        for rel in files:
            try:
                _vrs_file(rel, 30 * 86400 if rel.startswith("airports") else 86400)
            except Exception as e:
                print(f"route data {rel}: {e}", flush=True)
            time.sleep(0.5)
        time.sleep(6 * 3600)


def route_fit(route, lat, lon, trk):
    """How well a route matches where the plane is and where it's heading. Lower is better; None = doesn't fit.

    Flight numbers get reused for several legs (out and back, or a different city pair on other
    days), so a database route is only trusted if the plane is near the line between the two
    airports and pointed at the destination."""
    try:
        f, t = route["from"], route["to"]
        flat, flon, tlat, tlon = float(f["lat"]), float(f["lon"]), float(t["lat"]), float(t["lon"])
    except (KeyError, TypeError, ValueError):
        return 0 if not lat else None          # no airport positions: can't check
    if not lat and not lon:
        return 0
    leg, _ = nm_between(flat, flon, tlat, tlon)
    d_from, b_from = nm_between(flat, flon, lat, lon)
    d_to, b_to = nm_between(lat, lon, tlat, tlon)
    detour = d_from + d_to - leg                # 0 when the plane sits right on the route line
    if detour > max(40, 0.12 * leg):
        return None
    if trk is not None and d_to > 15:           # near the airport it may be circling or on approach
        off = abs((b_to - trk + 180) % 360 - 180)
        if off > 75:
            return None
        return detour + off
    return detour


def get_route(callsign, lat, lon, trk=None):
    cs = (callsign or "").strip().upper()
    if not cs:
        return None
    hit = _route_cache.get(cs)
    if hit and time.time() - hit[0] < 1800:
        cands = hit[1]
    else:
        cands, answered = [], False
        ex = ThreadPoolExecutor(3)             # ask all three at once
        futs = {ex.submit(route_vrs, cs): "VRS standing data", ex.submit(route_adsbdb, cs): "adsbdb",
                ex.submit(route_adsblol, cs, lat, lon): "adsb.lol"}
        ex.shutdown(wait=False)                # don't hold the tap up for a slow straggler
        pending = set(futs)
        try:
            for f in as_completed(futs, timeout=6):
                pending.discard(f)
                name = futs[f]
                try:
                    res = f.result()
                except Exception as e:
                    print(f"route lookup ({name}) for {cs}: {str(e) or type(e).__name__}", flush=True)
                    continue
                if name == "adsbdb":
                    r, ok = res
                    answered = answered or ok
                    if r:
                        cands += [r, dict(r, **{"from": r["to"], "to": r["from"]})]   # same number, return leg
                else:
                    answered = True
                    cands += res or []
                if any(route_fit(c, lat, lon, trk) is not None for c in cands):
                    break                      # found one that matches the plane; no need to wait
        except FuturesTimeout:
            print(f"route lookup for {cs}: still waiting on {', '.join(futs[f] for f in pending)} after 6 s", flush=True)
        airline = next((c.get("airline") for c in cands if c.get("airline")), "")
        cands = [dict(c, airline=airline) for c in cands]
        if answered:                   # remember the answer; after a network error, try again next tap
            _route_cache[cs] = (time.time(), cands)
    scored = [(route_fit(r, lat, lon, trk), i, r) for i, r in enumerate(cands)]
    scored = [x for x in scored if x[0] is not None]
    if not scored:
        if cands:
            print(f"route for {cs}: none of {len(cands)} listed legs match the plane's position", flush=True)
        return None
    return min(scored)[2]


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


def _live_track(hexid):
    for a in (_traffic.get("data") or {}).get("aircraft") or []:
        if a.get("hex") == hexid:
            return a.get("trk")
    return None


def get_aircraft_details(hexid, callsign, lat, lon, typ="", cat=""):
    ex = ThreadPoolExecutor(3)                 # photo, registration record and route all at once
    f_route = ex.submit(get_route, callsign, lat, lon, _live_track(hexid))
    f_photo = ex.submit(get_photo, hexid)
    f_rec = ex.submit(adsbdb_aircraft, hexid)
    ex.shutdown(wait=False)
    info = {}
    try:   # registration record fills in a model the plane didn't broadcast
        ac = f_rec.result(timeout=10) or {}
        info = {"type": (ac.get("icao_type") or "").upper(),
                "typeName": " ".join(x for x in (ac.get("manufacturer"), ac.get("type")) if x).strip()}
    except Exception as e:
        print(f"aircraft record for {hexid}: {str(e) or type(e).__name__}", flush=True)
    typ = typ or info.get("type", "")
    if typ and not info.get("typeName"):
        info["typeName"] = AIRCRAFT_TYPES.get(typ, "")
    try:
        photo = f_photo.result(timeout=12)
    except Exception as e:
        print(f"photo for {hexid}: {str(e) or type(e).__name__}", flush=True)
        photo = None
    photo = photo or stock_photo(typ, cat)
    try:
        route = f_route.result(timeout=10)
    except Exception as e:
        print(f"route for {callsign}: {str(e) or type(e).__name__}", flush=True)
        route = None
    return {"hex": hexid, "route": route, "photo": photo, "info": info}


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
        if reading.get("reading_time"):
            try:
                history_add([[datetime.fromisoformat(reading["reading_time"]).timestamp(), reading["level_ft"]]])
            except Exception as e:
                print(f"[{checked}] saving level history failed: {e}", flush=True)
        new = dict(reading, full_pond_ft=FULL_POND_FT, last_checked=checked,
                   last_success=checked, chart_version=version, error=None)
        for k in ("water_temp_f", "water_temp_delta", "water_temp_time", "water_temp_source"):
            if k in old:
                new[k] = old[k]   # keep the last temperature if neither source can be reached
        print(f"[{checked}] {new['level_ft']} ft, {new['direction']} "
              f"{new['rate_ft_per_hr']} ft/hr (effective {new['reading_time']})"
              f"{'  charts updated' if version != old.get('chart_version') else ''}", flush=True)
    except Exception as e:
        print(f"[{checked}] update failed: {e}", flush=True)
        new = dict(old, last_checked=checked, error=str(e), full_pond_ft=FULL_POND_FT)
    try:
        wt = get_water_temp()
        # never swap a newer reading for an older one (e.g. SML+ down and sml.today's sensor stale)
        if not (wt.get("water_temp_time") and new.get("water_temp_time")
                and wt["water_temp_time"] < new["water_temp_time"]):
            new.update(wt)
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
    try:
        history_seed()
    except Exception as e:
        print(f"level history seed failed: {e}", flush=True)
    while True:
        update_once()
        time.sleep(CHECK_EVERY_MIN * 60)


# ---- Project Flow screen: USGS stream gauges + AEP's Smith Mountain / Leesville readings ----
FLOW_GAUGES = [   # (key, USGS site, name shown)
    ("roanoke", "02056000", "Roanoke River"),      # at Niagara, into SML
    ("blackwater", "02056900", "Blackwater River"),  # near Rocky Mount, into SML
    ("backcreek", "02056650", "Back Creek"),        # near Dundee, into SML
    ("pigg", "02058400", "Pigg River"),            # near Sandy Level, into Leesville
    ("altavista", "02060500", "Altavista"),         # Roanoke River below Leesville Dam
    ("brookneal", "02062500", "Brookneal"),
]
FLOW_INTO_LAKES = ("roanoke", "blackwater", "backcreek", "pigg")
USGS_URL = "https://api.waterdata.usgs.gov/ogcapi/v0/collections/continuous/items"
AEP_HYDRO_URL = "https://www.aep.com/recreation/hydro/"
SML_ACRES, LEESVILLE_ACRES = 20600, 3400   # lake surface areas, for turning level changes into cfs
FLOW_HIST_FILE = DATA_DIR / "flow_history.json"
_flow = {}


def usgs_flows():
    """Last 3 hours of discharge (cfs) for the gauges, in one request. Returns {key: [(epoch, cfs), ...]}."""
    q = {"f": "json", "parameter_code": "00060", "time": "PT3H", "limit": "1000",
         "properties": "monitoring_location_id,time,value",
         "monitoring_location_id": ",".join("USGS-" + s for _, s, _ in FLOW_GAUGES)}
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if USGS_API_KEY:
        headers["X-Api-Key"] = USGS_API_KEY
    req = urllib.request.Request(USGS_URL + "?" + urllib.parse.urlencode(q), headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        feats = json.loads(r.read()).get("features", [])
    by_site = {s: k for k, s, _ in FLOW_GAUGES}
    out = {}
    for f in feats:
        p = f.get("properties", {})
        k = by_site.get(str(p.get("monitoring_location_id", "")).replace("USGS-", ""))
        try:
            v = float(p["value"])
            t = datetime.fromisoformat(p["time"].replace("Z", "+00:00")).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        if k:
            out.setdefault(k, []).append((t, v))
    for k in out:
        out[k].sort()
    return out


def parse_aep(html):
    """Pull Smith Mountain / Leesville numbers out of AEP's Water Levels & Flows page."""
    text = re.sub(r"\s+", " ", re.sub(r"<script.*?</script>|<[^>]+>", " ", html, flags=re.S))
    i = text.find("Roanoke River Project")
    if i < 0:
        raise ValueError("AEP page: no Roanoke River table")
    sec = text[i:i + 1500]
    def nums(name):
        m = re.search(name + r" ((?:\S+ ){3}\S+)", sec)
        if not m:
            raise ValueError(f"AEP page: no {name} row")
        vals = []
        for x in m.group(1).split():
            n = re.match(r"\d+(?:\.\d+)?", x.replace(",", ""))
            vals.append(float(n.group(0)) if n else None)
        return vals   # full pond, forebay, tail water ft, tail water cfs
    sml, lee = nums("Smith Mountain"), nums("Leesville")
    out = {"sml_ft": sml[1], "lee_ft": lee[1], "lee_out_cfs": lee[3]}
    if out["sml_ft"] is None or not 700 < out["sml_ft"] < 820:
        raise ValueError(f"AEP page: odd Smith Mountain level {out['sml_ft']}")
    m = re.search(r"Data last updated on (\w{3} \d{1,2} \d{4}, \d{1,2}:\d{2} [AP]M)", sec)
    if m:
        out["aep_time"] = datetime.strptime(m.group(1), "%b %d %Y, %I:%M %p").isoformat()
    m = re.search(r"discharge from Leesville was ([\d,]+) CFS", text)
    if m:
        out["lee_out_day_cfs"] = float(m.group(1).replace(",", ""))
    m = re.search(r"inflow to the Smith Mountain Project.{0,80}? was ([\d,]+) CFS", text)
    if m:
        out["aep_inflow_cfs"] = float(m.group(1).replace(",", ""))
    return out


def aep_readings():
    req = urllib.request.Request(AEP_HYDRO_URL, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return parse_aep(r.read().decode("utf-8", errors="replace"))


def _flow_hist_load():
    try:
        return json.loads(FLOW_HIST_FILE.read_text())
    except Exception:
        return []


def _hist_at(hist, t, key):
    """The history value closest to time t (epoch seconds), and its time."""
    best = min((h for h in hist if h.get(key) is not None), key=lambda h: abs(h["t"] - t), default=None)
    return (best["t"], best[key]) if best else (None, None)


def flow_once():
    global _flow
    now = time.time()
    with _lock:
        new = dict(_flow)
    new["checked"] = datetime.now().isoformat(timespec="seconds")
    errs = []
    try:
        series = usgs_flows()
        gauges, t_latest = {}, None
        for k, site, name in FLOW_GAUGES:
            s = series.get(k)
            if s:
                gauges[k] = {"name": name, "site": site, "cfs": s[-1][1], "time": datetime.fromtimestamp(s[-1][0]).isoformat()}
                t_latest = max(t_latest or 0, s[-1][0])
        new["gauges"], new["usgs_time"] = gauges, datetime.fromtimestamp(t_latest).isoformat() if t_latest else None
        # trend of the gauged total: now vs about an hour earlier
        def total_at(t):
            vals = []
            for k in FLOW_INTO_LAKES:
                s = [p for p in series.get(k, []) if p[0] <= t]
                if not s:
                    return None
                vals.append(s[-1][1])
            return sum(vals)
        tot_now, tot_then = total_at(now), total_at(now - 3600)
        new["gauged_total"] = tot_now
        new["gauged_trend"] = round(tot_now - tot_then, 1) if tot_now is not None and tot_then is not None else None
    except Exception as e:
        errs.append(f"USGS: {e}")
    try:
        a = aep_readings()
        new.update(a)
        hist = [h for h in _flow_hist_load() if now - h["t"] < 40 * 86400]
        if not hist or now - hist[-1]["t"] > 600:
            hist.append({"t": now, "sml": a["sml_ft"], "lee": a["lee_ft"]})
        # keep every reading for 2 days, then one every 3 hours
        thin, last = [], None
        for h in hist:
            if now - h["t"] < 2 * 86400 or last is None or h["t"] - last >= 3 * 3600:
                thin.append(h); last = h["t"]
        FLOW_HIST_FILE.write_text(json.dumps(thin))
        # storage change of both lakes over the last ~6 hours -> net flow; plus the dam outflow -> inflow
        t0, sml0 = _hist_at(thin, now - 6 * 3600, "sml")
        _, lee0 = _hist_at(thin, now - 6 * 3600, "lee")
        new["net_cfs"] = new["inflow_cfs"] = None
        if t0 and now - t0 >= 3 * 3600 and a["lee_ft"] is not None and lee0 is not None:
            acre_ft = (a["sml_ft"] - sml0) * SML_ACRES + (a["lee_ft"] - lee0) * LEESVILLE_ACRES
            new["net_cfs"] = round(acre_ft * 43560 / (now - t0))
            if a.get("lee_out_cfs") is not None:
                new["inflow_cfs"] = new["net_cfs"] + round(a["lee_out_cfs"])
                new["inflow_src"] = "levels"
        if new["inflow_cfs"] is None and a.get("aep_inflow_cfs") is not None:
            new["inflow_cfs"], new["inflow_src"] = a["aep_inflow_cfs"], "aep"   # AEP's daily 5 AM figure
            if a.get("lee_out_cfs") is not None:
                new["net_cfs"] = round(a["aep_inflow_cfs"] - a["lee_out_cfs"])
        # change over 30 days (or as far back as the history goes)
        tb, smlb = _hist_at(thin, now - 30 * 86400, "sml")
        new["change_days"] = round((now - tb) / 86400) if tb else 0
        new["change_ft"] = round(a["sml_ft"] - smlb, 2) if tb and new["change_days"] >= 1 else None
    except Exception as e:
        errs.append(f"AEP: {e}")
    new["error"] = "; ".join(errs) or None
    with _lock:
        _flow = new
    g = new.get("gauges", {})
    print(f"[{new['checked']}] flow: SML {new.get('sml_ft')} ft, Leesville {new.get('lee_ft')} ft, "
          f"out {new.get('lee_out_cfs')} cfs, gauges {', '.join(f'{k} {v['cfs']:.0f}' for k, v in g.items())}"
          + (f"  ({new['error']})" if new["error"] else ""), flush=True)


def flow_loop():
    while True:
        try:
            flow_once()
        except Exception as e:
            print(f"flow update failed: {e}", flush=True)
        time.sleep(FLOW_CHECK_MIN * 60)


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
            align-items:center; justify-content:center; padding:3vh 3vw 7vh; }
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

  /* ---- lake charts screen: stat tiles, level chart (1D/7D/30D/1Y), level in context ---- */
  #s-charts { padding:1.8vh 3.85vw 7.6vh; gap:1.15vw; flex-direction:row; align-items:stretch; justify-content:flex-start; }
  .lc-left { width:28vw; flex:0 0 auto; display:flex; flex-direction:column; gap:1.35vh; min-height:0; }
  .lc-right { flex:1 1 auto; min-width:0; display:flex; flex-direction:column; gap:1.35vh; padding-top:6.95vh; }
  .lc-big { font-size:9.8vh; font-weight:700; line-height:1; white-space:nowrap; font-variant-numeric:tabular-nums; }
  .lc-big small { font-size:3.3vh; font-weight:400; color:var(--muted); margin-left:.4vw; }
  .lc-sub { font-size:2vh; color:var(--muted); margin-top:.6vh; white-space:nowrap; }
  .lc-rate { font-size:2.2vh; font-weight:700; white-space:nowrap; }
  .lc-chg { padding-top:.6vh; padding-bottom:.6vh; }
  .lc-ctx .row em { display:block; font-style:normal; font-size:1.6vh; color:var(--muted); margin-top:.2vh; }
  .lc-hdr { flex:0 0 auto; display:flex; align-items:center; height:5.6vh; }
  .lc-hdr h1 { font-size:2.45vh; font-weight:500; letter-spacing:.14em; white-space:nowrap; text-transform:uppercase; color:var(--muted); }
  .lc-hdr span { font-size:2.2vh; color:var(--muted); }
  .lc-tiles { flex:0 0 auto; display:flex; gap:.95vw; }
  .lc-tile { background:var(--card); border-radius:1.3vh; padding:1.3vh 1.15vw; flex:1; min-width:0; overflow:hidden; }
  .lc-tile .l { font-size:1.75vh; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; white-space:nowrap; }
  .lc-tile .v { font-size:4.3vh; font-weight:700; margin-top:.3vh; white-space:nowrap; font-variant-numeric:tabular-nums; }
  .lc-tile .v small { font-size:2vh; font-weight:400; color:var(--muted); margin-left:.3vw; }
  .lc-tile .s { font-size:1.75vh; color:var(--muted); margin-top:.2vh; white-space:nowrap; }
  .lc-up { color:var(--up) !important; } .lc-down { color:var(--down) !important; } .lc-flat { color:var(--flat) !important; }
  .lc-main { flex:1 1 auto; min-height:0; display:flex; gap:.95vw; }
  .lc-panel { background:#0f2840; border:.17vh solid #1f4466; border-radius:1.5vh; padding:1.5vh 1.15vw;
              display:flex; flex-direction:column; min-height:0; min-width:0; }
  .lc-ph { display:flex; align-items:center; justify-content:space-between; margin-bottom:.6vh; }
  .lc-ph .t { font-size:1.85vh; letter-spacing:.16em; text-transform:uppercase; color:var(--muted); font-weight:700; }
  .lc-seg { display:flex; background:var(--card); border-radius:1.2vh; padding:.5vh; gap:.5vh; }
  .lc-seg button { background:transparent; color:var(--muted); font-size:2.4vh; font-weight:700; min-width:5.4vw; height:5.6vh; border-radius:.85vh; }
  .lc-seg button.on { background:#2b5583; color:#fff; }
  #lc-chart { flex:1 1 auto; min-height:0; position:relative; }
  #lc-chart svg { position:absolute; inset:0; width:100%; height:100%; }
  #lc-chart .lc-gif { position:absolute; inset:0 0 3.4vh 0; width:100%; height:calc(100% - 3.4vh); object-fit:contain;
                      background:#fff; border-radius:1vh; }
  #lc-chart .lc-gifnote { position:absolute; left:0; right:0; bottom:0; text-align:center; font-size:1.8vh; color:var(--muted); }
  #lc-chart .msg { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; text-align:center;
                   font-size:2.4vh; color:var(--muted); padding:0 4vw; }
  .lc-ctx .row { display:flex; justify-content:space-between; align-items:baseline; gap:1vw; padding:1.1vh 0;
                 border-bottom:.1vh solid #1f4466; font-size:2.1vh; width:auto; }
  .lc-ctx .row:last-child { border-bottom:0; }
  .lc-ctx .row b { font-size:2.25vh; font-variant-numeric:tabular-nums; white-space:nowrap; }
  .lc-bar { position:relative; height:1.8vh; border-radius:.9vh; margin:1.2vh 0 .7vh;
            background:linear-gradient(90deg,#4a2a14,#2a3a4a 40%,#1d3a5a); }
  .lc-bar i { position:absolute; top:-.6vh; width:.4vh; height:3vh; border-radius:.3vh; transform:translateX(-50%); }
  .lc-barl { display:flex; justify-content:space-between; font-size:1.6vh; color:var(--muted); }

  /* ---- Project Flow screen ---- */
  #s-flow { align-items:stretch; justify-content:flex-start; }
  .fl-head { display:flex; justify-content:space-between; align-items:flex-end; margin-bottom:2vh; }
  .fl-k { font-size:2vh; letter-spacing:.2em; color:var(--muted); text-transform:uppercase; }
  .fl-t { font-size:4.6vh; font-weight:700; letter-spacing:.08em; text-transform:uppercase; margin-top:.4vh; white-space:nowrap; }
  .fl-ts { font-size:2.1vh; color:var(--muted); text-align:right; line-height:1.5; white-space:nowrap; }
  .fl-ts .stale { color:var(--down); }
  .fl-body { flex:1; position:relative; display:grid; grid-template-columns:22fr 2fr 35fr 2fr 22fr 2fr 19fr;
             grid-template-rows:auto auto; row-gap:2vh; align-items:center; }
  .fl-sec { font-size:1.8vh; letter-spacing:.14em; font-weight:700; text-transform:uppercase; margin:0 0 1vh .2vw; white-space:nowrap; }
  .fl-g { border:.25vh solid; border-radius:1.2vh; padding:1.2vh 1vw; margin-bottom:1.3vh; background:rgba(255,255,255,.02); }
  .fl-g .n { font-size:2.3vh; white-space:nowrap; }
  .fl-g .v { font-size:4.6vh; font-weight:700; margin-top:.2vh; white-space:nowrap; }
  .fl-g .v small, .fl-u { font-size:2.3vh; font-weight:400; color:var(--muted); margin-left:.4vw; }
  .fl-g.old .v { color:var(--muted); }
  .fl-in .fl-g { border-color:#3fbf8f; } .fl-in .fl-g .n, .fl-in .fl-sec { color:#6be0b0; }
  .fl-lee .fl-sec, .fl-lee .n { color:#b48cff; } .fl-lee .fl-g { border-color:#7d5cff; }
  .fl-dn .fl-g { border-color:#4ea4ff; } .fl-dn .fl-g .n, .fl-dn .fl-sec { color:#7fc0ff; }
  .fl-chev { text-align:center; font-size:4vh; color:var(--muted); }
  .fl-tot { font-size:2.2vh; color:var(--muted); line-height:1.4; } .fl-tot b { color:var(--text); }
  .fl-sml { border:.3vh solid #3fbf8f; border-radius:1.6vh; background:#0f3a33; padding:2.6vh 1.6vw; display:flex; gap:1.4vw; }
  .fl-bar { width:2.2vw; border-radius:1vh; background:#1c4a40; position:relative; overflow:hidden; flex:none; }
  .fl-bar i { position:absolute; left:0; right:0; bottom:0; background:#14a06a; border-radius:1vh; }
  .fl-bk { font-size:2.2vh; letter-spacing:.14em; font-weight:700; color:#6be0b0; white-space:nowrap; }
  .fl-bl { font-size:12.5vh; font-weight:700; line-height:1; margin:.6vh 0; white-space:nowrap; }
  .fl-bd { font-size:2.8vh; color:#ffb24a; white-space:nowrap; }
  .fl-stats { display:grid; grid-template-columns:1fr 1fr; gap:2.2vh 1.6vw; margin-top:3vh; }
  .fl-stats .l { font-size:2.3vh; color:var(--muted); white-space:nowrap; }
  .fl-stats .v { font-size:4vh; font-weight:700; margin-top:.2vh; white-space:nowrap; }
  .fl-blue { color:#5ab4ff; } .fl-red { color:#ff6f6f; } .fl-green { color:#6bf08f; } .fl-orange { color:#ffb24a; }
  .fl-lk { border:.3vh solid #7d5cff; border-radius:1.6vh; background:#1a1d3a; padding:2.2vh 1.2vw; }
  .fl-lk .fl-bl { font-size:7.5vh; } .fl-lk .s { font-size:2.3vh; color:var(--muted); margin-top:.4vh; white-space:nowrap; }
  .fl-lk hr { border:none; border-top:.2vh solid #3d3480; margin:2vh 0; }
  .fl-lk .l { font-size:2.3vh; color:var(--muted); white-space:nowrap; } .fl-lk .v { font-size:5vh; font-weight:700; white-space:nowrap; }
  #fl-wire { position:absolute; inset:0; width:100%; height:100%; pointer-events:none; overflow:visible; }
  /* ---- weather screen (screen 5) ---- */
  #s-weather { padding:1.6vh 2.8vw 6.2vh; display:none; background:#000; }
  #s-weather.show { display:grid; }
  #s-weather { grid-template-columns:1fr 1fr 1fr; grid-template-rows:1fr 1fr; gap:1.2vh .9vw;
                align-items:stretch; justify-items:stretch; }
  .wp { border:.25vh solid #7fb2e5; border-radius:.6vh; padding:.9vh .8vw; position:relative;
        display:flex; flex-direction:column; justify-content:space-between; min-width:0; min-height:0; }
  .wp h3 { font-size:2.9vh; font-weight:700; text-align:center; color:#fff; margin-bottom:.4vh; }
  .wl { font-size:2.6vh; font-weight:700; color:#fff; }
  .wv { font-size:4.6vh; color:#d6e6ff; }
  .ws { font-size:2.4vh; color:#d6e6ff; }
  .blue { color:#4ea4ff !important; } .red { color:#ff6f6f !important; } .orange { color:#ffb24a !important; }
  .green { color:#6bf08f !important; } .yellowgreen { color:#c8f04a !important; }
  .cols { display:flex; justify-content:space-around; align-items:flex-start; text-align:center; }
  .cols > div { flex:1; }
  /* forecast */
  .fc-top { display:flex; gap:.6vw; }
  .fc-top .icon { width:12vh; height:12vh; flex:0 0 auto; }
  .fc-cond { display:flex; flex-direction:column; flex:1.1; }
  .fc-cond .row2 { display:flex; align-items:center; gap:.6vw; margin-top:.6vh; }
  .fc-cond .txt { font-size:2.9vh; color:#d6e6ff; line-height:1.3; }
  .fc-wind { flex:1; text-align:center; }
  .fc-bottom { display:flex; text-align:center; }
  .fc-bottom > div { flex:1; }
  .fc-lh { font-size:2.7vh; font-weight:700; margin-top:.3vh; }
  .fc-for { position:absolute; right:.8vw; bottom:.6vh; font-size:2.1vh; color:#d6e6ff; }
  /* temperature */
  .bigtemp { font-size:15vh; line-height:1; text-align:center; color:#6bf08f; }
  .tnowrow { display:flex; align-items:center; justify-content:center; gap:1.6vw; }
  .tnowrow .bigtemp { font-size:12.5vh; } .tnowrow .bigtemp.long { font-size:10vh; }
  .tlake { text-align:center; border-left:.25vh solid #2f5f8f; padding-left:1.4vw; line-height:1.15; }
  .tlake .tl1 { font-size:2.2vh; font-weight:700; letter-spacing:.08em; color:#9fc4e8; }
  .tlake .tl2 { font-size:6vh; color:#5ad1ff; white-space:nowrap; } .tlake .tl2.stale { color:#6f9fc0; }
  .tlake .tl3 { font-size:2.1vh; color:#9fc4e8; white-space:nowrap; }
  .tbar { display:flex; align-items:center; gap:.6vw; font-size:2.4vh; margin:0 .4vw; }
  .tbar .track { flex:1; height:1.1vh; border-radius:.6vh; position:relative;
                 background:linear-gradient(90deg,#4ea4ff,#7ff0ff 35%,#fff59a 65%,#ff8f5e); }
  .tbar .dot { position:absolute; top:50%; width:1.4vh; height:1.4vh; border-radius:50%; background:#fff;
               border:.25vh solid #333; transform:translate(-50%,-50%); }
  .trow { display:flex; text-align:center; }
  .trow > div { flex:1; }
  .trow .wv { font-size:4.2vh; }
  #t-hr { font-size:3.2vh; white-space:nowrap; align-self:center; }
  .trow { align-items:center; }
  /* wind */
  .wind-wrap { flex:1; position:relative; min-height:0; }
  .wind-wrap svg { position:absolute; inset:0; width:100%; height:100%; }
  .wind-corner { position:absolute; font-size:2.4vh; text-align:center; line-height:1.25; }
  .wind-side { position:absolute; top:50%; transform:translateY(-50%); text-align:center; font-size:4.4vh; color:#d6e6ff; line-height:1.15; }
  /* solar */
  .uvbadge { display:inline-block; font-size:2.4vh; font-weight:700; color:#000; padding:.2vh .5vw; border-radius:.4vh; vertical-align:middle; margin-left:.3vw; }
  .sunbar { position:relative; height:1.2vh; margin:1.6vh .3vw .8vh; border-radius:.3vh;
            background:linear-gradient(90deg,#3a5f9a 0 6%,#4ea4ff 6% 94%,#3a5f9a 94%); }
  .sunbar .sun { position:absolute; top:50%; transform:translate(-50%,-50%); font-size:3.6vh; color:#ffd23a; line-height:1; }
  /* rain */
  .rain-wrap { display:flex; flex:1; min-height:0; }
  .rain-grid { flex:1; display:grid; grid-template-columns:1fr 1fr; grid-template-rows:1fr 1fr; text-align:center; align-items:center; }
  .rain-tube { width:5.5vw; position:relative; }
  .rain-tube svg { position:absolute; inset:0; width:100%; height:100%; }
  .rain-foot { display:flex; justify-content:space-between; font-size:2.4vh; color:#d6e6ff; padding:0 .6vw; }
  .rainbox { display:flex; flex-direction:column; min-height:0; }
  .rainbox .wp { flex:0 0 72%; }
  .clock { flex:1; display:flex; flex-direction:column; align-items:center; justify-content:center;
           font-size:3.8vh; color:#fff; line-height:1.25; }
  /* barometer */
  .baro-wrap { flex:1; position:relative; min-height:0; margin-top:.6vh; }
  .baro-wrap svg { position:absolute; inset:0; width:100%; height:100%; }
  .src { position:absolute; top:-1.15vh; right:.8vw; font-size:1.35vh; font-weight:700; letter-spacing:.06em;
         text-transform:uppercase; padding:.15vh .5vw; border-radius:.5vh; background:#000; line-height:1.4; }
  .src.station { background:#1f7a3f; color:#eafff0; border:.15vh solid #1f7a3f; }
  .src.model { border:.15vh solid #c9922e; color:#ffc76b; }
  #b-tr { white-space:nowrap; font-size:2.1vh; }
  .lightning { font-size:2.6vh; color:#ffd23a; margin-top:.6vh; }
  .dot { display:inline-block; width:1.3vh; height:1.3vh; border-radius:50%; margin-right:.5vw; vertical-align:middle; }
  .dot.ok { background:#3fd46b; box-shadow:0 0 .8vh #3fd46b; } .dot.warn { background:#ffb24a; } .dot.info { background:#7fb2e5; }
  .wfoot { position:fixed; bottom:1.4vh; font-size:2.2vh; color:#d6e6ff; }
  .wfoot.left { left:2.8vw; } .wfoot.right { right:2.8vw; }
  .wfoot span { border:.2vh solid #2f5f8f; background:#0b2340; border-radius:.6vh; padding:.4vh 1vw; }

  /* ---- air traffic screen (screen 8) ---- */
  #s-traffic { padding:0; background:#04070b; overflow:hidden; }
  #t-map { position:absolute; left:2.6vw; right:29.6vw; top:0; bottom:0; overflow:hidden; background:#0a1016; }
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
  #t-svg .rotor.rev, #ap-icon .rotor.rev { animation-direction:reverse; }
  @keyframes rotorspin { to { transform:rotate(360deg); } }
  @keyframes emflash { 50% { fill:#fff; } }
  .tbox { position:absolute; background:rgba(8,14,22,.84); border:.2vh solid #2f5f8f; border-radius:1vh; color:#e8f0f8; }
  #t-head { padding:1.4vh 1.1vw .2vh; flex:none; }
  #t-head .t1 { font-size:2.2vh; letter-spacing:.25em; color:#8fd0ff; font-weight:700; }
  #t-head .t2 { font-size:3vh; white-space:nowrap; font-weight:700; margin-top:.3vh; }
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
  #t-alert { left:1.2vw; top:1.6vh; padding:.8vh 1.1vw; font-size:2.4vh; font-weight:700; display:none; white-space:nowrap; }
  #t-alert.over { display:block; border-color:#ffd400; color:#ffe680; }
  #t-alert.emerg { display:block; background:#b3001b; border-color:#fff; color:#fff; animation:emflash2 1s steps(2) infinite; }
  @keyframes emflash2 { 50% { background:#5a000d; } }
  #t-msg { position:absolute; left:50%; top:50%; transform:translate(-50%,-50%); padding:1.5vh 2vw; font-size:2.8vh; display:none; }
  #t-attr { position:absolute; left:3vw; bottom:.4vh; font-size:1.4vh; color:#8a9bb0; }

  #t-panel { position:absolute; left:71.4vw; right:2.6vw; top:2vh; bottom:6.5vh; display:flex; flex-direction:column;
    background:#0b131c; border:.2vh solid #2f5f8f; border-radius:1.2vh; overflow:hidden; color:#e8f0f8; }
  .tseg { display:flex; margin:1.2vh .7vw; border:.2vh solid #2f5f8f; border-radius:1vh; overflow:hidden; flex:none; }
  .tseg button { flex:1 1 auto; padding:1.1vh .15vw .9vh; background:transparent; color:#8fd0ff; font-size:1.45vh; font-weight:700; letter-spacing:0; line-height:1.1; }
  .tseg button + button { border-left:.2vh solid #2f5f8f; }
  .tseg button small { display:block; font-size:1.6vh; font-weight:500; color:#9fb3c8; letter-spacing:0; margin-top:.2vh; }
  .tseg button.on { background:#2f6fb0; color:#fff; }
  .tseg button.on small { color:#dceaff; }
  #t-list { display:flex; flex-direction:column; height:100%; min-height:0; }
  #t-rows { border-top:.2vh solid #23405f; flex:1; min-height:0; overflow-y:auto; overscroll-behavior:contain;
            -webkit-overflow-scrolling:touch; touch-action:pan-y; scrollbar-width:thin; scrollbar-color:#2f5f8f transparent; }
  #t-rows::-webkit-scrollbar { width:1vh; } #t-rows::-webkit-scrollbar-thumb { background:#2f5f8f; border-radius:1vh; }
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
  #t-down { flex:none; display:none; width:100%; height:6vh; font-size:2.3vh; font-weight:700; letter-spacing:.08em;
            color:#cfe6ff; background:#16304d; border:0; border-top:.2vh solid #2f5f8f; border-radius:0 0 1vh 1vh; }
  #t-down.show { display:block; } #t-down:active { background:#2f6fb0; }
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
  #radar-map .frame.on { opacity:.85; }
  /* turn the green topo map light gray so the radar colors stand out (blend layers work on iPhone too) */
  /* flat radar base map */
  .fbase { background:#2a3037; }
  .fb-roads { filter:grayscale(1) invert(1); opacity:.45; }
  .fb-lines.fbk { filter:grayscale(1) invert(1); opacity:.55; }
  .fb-labels.fbk { filter:grayscale(1) invert(1); opacity:.9; }
  .fb-city { position:absolute; transform:translate(-50%,-50%); font:bold 19.8px Arial, Helvetica, sans-serif; color:#ecf1f6; white-space:nowrap;
             text-shadow:0 0 2px #181c21, 0 0 2px #181c21, 0 0 3px #181c21; pointer-events:none; }
  .rmark { position:absolute; left:50%; top:50%; transform:translate(-50%,-50%); width:2.2vh; height:2.2vh;
           border-radius:50%; background:#ff4d4d; border:.4vh solid #fff; box-shadow:0 0 1.2vh rgba(0,0,0,.8); }
  .rmark-label { position:absolute; left:calc(50% + 2vh); top:50%; transform:translateY(-50%); font-size:2.6vh; font-weight:700;
                 color:#fff; text-shadow:0 0 .6vh #000, 0 0 .6vh #000; }
  .rbox { position:absolute; background:rgba(8,14,22,.82); border:.2vh solid #2f5f8f; border-radius:1vh; color:#e8f0f8; }
  #r-info { left:3vw; top:2.5vh; padding:1.4vh 1.4vw; }
  #r-info .t1 { font-size:2.4vh; font-weight:700; letter-spacing:.06em; }
  #r-info .t2 { font-size:4.4vh; font-weight:700; margin-top:.4vh; }
  #r-info .t3 { font-size:2vh; color:#9db3c7; margin-top:.2vh; }
  .rprog { display:flex; gap:.4vw; margin-top:1vh; }
  .rprog span { width:2.2vw; height:.8vh; border-radius:.4vh; background:#2d4f6e; }
  .rprog span.on { background:#e8f0f8; }
  #r-legend { right:3vw; top:2.5vh; padding:1.2vh 1.2vw; width:22vw; font-size:2vh; }
  #r-legend .ramp { height:1.6vh; border-radius:.4vh; margin:.8vh 0 .4vh;
     background:linear-gradient(90deg,#04e9e7,#019ff4,#0300f4,#02fd02,#01c501,#008e00,#fdf802,#e5bc00,#fd9500,#fd0000,#d40000,#bc0000,#f800fd,#9854c6); }
  #r-legend .ends { display:flex; justify-content:space-between; color:#9db3c7; }
  #r-zoom { right:3vw; bottom:7vh; display:flex; flex-direction:column; overflow:hidden; }
  #r-zoom button { width:7vh; height:7vh; font-size:5vh; line-height:1; background:transparent; color:#e8f0f8; }
  #r-zoom button + button { border-top:.2vh solid #2f5f8f; }
  #r-attr { position:absolute; left:3vw; bottom:1vh; font-size:1.5vh; color:#e8f0f8; background:rgba(8,14,22,.7); padding:.3vh .6vw; border-radius:.6vh; }
  #r-msg { position:absolute; left:50%; top:62%; transform:translateX(-50%); font-size:2.4vh; color:#e8f0f8;
           background:rgba(8,14,22,.82); padding:1vh 1.4vw; border-radius:1vh; display:none; }

  /* ---- METAR / TAF screen (screen 7) ---- */
  #s-metar { padding:2.6vh 3vw 6.5vh; background:var(--bg); justify-content:flex-start; align-items:stretch; gap:1.8vh; }
  .mtiles { display:grid; grid-template-columns:1.25fr 1fr 1fr 1fr; gap:1.4vw; flex:none; }
  .mt { border-radius:1.6vh; padding:1.4vh 1.4vw; display:flex; flex-direction:column; justify-content:center; }
  .mt small { font-size:1.9vh; letter-spacing:.16em; font-weight:700; opacity:.8; }
  .mt b { font-size:7vh; font-weight:800; line-height:1.05; letter-spacing:-.01em; }
  .mt span { font-size:2.1vh; opacity:.85; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .mt.apt { background:#c9b81a; color:#111; } .mt.clock { background:var(--card); }
  .mt.clock b { font-size:6.2vh; white-space:nowrap; }
  .mcat-VFR { background:#2fbf4f; color:#06210d; } .mcat-MVFR { background:#3b7bff; color:#fff; }
  .mcat-IFR { background:#e53935; color:#fff; } .mcat-LIFR { background:#c040d0; color:#fff; } .mcat-none { background:#556; color:#fff; }
  .mcols { display:grid; grid-template-columns:1fr 1.15fr; gap:1.4vw; flex:1; min-height:0; }
  .mcard { background:var(--card); border-radius:1.6vh; padding:1.8vh 1.6vw; display:flex; flex-direction:column; min-height:0; overflow:hidden; }
  .mcard h3 { margin:0 0 .8vh; font-size:2vh; letter-spacing:.16em; color:var(--muted); font-weight:700; display:flex; justify-content:space-between; }
  .mcard h3 span { letter-spacing:.04em; text-transform:none; font-weight:600; }
  .mr { display:flex; justify-content:space-between; align-items:baseline; padding:1.15vh 0; border-bottom:.15vh solid #22405f; font-size:3.2vh; }
  .mr:last-of-type { border-bottom:0; }
  .mr span { color:var(--muted); font-size:2.7vh; } .mr b { font-weight:700; text-align:right; }
  .mraw { margin-top:auto; padding-top:1vh; font-family:'DejaVu Sans Mono',monospace; font-size:1.75vh; color:var(--muted); line-height:1.45; }
  .tafrow { display:grid; grid-template-columns:9vh 1fr; gap:1.2vw; align-items:center; padding:1.05vh 0; border-bottom:.15vh solid #22405f; }
  .tafrow:last-child { border-bottom:0; }
  .tafrow .chip { border-radius:1vh; font-weight:800; font-size:2.2vh; height:6.2vh; display:flex; align-items:center; justify-content:center; }
  .tafrow .tt { font-size:2.9vh; font-weight:700; } .tafrow .tt em { font-style:normal; font-size:2vh; color:#ffb347; margin-left:.8vw; font-weight:700; }
  .tafrow .td { font-size:2.15vh; color:var(--muted); margin-top:.3vh; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .tnone { color:var(--muted); font-size:2.6vh; padding:2vh 0; }
  /* ---- exit-to-desktop button (screen 2 only): press and hold 3 seconds ---- */
  .exitbtn { position:absolute; top:2vh; right:3.5vw; width:6.4vh; height:6.4vh; padding:0; border-radius:50%;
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
  /* screen-change arrows: invisible tap zones along the edges; faint arrows show for a few seconds after a touch */
  .nav { position:fixed; top:50%; transform:translateY(-50%); width:2.6vw; height:46vh; padding:0;
         background:transparent; color:transparent; font-size:7vh; line-height:1; border-radius:1.2vh;
         display:flex; align-items:center; justify-content:center; z-index:50; transition:color .6s, background .6s; }
  .nav.hint { color:rgba(255,255,255,.55); background:rgba(0,0,0,.28); }
  .nav:active { background:rgba(78,164,255,.45); color:#fff; }
  #prev { left:0; border-radius:0 1.2vh 1.2vh 0; } #next { right:0; border-radius:1.2vh 0 0 1.2vh; }
  #alert-pop { position:fixed; left:50%; top:2vh; transform:translate(-50%,-160%); z-index:60; display:flex; align-items:center; gap:1.8vw;
    width:93vw; padding:1.4vh 1.6vw; background:#c8102e; color:#fff; border:.35vh solid #fff; border-radius:1.6vh;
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
<div class="screen" id="s-charts">
  <div class="lc-left">
    <div class="lc-hdr"><h1>Smith Mountain Lake</h1></div>
    <div class="lc-panel">
      <div class="lc-ph"><span class="t">Now</span><span class="lc-rate" id="lc-rate"></span></div>
      <div class="lc-big" id="lc-now">--</div>
      <div class="lc-sub"><span id="lc-nows"></span> <span id="lc-fp"></span></div>
    </div>
    <div class="lc-panel lc-ctx lc-chg">
      <div class="row"><span>Past 24 hours<em id="lc-d1s"></em></span><b id="lc-d1">--</b></div>
      <div class="row"><span>Past 7 days<em id="lc-d7s"></em></span><b id="lc-d7">--</b></div>
      <div class="row"><span>Past 30 days<em id="lc-d30s"></em></span><b id="lc-d30">--</b></div>
    </div>
    <div class="lc-panel lc-ctx" style="flex:1">
      <div class="lc-ph"><span class="t">Level in context</span><span style="color:var(--muted);font-size:1.7vh">ft</span></div>
      <div class="lc-bar" id="lc-bar"></div>
      <div class="lc-barl"><span id="lc-barlo"></span><span>795.00 full</span></div>
      <div class="row"><span>Now</span><b id="lc-cnow" style="color:#4ea3ff">--</b></div>
      <div class="row"><span>Full pond</span><b>795.00</b></div>
      <div class="row"><span id="lc-ylol">This year's low</span><b id="lc-ylo" class="lc-down">--</b></div>
      <div class="row"><span id="lc-yhil">This year's high</span><b id="lc-yhi">--</b></div>
      <div class="row"><span id="lc-recl">Record low</span><b id="lc-rec" style="color:#ffd166">--</b></div>
    </div>
  </div>
  <div class="lc-right">
    <div class="lc-panel" style="flex:1">
      <div class="lc-ph"><span class="t">Water level</span>
        <div class="lc-seg" id="lc-seg"><button data-r="1D">1D</button><button data-r="7D" class="on">7D</button><button data-r="30D">30D</button><button data-r="1Y">1Y</button></div></div>
      <div id="lc-chart"></div>
    </div>
    <div class="lc-tiles">
      <div class="lc-tile"><div class="l">Low</div><div class="v lc-down" id="lc-lo">--</div><div class="s" id="lc-los"></div></div>
      <div class="lc-tile"><div class="l">High</div><div class="v" id="lc-hi">--</div><div class="s" id="lc-his"></div></div>
      <div class="lc-tile"><div class="l">Average</div><div class="v" id="lc-avg">--</div><div class="s" id="lc-avgs"></div></div>
      <div class="lc-tile"><div class="l">Change over range</div><div class="v" id="lc-chg">--</div><div class="s" id="lc-chgs"></div></div>
    </div>
  </div>
  <button class="exitbtn" id="exitbtn" aria-label="Exit to desktop (press and hold)">
    <svg viewBox="0 0 48 48"><circle class="ring-bg" cx="24" cy="24" r="21"/><circle class="ring" id="exitring" cx="24" cy="24" r="21"/>
      <g class="glyph"><path d="M21 15h-5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h5"/><path d="M26 18l6 6-6 6"/><path d="M32 24H20"/></g></svg>
  </button></div>

<div class="screen" id="s-flow">
  <div class="fl-head"><div><div class="fl-k">USGS stream gauges &middot; AEP Leesville Dam</div>
    <div class="fl-t">Smith Mountain Project Flow</div></div>
    <div class="fl-ts"><span id="fl-time">--</span><br>flows in cfs &middot; levels in ft above sea level</div></div>
  <div class="fl-body" id="fl-body">
    <div class="fl-in" style="grid-column:1;grid-row:1"><div class="fl-sec">Into Smith Mtn Lake</div>
      <div id="fl-g-in"></div><div class="fl-tot" id="fl-tot"></div></div>
    <div class="fl-chev" style="grid-column:2;grid-row:1">&#8250;</div>
    <div class="fl-sml" style="grid-column:3;grid-row:1">
      <div class="fl-bar"><i id="fl-fill" style="height:0"></i></div>
      <div style="flex:1;min-width:0"><div class="fl-bk">SMITH MOUNTAIN LAKE</div><div class="fl-bl" id="fl-sml">---.--</div>
        <div class="fl-bd" id="fl-smld"></div>
        <div class="fl-stats">
          <div><div class="l">Estimated inflow</div><div class="v fl-blue" id="fl-in">--</div></div>
          <div><div class="l">Leaving Leesville</div><div class="v fl-red" id="fl-out">--</div></div>
          <div><div class="l">Net flow</div><div class="v" id="fl-net">--</div></div>
          <div><div class="l" id="fl-chl">30-day change</div><div class="v" id="fl-ch">--</div></div></div></div></div>
    <div class="fl-chev" style="grid-column:4;grid-row:1">&#8250;</div>
    <div class="fl-lee" style="grid-column:5;grid-row:1"><div class="fl-lk" id="fl-leecard">
      <div class="fl-sec" style="margin-left:0">Leesville Lake</div><div class="fl-bl" id="fl-lee">---.--</div>
      <div class="s" id="fl-leed"></div><hr>
      <div class="l">Outflow &middot; Leesville Dam</div><div class="v fl-red"><span id="fl-lout">--</span><span class="fl-u">cfs</span></div>
      <div class="s" id="fl-lday"></div></div></div>
    <div class="fl-chev" style="grid-column:6;grid-row:1">&#8250;</div>
    <div class="fl-dn" style="grid-column:7;grid-row:1"><div class="fl-sec">Roanoke River below</div><div id="fl-g-dn"></div></div>
    <div class="fl-lee" style="grid-column:1;grid-row:2"><div class="fl-sec">Into Leesville Lake</div><div id="fl-g-lee"></div></div>
    <svg id="fl-wire"></svg>
  </div>
</div>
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
    <div class="tnowrow"><div class="bigtemp" id="t-now">--</div>
      <div class="tlake"><div class="tl1">LAKE</div><div class="tl2" id="t-lake">--</div><div class="tl3" id="t-lakec"></div></div></div>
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
    <div class="baro-wrap"><svg viewBox="0 0 300 186" preserveAspectRatio="xMidYMid meet" id="baro-svg"></svg></div>
  </div>
  <div class="wfoot left"><span id="w-moon"></span></div>
  <div class="wfoot right"><span id="w-place"></span></div>
</div>

<div class="screen" id="s-radar">
  <div id="radar-map">
    <div class="layer fbase" id="r-base"></div>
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
  <div class="mtiles">
    <div class="mt apt"><small>AIRPORT</small><b id="m-id">----</b><span id="m-name"></span></div>
    <div class="mt clock"><small>LOCAL TIME</small><b id="m-local">--:--</b><span>&nbsp;</span></div>
    <div class="mt clock"><small>METAR ISSUED</small><b id="m-obs">--:--</b><span id="m-age"></span></div>
    <div class="mt mcat-none" id="m-cat"><small>FLIGHT CATEGORY</small><b>---</b><span id="m-catw"></span></div>
  </div>
  <div class="mcols">
    <div class="mcard"><h3>CURRENT CONDITIONS<span>METAR</span></h3>
      <div class="mr"><span>Wind</span><b id="m-wind">--</b></div>
      <div class="mr"><span>Clouds</span><b id="m-clouds">--</b></div>
      <div class="mr" id="m-wxrow" style="display:none"><span>Weather</span><b id="m-wx"></b></div>
      <div class="mr"><span>Visibility</span><b id="m-vis">--</b></div>
      <div class="mr"><span>Altimeter</span><b id="m-alt">--</b></div>
      <div class="mr"><span>Temp / Dew point</span><b id="m-td">--</b></div>
      <div class="mr"><span>Field elevation</span><b id="m-elev">--</b></div>
      <div class="mr"><span>Density altitude</span><b id="m-da">--</b></div>
      <div class="mraw" id="m-raw"></div>
    </div>
    <div class="mcard"><h3>TAF FORECAST<span id="m-tafname"></span></h3><div id="m-taf"><div class="tnone">Forecast loading&hellip;</div></div></div>
  </div>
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
    <div class="tbox" id="t-alert"></div>
    <div class="tbox" id="t-range"></div>
    <div class="tbox" id="t-legend">Altitude (ft)<div class="bar"></div><div class="ends"><span>GND</span><span>10k</span><span>20k</span><span>40k+</span></div></div>
    <div class="tbox" id="t-msg">Air traffic unavailable &mdash; check the internet connection</div>
  </div>
  <div id="t-panel">
    <div id="t-list"><div id="t-head"><div class="t1">AIR TRAFFIC</div><div class="t2" id="t-count">--</div><div class="t3" id="t-src"></div></div>
      <div class="tseg" id="t-seg"></div><div id="t-rows"></div><button id="t-down"></button></div>
    <div id="t-detail"></div>
  </div>
  <div id="t-attr">Aircraft: adsb.lol, airplanes.live &amp; adsb.fi community ADS-B networks &middot; Photos: Planespotters.net &middot; Map: USGS &middot; Not for navigation</div>
</div>

<script>
const RESET_MIN = __RESET__, AUTO_CYCLE_SEC = __CYCLE__;
const FULL_POND = __FULLPOND__, LEE_FULL = __LEEFULL__;
const SCREENS = ['weather', 'info', 'charts', 'flow', 'radar', 'metar', 'traffic'];
let idx = 0, version = '', resetTimer = null;
const getStatus = window.getStatus || (async () => (await fetch('/api/status', {cache:'no-store'})).json());
const $ = id => document.getElementById(id);

$('dots').innerHTML = SCREENS.map(() => '<span></span>').join('');
function show(i) {
  idx = (i + SCREENS.length) % SCREENS.length;
  SCREENS.forEach((n, k) => $('s-' + n).classList.toggle('show', k === idx));
  [...$('dots').children].forEach((d, k) => d.classList.toggle('on', k === idx));
  $('foot').style.display = SCREENS[idx] === 'info' ? '' : 'none';     // lake reading warnings belong to the level screen
  if (SCREENS[idx] === 'weather') requestAnimationFrame(fitTemp);
  if (SCREENS[idx] === 'flow') requestAnimationFrame(flowWire);
  if (SCREENS[idx] === 'charts') requestAnimationFrame(drawLevel);
  if (SCREENS[idx] === 'radar') startRadar(); else stopRadar();
  if (SCREENS[idx] === 'traffic') startTraffic(); else stopTraffic();
  if (typeof checkAlerts === 'function' && $('alert-pop')) checkAlerts();
}
// ---------------------------------------------------------------- lake charts screen
var LC = {pts: [], range: '7D', info: null, status: null};
const LC_MS = {'1D': 864e5, '7D': 7 * 864e5, '30D': 30 * 864e5, '1Y': 365 * 864e5};
const getLevelHistory = window.getLevelHistory || (async () => (await fetch('/api/level-history', {cache:'no-store'})).json());
async function loadLevelHistory() {
  try {
    const h = await getLevelHistory();
    LC.info = h; LC.pts = (h.points || []).map(p => [p[0] * 1000, p[1]]);
    drawLevel();
  } catch (e) { console.log('level history', e); }
}
const lcF = v => v.toFixed(2);
const lcSign = v => (v > 0.004 ? '+' : v < -0.004 ? '−' : '±') + Math.abs(v).toFixed(2);
const lcCls = v => v > 0.004 ? 'lc-up' : v < -0.004 ? 'lc-down' : 'lc-flat';
const lcDay = t => new Date(t).toLocaleDateString('en-US', {month: 'short', day: 'numeric'});
function lcAt(ms) {   // reading closest to "ms ago" (null if the history doesn't reach back that far)
  const want = LC.pts.length ? LC.pts[LC.pts.length - 1][0] - ms : 0;
  if (!LC.pts.length || LC.pts[0][0] > want + 3 * 3.6e6) return null;
  let best = LC.pts[0];
  for (const p of LC.pts) { if (Math.abs(p[0] - want) < Math.abs(best[0] - want)) best = p; if (p[0] > want) break; }
  return Math.abs(best[0] - want) <= 2 * 864e5 ? best : null;
}
function lcSet(id, html, cls) { const e = $(id); e.innerHTML = html; if (cls !== undefined) e.className = 'v ' + cls; }
function drawLevel() {
  if (!$('s-charts').classList.contains('show')) return;
  const I = LC.info || {}, full = I.full_pond_ft || 795, dock = I.fixed_dock_ft || 797, s = LC.status;
  const pts = LC.pts, last = pts[pts.length - 1];
  $('lc-fp').textContent = full.toFixed(2);
  // top tiles
  const now = s && s.level_ft != null ? s.level_ft : last ? last[1] : null;
  if (now != null) {
    $('lc-now').innerHTML = lcF(now) + '<small>ft</small>';
    const d = now - full;
    $('lc-nows').textContent = Math.abs(d) < 0.005 ? 'At full pond' : `${Math.abs(d).toFixed(2)} ft ${d < 0 ? 'below' : 'above'} full pond`;
    $('lc-fp').style.display = Math.abs(d) < 0.005 ? 'none' : '';
    $('lc-cnow').textContent = lcF(now);
  }
  if (s && s.direction) {
    const r = s.rate_ft_per_hr || 0, dir = s.direction;
    const e = $('lc-rate');
    e.className = 'lc-rate ' + (dir === 'rising' ? 'lc-up' : dir === 'falling' ? 'lc-down' : 'lc-flat');
    e.innerHTML = dir === 'steady' ? '&#9679; Steady' : `${dir === 'rising' ? '&#9650; Rising' : '&#9660; Falling'} ${(r * 12).toFixed(2)} in/hr`;
  }
  [['lc-d1', 864e5, 'yesterday'], ['lc-d7', 7 * 864e5], ['lc-d30', 30 * 864e5]].forEach(([id, ms, word]) => {
    const p = last && lcAt(ms);
    if (!p) { $(id).textContent = '--'; $(id).className = ''; $(id + 's').textContent = 'Building history'; return; }
    const d = last[1] - p[1];
    $(id).textContent = lcSign(d) + ' ft'; $(id).className = lcCls(d);
    $(id + 's').textContent = `${lcF(p[1])} ${word ? word : 'on ' + lcDay(p[0])}`;
  });
  // level in context
  const yr = new Date().getFullYear(), ys = pts.filter(p => new Date(p[0]).getFullYear() === yr);
  const rl = I.record_low_ft || 787.6;
  $('lc-rec').textContent = lcF(rl); $('lc-recl').textContent = `Record low · ${I.record_low_year || ''}`;
  $('lc-barlo').textContent = `${lcF(rl)} record low`;
  let ylo = null, yhi = null;
  const yseed = I.year_seed && I.year_seed.year === yr ? I.year_seed : null;   // known low/high for this year from before the Pi's history
  const ycand = ys.concat(yseed ? ['low', 'high'].filter(k => yseed[k]).map(k => [yseed[k][0] * 1000, yseed[k][1]]) : []);
  for (const p of ycand) { if (!ylo || p[1] < ylo[1]) ylo = p; if (!yhi || p[1] > yhi[1]) yhi = p; }
  const part = !yseed && ys.length && new Date(ys[0][0]) > new Date(yr, 0, 8);   // history doesn't reach back to New Year yet
  const ylab = (w, p) => !p ? `This year's ${w}` : part ? `${w === 'low' ? 'Low' : 'High'} since ${lcDay(ys[0][0])}` : `This year's ${w} · ${lcDay(p[0])}`;
  $('lc-ylo').textContent = ylo ? lcF(ylo[1]) : '--'; $('lc-ylol').textContent = ylab('low', ylo);
  $('lc-yhi').textContent = yhi ? lcF(yhi[1]) : '--'; $('lc-yhil').textContent = ylab('high', yhi);
  const bl = Math.min(rl, now || rl) - 1.5, bh = Math.max(dock + .5, (now || 0) + .5), bp = v => ((v - bl) / (bh - bl) * 100).toFixed(1) + '%';
  $('lc-bar').innerHTML = `<i style="left:${bp(rl)};background:#ffd166"></i>` + (ylo ? `<i style="left:${bp(ylo[1])};background:#ff8a65"></i>` : '') +
    `<i style="left:${bp(full)};background:#f2f6fa"></i>` + (now != null ? `<i style="left:${bp(now)};background:#4ea3ff;width:.7vh"></i>` : '');
  // range tiles + chart
  const el = $('lc-chart'), span = LC_MS[LC.range], t1 = last ? last[0] : Date.now(), t0 = t1 - span;
  const sel = pts.filter(p => p[0] >= t0);
  [...$('lc-seg').children].forEach(b => b.classList.toggle('on', b.dataset.r === LC.range));
  let covered = 0;   // how much of the range the saved readings cover (gaps over 6 hours don't count)
  for (let i = 1; i < sel.length; i++) { const g = sel[i][0] - sel[i - 1][0]; if (g <= 6 * 3.6e6) covered += g; }
  if (sel.length) covered += Math.min(sel[0][0] - t0, 3.6e6);
  const full_ = covered >= 0.8 * span;
  const gifChart = () => {   // not enough of our own readings yet: show smithmountainlakelevel.com's chart for this range
    const gif = {'1D': 'week', '7D': 'week', '30D': 'month', '1Y': 'year'}[LC.range];
    const left = Math.max(1, Math.ceil((0.8 * span - covered) / 864e5));
    el.innerHTML = `<img class="lc-gif" src="/chart/${gif}.gif?v=${version}" alt="">` +
      `<div class="lc-gifnote">Chart from smithmountainlakelevel.com. The Pi draws its own in about ${left} day${left === 1 ? '' : 's'}.</div>`;
  };
  if (sel.length < 2) {
    ['lc-lo', 'lc-hi', 'lc-avg', 'lc-chg'].forEach(id => { $(id).textContent = '--'; $(id + 's').textContent = ''; });
    gifChart();
    return;
  }
  let lo = sel[0], hi = sel[0], sum = 0;
  for (const p of sel) { if (p[1] < lo[1]) lo = p; if (p[1] > hi[1]) hi = p; sum += p[1]; }
  let wsum = 0, wt = 0;   // time-weighted, so stretches with more frequent readings don't count extra
  for (let i = 1; i < sel.length; i++) { const g = Math.min(sel[i][0] - sel[i - 1][0], 6 * 3.6e6); wsum += g * (sel[i][1] + sel[i - 1][1]) / 2; wt += g; }
  const avg = wt ? wsum / wt : sum / sel.length, chg = sel[sel.length - 1][1] - sel[0][1];
  if (I.year_seed && I.year_seed.low && I.year_seed.low[0] * 1000 >= t0 && I.year_seed.low[1] < lo[1]) lo = [I.year_seed.low[0] * 1000, I.year_seed.low[1]];
  $('lc-lo').textContent = lcF(lo[1]); $('lc-los').textContent = LC.range === '1D' ? fmtTime(new Date(lo[0])) : lcDay(lo[0]);
  $('lc-hi').textContent = lcF(hi[1]); $('lc-his').textContent = LC.range === '1D' ? fmtTime(new Date(hi[0])) : lcDay(hi[0]);
  $('lc-avg').textContent = full_ ? lcF(avg) : '--';
  $('lc-avgs').textContent = full_ ? `${sel.length.toLocaleString()} readings` : 'Needs more readings';
  lcSet('lc-chg', lcSign(chg) + '<small>ft</small>', lcCls(chg));
  $('lc-chgs').textContent = (sel[0][0] - t0 > 0.1 * span ? 'since first reading, ' : 'since ') + (LC.range === '1D' ? fmtTime(new Date(sel[0][0])) + ' yesterday' : lcDay(sel[0][0]));
  if (!full_) { gifChart(); return; }
  // chart (drawn in screen pixels; k scales text with the display height)
  const W = el.clientWidth, H = el.clientHeight, k = window.innerHeight / 1200;
  const padL = 78 * k, padR = 16 * k, padT = 14 * k, padB = 44 * k;
  const ymin = Math.floor(lo[1] - 0.4), ymax = Math.max(dock + 0.5, Math.ceil(hi[1] + 0.4));
  const step = ymax - ymin > 8 ? 2 : ymax - ymin > 3 ? 1 : 0.5;
  const x = t => padL + (t - t0) / span * (W - padL - padR), y = v => padT + (ymax - v) / (ymax - ymin) * (H - padT - padB);
  const fs = 22 * k;
  let g = '';
  for (let v = Math.ceil(ymin / step) * step; v <= ymax + 1e-9; v += step)
    g += `<line x1="${padL}" x2="${W - padR}" y1="${y(v)}" y2="${y(v)}" stroke="#1f4466" stroke-width="${1.5 * k}"/>` +
         `<text x="${padL - 12 * k}" y="${y(v) + fs * .36}" fill="#9db3c7" font-size="${fs}" text-anchor="end">${step < 1 ? v.toFixed(1) : v}</text>`;
  const n = {'1D': 6, '7D': 7, '30D': 6, '1Y': 12}[LC.range];
  for (let i = 1; i <= n; i++) {
    const t = t0 + i * span / n, d = new Date(t);
    const lab = LC.range === '1D' ? d.toLocaleTimeString('en-US', {hour: 'numeric'}) :
                LC.range === '1Y' ? d.toLocaleDateString('en-US', {month: 'short'}) : lcDay(t);
    g += `<text x="${x(t)}" y="${H - 10 * k}" fill="#9db3c7" font-size="${fs}" text-anchor="${i === n ? 'end' : 'middle'}">${lab}</text>`;
  }
  // gaps of more than 6 hours (Pi off, site down) break the line instead of drawing a straight ramp
  const every = Math.max(1, Math.floor(sel.length / W)), draw = sel.filter((p, i) => i % every === 0 || i === sel.length - 1);  // about one point per pixel
  const segs = [[]];
  draw.forEach((p, i) => { if (i && p[0] - draw[i - 1][0] > 6 * 3.6e6 * every) segs.push([]); segs[segs.length - 1].push(p); });
  let body = '';
  for (const sg of segs) {
    const line = sg.map(p => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(' ');
    body += `<polygon points="${x(sg[0][0]).toFixed(1)},${y(ymin)} ${line} ${x(sg[sg.length - 1][0]).toFixed(1)},${y(ymin)}" fill="url(#lcfill)"/>` +
            `<polyline points="${line}" fill="none" stroke="#8cc4ff" stroke-width="${2.5 * k}" stroke-linejoin="round"/>`;
  }
  const lab = (v, c, text, dash) => v > ymin && v < ymax ?
    `<line x1="${padL}" x2="${W - padR}" y1="${y(v)}" y2="${y(v)}" stroke="${c}" stroke-width="${3 * k}" ${dash ? `stroke-dasharray="${10 * k} ${8 * k}"` : ''}/>` +
    `<rect x="${padL + 10 * k}" y="${y(v) - 16 * k}" width="${(text.length * 13 + 22) * k}" height="${32 * k}" rx="${7 * k}" fill="${c}"/>` +
    `<text x="${padL + 20 * k}" y="${y(v) + 7.5 * k}" fill="#fff" font-size="${20 * k}" font-weight="700">${text}</text>` : '';
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}"><defs><linearGradient id="lcfill" x1="0" x2="0" y1="0" y2="1">` +
    `<stop offset="0" stop-color="#3d8bd9" stop-opacity=".75"/><stop offset="1" stop-color="#3d8bd9" stop-opacity=".18"/></linearGradient></defs>` +
    g + body + lab(dock, '#c23b38', `FIXED DOCK ${dock}`) + lab(full, '#2f7fd8', `FULL POND ${full}`) +
    lab(avg, '#5f6f3a', 'AVG ' + avg.toFixed(2), true) +
    `<circle cx="${x(last[0])}" cy="${y(last[1])}" r="${7 * k}" fill="#fff"/></svg>`;
}
$('lc-seg').addEventListener('click', e => {   // 1D / 7D / 30D / 1Y
  const b = e.target.closest('button'); if (!b) return;
  e.stopPropagation(); touched();
  LC.range = b.dataset.r; drawLevel();
});
window.addEventListener('resize', drawLevel);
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
let hintT = null;   // show the faint edge arrows for a few seconds after any touch
function navHint() {
  document.querySelectorAll('.nav').forEach(b => b.classList.add('hint'));
  clearTimeout(hintT); hintT = setTimeout(() => document.querySelectorAll('.nav').forEach(b => b.classList.remove('hint')), 4000);
}
document.addEventListener('pointerdown', navHint, true);
navHint();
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
  fitTemp();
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
function fillTiles(el, urlFor, fbFor) {
  const W = el.clientWidth || innerWidth, H = el.clientHeight || innerHeight, T = 256 * R_SCALE, n = 2 ** rz;
  const [cx, cy] = mercPx(RADAR.lat, RADAR.lon, rz).map(v => v * R_SCALE);
  const ox = cx - W / 2, oy = cy - H / 2;
  let html = '';
  for (let ty = Math.floor(oy / T); ty <= Math.floor((oy + H) / T); ty++) {
    if (ty < 0 || ty >= n) continue;
    for (let tx = Math.floor(ox / T); tx <= Math.floor((ox + W) / T); tx++) {
      const x = ((tx % n) + n) % n;
      const fb = fbFor ? ` data-fb="${fbFor(rz, x, ty)}" onerror="if(this.dataset.fb){this.src=this.dataset.fb;this.dataset.fb=''}"` : '';
      html += `<img src="${urlFor(rz, x, ty)}"${fb} style="left:${Math.round(tx * T - ox)}px;top:${Math.round(ty * T - oy)}px;width:${T}px;height:${T}px" alt="">`;
    }
  }
  el.innerHTML = html;
}
// Flat radar base map: dark gray background + major lakes and rivers, state lines, highways and
// big-city names, drawn by USGS's public-domain National Map services in our own colors (no terrain).
const NM_CARTO = 'https://carto.nationalmap.gov/arcgis/rest/services/';
const NM_HYDRO = 'https://hydro.nationalmap.gov/arcgis/rest/services/nhd/MapServer/export';
const CITY_MIN_POP = 95000;          // Roanoke-size and larger, plus a few regional cities:
const CITY_FILTER = `(POPULATION >= ${CITY_MIN_POP} OR (STATE_NAME = 'Kentucky' AND POPULATION >= 60000)` +
                    ` OR (STATE_NAME = 'West Virginia' AND PLACE_NAME = 'Charleston')) AND PLACE_NAME <> 'Lexington-Fayette'`;
const EXTRA_CITIES = [['Lexington', 38.0406, -84.5037]];   // drawn here so the label reads "Lexington", not "Lexington-Fayette"
const NOLINE = {type: 'esriSLS', style: 'esriSLSNull', color: [0, 0, 0, 0], width: 0};
const dyn = (id, src, extra) => Object.assign({id, source: {type: 'mapLayer', mapLayerId: src}, minScale: 0, maxScale: 0}, extra);
const MAP_STYLE = {
  water: [dyn(901, 10, {definitionExpression: 'AREASQKM >= 8', drawingInfo: {renderer: {type: 'simple',
            symbol: {type: 'esriSFS', style: 'esriSFSSolid', color: [46, 84, 122, 255], outline: NOLINE}}}}),
          dyn(902, 4, {definitionExpression: 'StreamOrde >= 7', drawingInfo: {renderer: {type: 'simple',
            symbol: {type: 'esriSLS', style: 'esriSLSSolid', color: [56, 98, 140, 255], width: 1.6}}}})],
  states: [dyn(911, 21, {drawingInfo: {renderer: {type: 'simple', symbol: {type: 'esriSFS', style: 'esriSFSNull',
            color: [0, 0, 0, 0], outline: {type: 'esriSLS', style: 'esriSLSSolid', color: [178, 188, 200, 230], width: 1.5}}}}})],
  cities: [dyn(921, 24, {definitionExpression: CITY_FILTER, drawingInfo: {
            renderer: {type: 'simple', symbol: {type: 'esriSFS', style: 'esriSFSNull', color: [0, 0, 0, 0], outline: NOLINE}},
            showLabels: true, labelingInfo: [{labelExpression: '[PLACE_NAME]', useCodedValues: false, minScale: 0, maxScale: 0,
              labelPlacement: 'esriServerPolygonPlacementAlwaysHorizontal',
              symbol: {type: 'esriTS', color: [236, 241, 246, 255], haloColor: [24, 28, 33, 255], haloSize: 1.6,
                       font: {family: 'Arial', size: 11, weight: 'bold'}}}]}})],
};
const merc = (lat, lon) => [lon * 20037508.34 / 180, Math.log(Math.tan((90 + lat) * Math.PI / 360)) * 6378137];
function nmBox(lat, lon, res, W, H) {
  const mx = lon * 20037508.34 / 180, my = Math.log(Math.tan((90 + lat) * Math.PI / 360)) * 6378137;
  return [mx - W / 2 * res, my - H / 2 * res, mx + W / 2 * res, my + H / 2 * res].map(v => v.toFixed(1)).join(',');
}
function nmUrl(base, box, W, H, k, extra) {
  return `${base}?bbox=${box}&bboxSR=3857&imageSR=3857&size=${Math.round(W * k)},${Math.round(H * k)}` +
         `&dpi=${Math.round(96 * k * 1.35)}&format=png32&transparent=true&f=image&${extra}`;
}
function flatLayers(lat, lon, res, W, H, k) {
  const box = nmBox(lat, lon, res, W, H), enc = x => encodeURIComponent(JSON.stringify(x));
  const gov = NM_CARTO + 'govunits/MapServer/export', trn = NM_CARTO + 'transportation/MapServer/export';
  // each layer has a plainer fallback in case the styled request is ever refused
  const img = (cls, url, fb) => `<img class="${cls}" src="${url}"${fb ? ` data-fb="${fb}"` : ''}
    onerror="if(this.dataset.fb){this.src=this.dataset.fb;this.dataset.fb='';this.classList.add('fbk')}else{this.style.display='none'}"
    style="left:0;top:0;width:${W}px;height:${H}px" alt="">`;
  return img('fb-water', nmUrl(NM_HYDRO, box, W, H, k, 'dynamicLayers=' + enc(MAP_STYLE.water))) +
         img('fb-lines', nmUrl(gov, box, W, H, k, 'dynamicLayers=' + enc(MAP_STYLE.states)),
             nmUrl(gov, box, W, H, k, 'layers=show:21,22')) +
         img('fb-roads', nmUrl(trn, box, W, H, k, 'layers=show:8,9,29,30')) +
         img('fb-labels', nmUrl(gov, box, W, H, k, 'dynamicLayers=' + enc(MAP_STYLE.cities)),
             nmUrl(gov, box, W, H, k, 'layers=show:4&layerDefs=' + enc({4: CITY_FILTER}))) +
         EXTRA_CITIES.map(([name, la, lo]) => {
           const [cx, cy] = merc(lat, lon), [px, py] = merc(la, lo);
           const x = W / 2 + (px - cx) / res, y = H / 2 - (py - cy) / res;
           return x < -100 || y < -30 || x > W + 100 || y > H + 30 ? '' :
             `<div class="fb-city" style="left:${x.toFixed(0)}px;top:${y.toFixed(0)}px">${name}</div>`;
         }).join('');
}
function drawBase() {
  const el = $('r-base'), W = el.clientWidth || innerWidth, H = el.clientHeight || innerHeight;
  const res = 156543.03392 / 2 ** rz / R_SCALE;
  el.innerHTML = flatLayers(RADAR.lat, RADAR.lon, res, W, H, 1);
}
// NOAA MRMS composite: quality-controlled, so birds, insects and ground clutter are filtered out.
// If an MRMS tile isn't available, that tile falls back to the raw NEXRAD mosaic.
const TILECACHE = 'https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/';
function mrmsLayer(t) {
  const p = n => String(n).padStart(2, '0');
  return `mrms::lcref-${t.getUTCFullYear()}${p(t.getUTCMonth() + 1)}${p(t.getUTCDate())}${p(t.getUTCHours())}${p(t.getUTCMinutes())}`;
}
const radarUrl = (off, stamp) => (z, x, y) =>
  `${TILECACHE}${mrmsLayer(new Date(stamp - off * 60000))}/${z}/${x}/${y}.png`;
const radarFb = (off, stamp) => (z, x, y) =>
  `${IEM}${off ? '-m' + String(off).padStart(2, '0') + 'm' : ''}/${z}/${x}/${y}.png?v=${stamp}`;

function drawRadarFrames() {
  const stamp = (rValid || mrmsNow()).getTime();
  $('r-frames').innerHTML = R_OFFSETS.map(() => '<div class="layer frame"></div>').join('');
  [...$('r-frames').children].forEach((el, i) => fillTiles(el, radarUrl(R_OFFSETS[i], stamp), radarFb(R_OFFSETS[i], stamp)));
  $('r-prog').innerHTML = R_OFFSETS.map(() => '<span></span>').join('');
}
function drawMap() {
  drawBase();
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
const mrmsNow = () => new Date(Math.floor((Date.now() - 6 * 60000) / 120000) * 120000);   // newest MRMS scan, allowing for processing time
async function pollRadar() {
  const v = mrmsNow();
  $('r-msg').style.display = navigator.onLine === false ? 'block' : 'none';
  if (!rValid || v.getTime() - rValid.getTime() >= 4 * 60000) { rValid = v; drawRadarFrames(); showFrame(rFrame); }
}
function startRadar() {
  if (rActive) return;
  rActive = true;
  $('r-place').textContent = RADAR.label;
  drawBase();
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
  const M = A.metar, CATW = {VFR: 'Visual flight rules', MVFR: 'Marginal VFR', IFR: 'Instrument flight rules', LIFR: 'Low IFR'};
  $('m-id').textContent = M.station;
  $('m-name').textContent = (M.name || '').replace(/, US$/, '');
  $('m-cat').className = 'mt mcat-' + (M.category || 'none');
  $('m-cat').querySelector('b').textContent = M.category || '---';
  $('m-catw').textContent = CATW[M.category] || '';
  if (M.obs_time) {
    const t = new Date(M.obs_time), mins = Math.round((Date.now() - t.getTime()) / 60000);
    $('m-obs').textContent = fmtTime(t);
    $('m-age').textContent = mins < 90 ? `${mins} min ago` : `${Math.round(mins / 60)} hours ago`;
    $('m-age').style.color = mins > 120 ? '#ff8a8a' : '';
  }
  $('m-wind').textContent = M.wind;
  $('m-clouds').textContent = M.clouds;
  $('m-wxrow').style.display = M.wx ? '' : 'none';
  $('m-wx').textContent = M.wx || '';
  $('m-vis').textContent = M.vis;
  $('m-alt').textContent = M.altim != null ? M.altim.toFixed(2) + ' inHg' : '--';
  $('m-td').textContent = `${M.temp != null ? M.temp.toFixed(1) : '--'}°C / ${M.dewp != null ? M.dewp.toFixed(1) : '--'}°C`;
  $('m-elev').textContent = M.elev != null ? M.elev.toLocaleString() + ' ft' : '--';
  $('m-da').textContent = M.da != null ? `${M.da > 0 ? '+' : ''}${M.da.toLocaleString()} ft` : '--';
  $('m-raw').textContent = M.raw || '';
  $('m-tafname').textContent = M.station;
  const T = A.taf || [], today = new Date().getDate();
  const h = d => d.toLocaleTimeString([], {hour: 'numeric'});
  $('m-taf').innerHTML = T.length ? T.slice(0, 7).map(p => {
    const f = new Date(p.from), to = new Date(p.to);
    const day = f.getDate() !== today ? f.toLocaleDateString([], {weekday: 'short'}) + ' ' : '';
    return `<div class="tafrow"><div class="chip mcat-${p.category || 'none'}">${p.category || '--'}</div><div style="min-width:0">
      <div class="tt">${day}${h(f)} – ${h(to)}${p.change ? `<em>${p.change}</em>` : ''}</div>
      <div class="td">${[p.wind, p.vis, p.clouds, p.wx].filter(Boolean).join(' · ')}</div></div></div>`;
  }).join('') : '<div class="tnone">No forecast available right now</div>';
}
setInterval(() => { $('m-local').textContent = fmtTime(new Date()); }, 1000);

const fmtTime = d => d.toLocaleTimeString([], {hour:'numeric', minute:'2-digit'});
const fmtDate = d => d.toLocaleDateString([], {weekday:'short', month:'short', day:'numeric', year:'numeric'});
// ---- Project Flow screen ----
const fmtN = v => v == null ? '--' : Math.round(v).toLocaleString('en-US');
const fmtS = v => v == null ? '--' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(Math.round(v)).toLocaleString('en-US');
function flowCard(g, id) {
  if (!g) return '';
  const old = g.time && (Date.now() - new Date(g.time).getTime()) > 6 * 3.6e6;
  return `<div class="fl-g${old ? ' old' : ''}"${id ? ` id="${id}"` : ''} style="${id ? 'margin:0' : ''}"><div class="n">${g.name}</div>` +
         `<div class="v">${fmtN(g.cfs)}<small>cfs</small></div></div>`;
}
function flowWire() {
  const body = $('fl-body'), p = $('fl-pigg'), l = $('fl-leecard'), w = $('fl-wire');
  if (!body || !p || !l || !body.offsetWidth) { if (w) w.innerHTML = ''; return; }
  const b = body.getBoundingClientRect(), pr = p.getBoundingClientRect(), lr = l.getBoundingClientRect();
  const y = pr.top + pr.height / 2 - b.top, x1 = pr.right - b.left, x2 = lr.left + lr.width / 2 - b.left, y2 = lr.bottom - b.top;
  const r = Math.min(14, (y - y2) / 2), a = innerHeight * 0.012;
  w.innerHTML = `<path d="M${x1} ${y} H${x2 - r} Q${x2} ${y} ${x2} ${y - r} V${y2 + 6}" fill="none" stroke="#7d8db0" stroke-width="3"/>` +
    `<path d="M${x2 - a} ${y2 + a + 6} L${x2} ${y2 + 6} L${x2 + a} ${y2 + a + 6}" fill="none" stroke="#7d8db0" stroke-width="3"/>`;
}
addEventListener('resize', flowWire);
function renderFlow(f) {
  if (!f) return;
  const g = f.gauges || {};
  $('fl-g-in').innerHTML = ['roanoke', 'blackwater', 'backcreek'].map(k => flowCard(g[k])).join('') ||
    '<div class="fl-tot">No gauge readings yet</div>';
  $('fl-g-lee').innerHTML = flowCard(g.pigg, 'fl-pigg');
  $('fl-g-dn').innerHTML = ['altavista', 'brookneal'].map(k => flowCard(g[k])).join('');
  const tr = f.gauged_trend;
  $('fl-tot').innerHTML = f.gauged_total == null ? '' : `Gauged total <b>${fmtN(f.gauged_total)}</b> cfs` +
    (tr == null ? '' : ` &middot; <b class="${tr > 0 ? 'fl-green' : tr < 0 ? 'fl-orange' : ''}">` +
      `${Math.abs(tr) < 1 ? 'steady' : (tr > 0 ? 'rising ' : 'falling ') + Math.abs(tr).toFixed(0) + ' cfs/hr'}</b>`);
  if (f.sml_ft != null) {
    const d = f.sml_ft - FULL_POND;
    $('fl-sml').textContent = f.sml_ft.toFixed(2);
    $('fl-smld').textContent = Math.abs(d) < 0.005 ? `At full pond (${FULL_POND.toFixed(2)})` :
      `${Math.abs(d).toFixed(2)} ft ${d < 0 ? 'below' : 'above'} full pond (${FULL_POND.toFixed(2)})`;
    $('fl-fill').style.height = Math.max(0, Math.min(100, (f.sml_ft - 785) / (FULL_POND - 785) * 100)) + '%';
  }
  if (f.lee_ft != null) {
    const d = f.lee_ft - LEE_FULL;
    $('fl-lee').textContent = f.lee_ft.toFixed(2);
    $('fl-leed').textContent = Math.abs(d) < 0.005 ? `At full pond (${LEE_FULL.toFixed(2)})` :
      `${Math.abs(d).toFixed(2)} ft ${d < 0 ? 'below' : 'above'} full (${LEE_FULL.toFixed(0)})`;
  }
  $('fl-lout').textContent = fmtN(f.lee_out_cfs);
  $('fl-out').textContent = f.lee_out_cfs == null ? '--' : fmtN(f.lee_out_cfs) + ' cfs';
  $('fl-lday').textContent = f.lee_out_day_cfs == null ? 'last hour average' : `24-hr average ${fmtN(f.lee_out_day_cfs)} cfs`;
  $('fl-in').textContent = f.inflow_cfs == null ? '--' : fmtN(f.inflow_cfs) + ' cfs';
  $('fl-net').textContent = f.net_cfs == null ? '--' : fmtS(f.net_cfs) + ' cfs';
  $('fl-net').className = 'v' + (f.net_cfs > 0 ? ' fl-green' : f.net_cfs < 0 ? ' fl-orange' : '');
  const cd = f.change_days || 0;
  $('fl-chl').textContent = (cd >= 29 || !cd ? '30' : cd) + '-day change';
  $('fl-ch').textContent = f.change_ft == null ? (f.sml_ft == null ? '--' : 'building') : (f.change_ft > 0 ? '+' : f.change_ft < 0 ? '−' : '') +
    Math.abs(f.change_ft).toFixed(2) + ' ft';
  $('fl-ch').className = 'v' + (f.change_ft == null ? '' : f.change_ft >= 0 ? ' fl-blue' : ' fl-orange');
  const t = s => s ? fmtTime(new Date(s)) : '--';
  const stale = f.aep_time && (Date.now() - new Date(f.aep_time).getTime()) > 3 * 3.6e6;
  $('fl-time').innerHTML = `USGS ${t(f.usgs_time)} &middot; <span class="${stale ? 'stale' : ''}">AEP ${t(f.aep_time)}</span>` +
    (!f.gauges && f.sml_ft == null ? ' &middot; <span class="stale">waiting for first reading</span>' : '');
  if (SCREENS[idx] === 'flow') requestAnimationFrame(flowWire);
}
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
      // same reading beside the outdoor temperature on the weather screen
      const ageH = s.water_temp_time ? (Date.now() - new Date(s.water_temp_time).getTime()) / 3.6e6 : 0;
      const ago = ageH >= 48 ? `${Math.round(ageH / 24)} days ago` : `${Math.round(ageH)} hr ago`;
      $('t-lake').innerHTML = ageH > 24 * 7 ? '--' : s.water_temp_f.toFixed(1) + '&deg;';
      $('t-lake').classList.toggle('stale', old);
      $('t-lakec').innerHTML = old ? (ageH > 24 * 7 ? 'no recent reading' : ago) : dl === 0 ? 'Steady' :
        `${dl < 0 ? '&#9660;' : '&#9650;'} ${Math.abs(dl).toFixed(1)}&deg;/hr`;
      if (old) $('wtc').innerHTML = 'Last reading ' + ago;
      fitTemp();
    } else { $('t-lake').innerHTML = '--'; $('t-lakec').innerHTML = ''; fitTemp(); }
    if (s.reading_time) {
      const d = new Date(s.reading_time);
      $('time').textContent = fmtTime(d);
      $('date').textContent = fmtDate(d);
      const ageHrs = (Date.now() - d.getTime()) / 3.6e6;
      if (ageHrs > 3) { st.textContent = 'No new reading for ' + Math.floor(ageHrs) + ' hours'; st.className = 'stale'; }
      else { st.textContent = ''; st.className = ''; }
    }
    LC.status = s;
    if (s.chart_version !== version) { version = s.chart_version || ''; loadLevelHistory(); } else drawLevel();
    try { renderWeather(s.weather); } catch (e) { console.log('weather', e); }
    try { renderMetar(s.aviation); } catch (e) { console.log('metar', e); }
    try { renderFlow(s.flow); } catch (e) { console.log('flow', e); }
  } catch (e) {
    st.textContent = 'Display offline'; st.className = 'stale';
  }
}
show(0);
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
const isHeli = a => /helicopter/i.test((a.cat || '') + ' ' + (a.typeName || '')) || isChinook(a);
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
  const el = $('t-map'), W = el.clientWidth || innerWidth * .678, H = el.clientHeight || innerHeight;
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
const wxTile = (z, x, y) => `${TILECACHE}${mrmsLayer(mrmsNow())}/${z}/${x}/${y}.png`;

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

// map icons by size: [path, scale].  Nose points up; all fit in a -20..20 box.
const AC_SHAPES = {
  light:    ['M0,-13 L2.4,-11.5 L2.6,-6 L15,-6 L15,-1 L2.4,-1 L1.5,9 L6.5,9 L6.5,12.8 L1.2,12.8 L0,14 L-1.2,12.8 L-6.5,12.8 L-6.5,9 L-1.5,9 L-2.4,-1 L-15,-1 L-15,-6 L-2.6,-6 L-2.4,-11.5 Z', .98],
  small:    ['M0,-16 L1.9,-12 L2,-3 L12.5,3.6 L12.5,6 L2,3 L1.6,11.5 L6.2,14.6 L6.2,16.6 L0,15.6 L-6.2,16.6 L-6.2,14.6 L-1.6,11.5 L-2,3 L-12.5,6 L-12.5,3.6 L-2,-3 L-1.9,-12 Z ' +
            'M1.9,5.5 L4.8,5.5 L4.8,10.5 L1.9,10.5 Z M-4.8,5.5 L-1.9,5.5 L-1.9,10.5 L-4.8,10.5 Z', .9],
  airliner: [PLANE + ' M5.6,-3.6 L8.2,-3.6 L8.2,1.6 L5.6,1.6 Z M-8.2,-3.6 L-5.6,-3.6 L-5.6,1.6 L-8.2,1.6 Z', 1.08],
  heavy:    ['M0,-19 L3.4,-13 L3.4,-4 L19,5 L19,8.5 L3.4,4 L2.8,13 L7.5,17 L7.5,19.5 L0,17.5 L-7.5,19.5 L-7.5,17 L-2.8,13 L-3.4,4 L-19,8.5 L-19,5 L-3.4,-4 L-3.4,-13 Z ' +
            'M7,-3.2 L9.6,-3.2 L9.6,2.4 L7,2.4 Z M12.4,-.2 L15,-.2 L15,5.4 L12.4,5.4 Z M-9.6,-3.2 L-7,-3.2 L-7,2.4 L-9.6,2.4 Z M-15,-.2 L-12.4,-.2 L-12.4,5.4 L-15,5.4 Z', 1.25],
  fighter:  ['M0,-17 L2,-9 L3,-2 L13,8 L13,10.5 L3,9 L4,15 L4,16.5 L0,15 L-4,16.5 L-4,15 L-3,9 L-13,10.5 L-13,8 L-3,-2 L-2,-9 Z', .9],
  glider:   ['M0,-9 L1,-6 L1,-3 L19,-2 L19,0 L1,0 L.6,11 L4,11 L4,12.6 L-4,12.6 L-4,11 L-.6,11 L-1,0 L-19,0 L-19,-2 L-1,-3 L-1,-6 Z', .9],
};
const acShape = a => AC_SHAPES[a.size] || AC_SHAPES[a.kind === 'commercial' ? 'airliner' : 'light'];
const acPlane = (a, col, sc, sw) => { const [d, k] = acShape(a);
  return `<path d="${d}" fill="${col}" stroke="#000" stroke-width="${(sw / k).toFixed(2)}" stroke-linejoin="round" transform="rotate(${a.trk || 0}) scale(${(sc * k).toFixed(3)})"/>`; };

// CH-47 Chinook: long body, tandem three-blade rotors turning opposite ways
const isChinook = a => /^(H47|H46|B234|BV234|CH47|MH47|HH47)$/i.test(a.type || '') ||
  /chinook|\b[cmh]h-?47|\bch-?46|sea knight|vertol\s*107|(boeing|vertol)[^,]*\b234\b/i.test(a.typeName || '');
const CHINOOK_BODY = 'M-2.8,-16.5 Q0,-19.5 2.8,-16.5 L3.3,13 Q3.3,17.5 0,18.5 Q-3.3,17.5 -3.3,13 Z ' +
                     'M3.3,-3 L5.4,-3 L5.4,8 L3.3,8 Z M-5.4,-3 L-3.3,-3 L-3.3,8 L-5.4,8 Z';
const chinookRotor = (y, cls, fill, stroke) => `<g transform="translate(0,${y})"><g${cls ? ` class="${cls}"` : ' transform="rotate(30)"'}>` +
  [0, 120, 240].map(r => `<path d="M-1.4,0 L1.4,0 L1.1,-15.5 L-1.1,-15.5 Z" transform="rotate(${r})" fill="${fill}"${stroke ? ` stroke="${stroke}" stroke-width="1"` : ''}/>`).join('') +
  `<circle r="1.8" fill="${fill}"${stroke ? ` stroke="${stroke}" stroke-width="1"` : ''}/></g></g>`;
const chinookSvg = (col, spin, stroke, bladeFill) =>
  `<path d="${CHINOOK_BODY}" fill="${col}"${stroke ? ` stroke="${stroke}" stroke-width="1"` : ''}/>` +
  chinookRotor(-11.5, spin ? 'rotor' : '', bladeFill, stroke) + chinookRotor(12, spin ? 'rotor rev' : '', bladeFill, stroke);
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
    const heli = isHeli(a);
    svg += `<g class="ac${a.emergency ? ' emerg' : ''}" data-hex="${a.hex}" opacity="${tMatch(a) || sel || a.emergency ? 1 : .3}" transform="translate(${x.toFixed(1)},${y.toFixed(1)})">` +
      `<circle r="${4 * H}" fill="transparent"/>` +
      (sel ? `<circle class="sel-ring" r="${3.2 * H}"/>` : '') +
      (isChinook(a) ? `<g transform="rotate(${a.trk || 0}) scale(${sc * 1.25 * 1.15})">${chinookSvg(col, a.alt !== 'ground', '#000', '#f2f6fa')}</g>`
      : heli ? `<g transform="rotate(${a.trk || 0}) scale(${sc * 1.25})"><path d="${HELI_BODY}" fill="${col}" stroke="#000" stroke-width="1" transform="scale(1.5)"/>${a.alt === 'ground' ? HELI_ROTOR.replace(' class="rotor"', ' transform="rotate(45)"') : HELI_ROTOR}</g>`
            : acPlane(a, col, sc * 1.25, 1.6));
    if (labelled.has(a.hex)) {
      const lx = labelled.get(a.hex) * 2.6 * H, an = lx < 0 ? ' text-anchor="end"' : '';
      svg += `<text class="lbl1" x="${lx}" y="${-.4 * H}"${an}>${esc(nameOf(a))}</text>` +
             `<text class="lbl2" x="${lx}" y="${1.9 * H}"${an} fill="${col}">${fmtAltShort(a.alt)}${vArrow(a.vr)}${a.gs ? ' ' + Math.round(a.gs) + 'kt' : ''}</text>`;
    }
    svg += '</g>';
  });
  $('t-svg').innerHTML = svg;
}

function fitTemp() {   // shrink the outdoor number until it and the lake readout fit inside the box
  const el = $('t-now'), row = el && el.parentNode, lake = row && row.querySelector('.tlake');
  if (!row || !row.clientWidth) return;
  el.style.fontSize = '';
  let fs = parseFloat(getComputedStyle(el).fontSize);
  const avail = () => row.clientWidth - lake.offsetWidth - parseFloat(getComputedStyle(row).columnGap || 0) - 8;
  while (el.scrollWidth > avail() && fs > 30) { fs *= 0.95; el.style.fontSize = fs + 'px'; }
}
window.addEventListener('resize', fitTemp);
function tDownUpdate() {   // "more below" button for the scrolling list
  const r = $('t-rows'), b = $('t-down'); if (!r || !b) return;
  const over = r.scrollHeight - r.clientHeight > 4, atEnd = r.scrollTop + r.clientHeight >= r.scrollHeight - 4;
  if (!over) { b.className = ''; return; }
  const rows = [...r.querySelectorAll('.trow2')], bottom = r.scrollTop + r.clientHeight;
  const hidden = rows.filter(x => x.offsetTop + x.offsetHeight / 2 > bottom).length;
  b.className = 'show'; b.dataset.top = atEnd ? '1' : '';
  b.textContent = atEnd ? '▲  BACK TO TOP' : `▼  ${hidden} MORE BELOW`;
}
function tRenderList() {
  const all = tData ? tData.aircraft.filter(a => a.dist <= tRange) : [];
  $('t-count').textContent = `${all.length} aircraft within ${tRange} NM`;
  $('t-seg').innerHTML = T_FILTERS.map(([k, label]) =>
    `<button data-f="${k}" class="${k === tFilter ? 'on' : ''}${k !== 'all' && k !== tFilter && tAlertsFor(k).length ? ' flash' : ''}">${label}<small>${tData ? all.filter(T_FN[k]).length : ''}</small></button>`).join('');
  const list = all.filter(tMatch), what = {all: 'aircraft', commercial: 'commercial flights', private: 'private aircraft', military: 'military aircraft', heli: 'helicopters'}[tFilter];
  const max = 80;   // the list scrolls; drag it up and down to see them all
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
  tDownUpdate();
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
$('t-rows').addEventListener('scroll', () => { touched(); tDownUpdate(); }, {passive: true});
$('t-down').addEventListener('click', e => {
  e.stopPropagation(); touched(); const r = $('t-rows');
  r.scrollTo({top: e.currentTarget.dataset.top ? 0 : r.scrollTop + r.clientHeight * 0.85, behavior: 'smooth'});
});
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
  $('ap-icon').innerHTML = isChinook(a) ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0}) scale(1.2)">${chinookSvg('#fff', true, '#c8102e', '#fff')}</g></svg>`
    : heli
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
                        .replace("__FULLPOND__", str(FULL_POND_FT)).replace("__LEEFULL__", str(LEESVILLE_FULL_FT))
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
            with _lock:
                st["flow"] = dict(_flow)
            body = json.dumps(st).encode()
            self._send(200, "application/json", body)
        elif path == "/api/level-history":
            body = {"points": history_load(), "full_pond_ft": FULL_POND_FT, "fixed_dock_ft": FIXED_DOCK_FT,
                    "record_low_ft": RECORD_LOW_FT, "record_low_year": RECORD_LOW_YEAR, "year_seed": SEED_YEAR}
            self._send(200, "application/json", json.dumps(body, separators=(",", ":")).encode())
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
        if getattr(self, "_app_version", False):
            self.send_header("X-App-Version", PHONE_VERSION)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


# ---------------------------------------------------------------- phone app ---
# A separate, read-only web server for phones (port PHONE_PORT, reachable on the
# home network). It serves a phone layout and the same data as the display, but
# never the kiosk-only actions. A PIN cookie protects it.

PHONE_PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
<meta name="apple-mobile-web-app-title" content="Lakewatch">
<meta name="theme-color" content="#0b1724">
<link rel="apple-touch-icon" href="/icon-180.png">
<link rel="manifest" href="/manifest.json">
<title>Lakewatch</title>
<style>
  :root { --bg:#0b1724; --card:#13253a; --card2:#0f1e30; --line:#22405f; --text:#eef4fb; --dim:#9fb3c8; --accent:#4ea4ff;
          --good:#5fd38a; --warn:#ffb347; --bad:#ff5a5a; --sat:env(safe-area-inset-top); --sab:env(safe-area-inset-bottom); }
  * { box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
  html, body { margin:0; background:var(--bg); color:var(--text); font-family:-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, sans-serif;
               -webkit-text-size-adjust:100%; overscroll-behavior-y:none; }
  header { position:relative; z-index:20; padding:calc(var(--sat) + 14px) 18px 10px; background:var(--bg);
           border-bottom:1px solid #16293d; display:flex; align-items:baseline; justify-content:space-between; }
  /* iOS lays a blur band across the top of Home Screen apps; keep the title below it */
  @media (display-mode: standalone) { header { padding-top:calc(var(--sat) + 58px); } }
  header h1 { margin:0; font-size:28px; font-weight:800; letter-spacing:-.01em; }
  header #upd { font-size:12px; color:var(--dim); }
  main { padding:4px 14px calc(var(--sab) + 92px); }
  .pane { display:none; } .pane.on { display:block; }
  .card { background:var(--card); border-radius:18px; padding:16px; margin-bottom:12px; }
  .lbl { font-size:11px; letter-spacing:.14em; text-transform:uppercase; color:var(--dim); font-weight:700; }
  .big { font-size:64px; font-weight:800; letter-spacing:-.03em; line-height:1; margin:6px 0 4px; }
  .big small { font-size:22px; color:var(--dim); font-weight:600; margin-left:4px; }
  .grid2 { display:grid; grid-template-columns:1fr 1fr; gap:12px; }
  .grid2 .card { margin:0; }
  .val { font-size:26px; font-weight:750; margin-top:4px; }
  .sub { font-size:13px; color:var(--dim); margin-top:3px; }
  .rising { color:var(--good); } .falling { color:var(--warn); } .steady { color:var(--dim); }
  .seg { display:flex; background:var(--card2); border-radius:12px; padding:3px; gap:3px; margin:10px 0; }
  .seg button { flex:1; border:0; background:transparent; color:var(--dim); font:inherit; font-size:14px; font-weight:650; padding:8px 2px;
                border-radius:9px; position:relative; }
  .seg button.on { background:#2b5583; color:#fff; }
  .seg button small { display:block; font-size:11px; font-weight:500; opacity:.8; }
  .seg button.flash { animation:flash 1s steps(2) infinite; }
  @keyframes flash { 0% { background:#c8102e; color:#fff; } }
  .chart { width:100%; border-radius:10px; background:#fff; display:block; }
  .note { font-size:12px; color:var(--dim); text-align:center; margin:14px 0 4px; }
  /* weather */
  .wx-hero { display:flex; align-items:center; gap:12px; }
  .wx-hero svg { width:86px; height:86px; flex:none; }
  .wx-now { font-size:58px; font-weight:800; letter-spacing:-.03em; line-height:1; }
  .src { display:inline-block; font-size:10px; font-weight:800; letter-spacing:.1em; padding:2px 6px; border-radius:5px; margin-left:6px; vertical-align:middle; }
  .src.station { background:#1f6f43; color:#d8ffe8; } .src.model { background:#5a4a12; color:#ffe9a8; }
  .compass { width:58px; height:58px; float:right; }
  /* radar */
  .mapbox { position:relative; width:100%; aspect-ratio:1/1.1; border-radius:16px; overflow:hidden; background:#1a2430; }
  .mapbox .layer { position:absolute; inset:0; }
  .mapbox img { position:absolute; pointer-events:none; user-select:none; -webkit-user-drag:none; }
  .frame { opacity:0; transition:opacity .25s; } .frame.on { opacity:.85; }
  /* flat radar base map */
  .fbase { background:#2a3037; }
  .fb-roads { filter:grayscale(1) invert(1); opacity:.45; }
  .fb-lines.fbk { filter:grayscale(1) invert(1); opacity:.55; }
  .fb-labels.fbk { filter:grayscale(1) invert(1); opacity:.9; }
  .fb-city { position:absolute; transform:translate(-50%,-50%); font:bold 19.8px Arial, Helvetica, sans-serif; color:#ecf1f6; white-space:nowrap;
             text-shadow:0 0 2px #181c21, 0 0 2px #181c21, 0 0 3px #181c21; pointer-events:none; }
  .pin { position:absolute; left:50%; top:50%; width:14px; height:14px; margin:-7px; border-radius:50%; background:#ff3b30; border:3px solid #fff; box-shadow:0 1px 4px rgba(0,0,0,.5); }
  .pinlbl { position:absolute; left:calc(50% + 12px); top:calc(50% - 9px); font-weight:800; font-size:14px; color:#fff; text-shadow:0 0 3px #000, 0 0 3px #000; }
  .mapctl { position:absolute; right:10px; top:10px; display:flex; flex-direction:column; border-radius:10px; overflow:hidden; }
  .mapctl button { width:40px; height:40px; border:0; background:rgba(11,23,36,.85); color:#fff; font-size:24px; }
  .mapctl button + button { border-top:1px solid var(--line); }
  .maptag { position:absolute; left:10px; top:10px; background:rgba(11,23,36,.85); padding:6px 10px; border-radius:10px; font-size:13px; font-weight:650; }
  .prog { display:flex; gap:4px; margin-top:6px; } .prog span { flex:1; height:4px; border-radius:2px; background:#3a4f66; } .prog span.on { background:var(--accent); }
  /* aviation */
  .mhead { display:flex; gap:10px; align-items:stretch; }
  .mtile { flex:1; border-radius:12px; padding:10px; text-align:center; font-weight:800; }
  .mtile b { display:block; font-size:28px; } .mtile small { font-size:11px; letter-spacing:.12em; opacity:.8; font-weight:700; }
  .cat-VFR { background:#2fbf4f; color:#06210d; } .cat-MVFR { background:#3b7bff; color:#fff; } .cat-IFR { background:#e53935; color:#fff; }
  .cat-LIFR { background:#c040d0; color:#fff; } .cat-none { background:#556; color:#fff; }
  .mrow { display:flex; justify-content:space-between; padding:9px 0; border-bottom:1px solid var(--line); font-size:16px; }
  .mrow:last-child { border-bottom:0; } .mrow span:first-child { color:var(--dim); }
  .raw { font-family:ui-monospace, Menlo, monospace; font-size:12px; color:var(--dim); margin-top:10px; line-height:1.4; word-break:break-word; }
  .taf { display:grid; grid-template-columns:58px 1fr; gap:10px; padding:10px 0; border-bottom:1px solid var(--line); }
  .taf:last-child { border-bottom:0; }
  .taf .tc { border-radius:8px; font-weight:800; font-size:13px; display:flex; align-items:center; justify-content:center; }
  .taf .tt { font-weight:700; font-size:15px; } .taf .tt em { font-style:normal; color:var(--warn); font-size:12px; margin-left:6px; }
  .taf .td { font-size:13px; color:var(--dim); margin-top:2px; }
  /* traffic */
  .tmap { position:relative; width:100%; aspect-ratio:1/1; border-radius:16px; overflow:hidden; background:#0a1016; }
  .tmap .dim { background:rgba(4,8,12,.5); }
  .tmap .layer { position:absolute; inset:0; }
  .tmap img { position:absolute; pointer-events:none; user-select:none; -webkit-user-drag:none; max-width:none; }
  .tmap svg { position:absolute; inset:0; width:100%; height:100%; }
  .tmap text { font-family:inherit; paint-order:stroke; stroke:#000; stroke-width:3px; stroke-linejoin:round; }
  .rotor { animation:spin .45s linear infinite; } .rotor.rev { animation-direction:reverse; } @keyframes spin { to { transform:rotate(360deg); } }
  .ranges { display:flex; gap:6px; margin:10px 0 0; }
  .ranges button { flex:1; border:0; border-radius:10px; padding:9px 0; background:var(--card); color:var(--text); font:inherit; font-weight:700; font-size:14px; }
  .ranges button.on { background:#2b5583; }
  .ranges button.wx.on { background:#2e8b57; }
  .arow { display:grid; grid-template-columns:5px 1fr auto; gap:12px; align-items:center; padding:11px 14px 11px 0; border-bottom:1px solid var(--line); }
  .arow:last-child { border-bottom:0; }
  .arow .bar { align-self:stretch; border-radius:0 3px 3px 0; }
  .arow b { font-size:18px; } .arow b small { font-size:12px; color:var(--dim); font-weight:600; margin-left:6px; }
  .arow .s { font-size:13px; color:var(--dim); margin-top:2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .arow .r { text-align:right; font-weight:700; } .arow .r div:last-child { font-size:13px; color:var(--dim); font-weight:500; }
  .listcard { padding:0 0 0 0; overflow:hidden; }
  /* detail sheet */
  #shade { position:fixed; inset:0; background:rgba(0,0,0,.5); z-index:40; display:none; }
  #sheet { position:fixed; left:0; right:0; bottom:0; z-index:41; background:#0f1e30; border-radius:22px 22px 0 0; max-height:88vh; overflow-y:auto;
           transform:translateY(105%); transition:transform .3s; padding-bottom:calc(var(--sab) + 16px); }
  #sheet.on { transform:none; }
  #sheet .ph { position:relative; aspect-ratio:16/10; background:#162a40; }
  #sheet .ph img { width:100%; height:100%; object-fit:cover; display:block; border-radius:22px 22px 0 0; }
  #sheet .ph .none { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; color:#56708a; }
  #sheet .credit { position:absolute; left:0; right:0; bottom:0; font-size:11px; color:#dde; padding:4px 10px; background:linear-gradient(transparent,rgba(0,0,0,.75)); }
  #sheet .typical { background:#2a2410; color:#ffd84a; font-size:13px; font-weight:700; text-align:center; padding:6px; }
  #sheet .x { position:absolute; right:12px; top:12px; width:34px; height:34px; border-radius:50%; background:rgba(0,0,0,.6); color:#fff;
              font-size:18px; line-height:34px; text-align:center; border:1px solid rgba(255,255,255,.5); }
  #sheet .body { padding:14px 16px 0; }
  #sheet h2 { margin:0; font-size:30px; } #sheet h2 span { font-size:13px; border:1px solid #56708a; border-radius:6px; padding:2px 6px; margin-left:8px; vertical-align:middle; font-weight:600; }
  .route { display:grid; grid-template-columns:1fr auto 1fr; align-items:center; background:var(--card); border-radius:14px; padding:12px; margin:12px 0; }
  .route b { display:block; font-size:28px; } .route span { font-size:12px; color:var(--dim); } .route .to { text-align:right; }
  .route.none { display:block; text-align:center; color:var(--dim); font-size:14px; }
  .stats { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
  .stats div { background:var(--card); border-radius:12px; padding:10px 12px; }
  .stats small { display:block; font-size:11px; letter-spacing:.12em; color:var(--dim); font-weight:700; }
  .stats b { display:block; font-size:22px; margin-top:2px; } .stats b i { font-style:normal; font-size:13px; color:var(--dim); font-weight:500; }
  /* alert banner */
  #alert { position:relative; margin:4px 14px 10px; z-index:5; background:#c8102e; border:2px solid #fff; border-radius:16px;
           padding:10px 12px; display:none; align-items:center; gap:10px; box-shadow:0 8px 30px rgba(0,0,0,.5); }
  #alert.on { display:flex; }
  #alert svg { width:48px; height:48px; flex:none; }
  #alert .t { flex:1; min-width:0; } #alert .t div:first-child { font-size:11px; font-weight:800; letter-spacing:.12em; }
  #alert .t div:nth-child(2) { font-size:19px; font-weight:800; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  #alert .t div:nth-child(3) { font-size:13px; }
  #alert .ax { width:32px; height:32px; border-radius:50%; background:rgba(0,0,0,.3); border:1px solid rgba(255,255,255,.7); text-align:center; line-height:30px; flex:none; }
  /* tab bar */
  nav { position:fixed; left:0; right:0; bottom:0; z-index:30; display:flex; background:#0b1724;
        border-top:1px solid var(--line); padding:6px 4px calc(var(--sab) + 6px); }
  nav button { flex:1; border:0; background:transparent; color:#7f93a8; font:inherit; font-size:10.5px; font-weight:600; display:flex;
               flex-direction:column; align-items:center; gap:3px; padding:4px 0; position:relative; }
  nav button svg { width:26px; height:26px; }
  nav button.on { color:var(--accent); }
  nav button .dot { position:absolute; top:2px; right:calc(50% - 18px); width:10px; height:10px; border-radius:50%; background:#ff3b30; display:none; }
  nav button.alert .dot { display:block; }
  .offline { background:#5a1f1f; color:#ffd0d0; border-radius:12px; padding:10px 14px; font-size:14px; margin-bottom:12px; display:none; }
</style>
</head><body>
<header><h1 id="title">Lake</h1><div id="upd"></div></header>
<div id="alert"></div>
<main>
  <div class="offline" id="offline">Can't reach the lake display right now. Showing the last data received.</div>

  <section class="pane on" id="p-lake">
    <div class="card">
      <div class="lbl">Smith Mountain Lake</div>
      <div class="big" id="lv">---<small>ft</small></div>
      <div id="trend" style="font-size:18px;font-weight:700"></div>
      <div class="sub" id="pond"></div>
    </div>
    <div class="grid2">
      <div class="card"><div class="lbl">Reading taken</div><div class="val" id="rt">--</div><div class="sub" id="rd"></div></div>
      <div class="card"><div class="lbl">Water temp</div><div class="val" id="wt">--</div><div class="sub" id="wtc"></div></div>
    </div>
    <div class="card" style="margin-top:12px">
      <div class="lbl">Level history</div>
      <div class="seg" id="chartseg"><button data-r="week" class="on">Week</button><button data-r="month">Month</button><button data-r="year">Year</button></div>
      <img class="chart" id="chart" alt="Lake level chart">
    </div>
    <div class="note">Full pond 795.00 ft &middot; smithmountainlakelevel.com</div>
  </section>

  <section class="pane" id="p-weather">
    <div class="card">
      <div class="wx-hero"><svg viewBox="0 0 100 100" id="w-icon"></svg>
        <div><div class="wx-now" id="w-now">--</div><div class="sub" id="w-feel"></div></div></div>
      <div style="margin-top:10px;font-size:17px;font-weight:650" id="w-text"></div>
      <div class="sub" id="w-hl"></div>
    </div>
    <div class="grid2">
      <div class="card"><div class="lbl">Wind <span class="src" data-src="wind"></span></div><svg class="compass" id="w-comp" viewBox="-30 -30 60 60"></svg>
        <div class="val" id="w-wind">--</div><div class="sub" id="w-gust"></div></div>
      <div class="card"><div class="lbl">Humidity <span class="src" data-src="temp"></span></div><div class="val" id="w-hum">--</div><div class="sub" id="w-dew"></div></div>
      <div class="card"><div class="lbl">Rain <span class="src" data-src="rain"></span></div><div class="val" id="w-rain">--</div><div class="sub" id="w-rain2"></div></div>
      <div class="card"><div class="lbl">Pressure <span class="src" data-src="baro"></span></div><div class="val" id="w-baro">--</div><div class="sub" id="w-baro2"></div></div>
      <div class="card"><div class="lbl">UV &middot; Sun</div><div class="val" id="w-uv">--</div><div class="sub" id="w-sun"></div></div>
      <div class="card"><div class="lbl">Today's range</div><div class="val" id="w-range">--</div><div class="sub" id="w-range2"></div></div>
    </div>
    <div class="note" id="w-srcline"></div>
  </section>

  <section class="pane" id="p-radar">
    <div class="mapbox" id="rmap">
      <div class="layer fbase" id="r-base"></div><div class="layer" id="r-frames"></div>
      <div class="pin"></div><div class="pinlbl" id="r-lbl"></div>
      <div class="maptag" id="r-time">Radar</div>
      <div class="mapctl"><button id="r-in">+</button><button id="r-out">&minus;</button></div>
    </div>
    <div class="prog" id="r-prog"></div>
    <div class="note">NWS NEXRAD via Iowa Environmental Mesonet &middot; Map: USGS</div>
  </section>

  <section class="pane" id="p-avn">
    <div class="mhead">
      <div class="mtile" style="background:#c9b81a;color:#111"><b id="m-id">----</b><small>AIRPORT</small></div>
      <div class="mtile" style="background:#3a3f48"><b id="m-obs">--:--</b><small>METAR</small></div>
      <div class="mtile cat-none" id="m-cat"><b>---</b><small>CATEGORY</small></div>
    </div>
    <div class="card" style="margin-top:12px">
      <div class="mrow"><span>Wind</span><b id="m-wind">--</b></div>
      <div class="mrow"><span>Clouds</span><b id="m-clouds">--</b></div>
      <div class="mrow" id="m-wxrow"><span>Weather</span><b id="m-wx">--</b></div>
      <div class="mrow"><span>Visibility</span><b id="m-vis">--</b></div>
      <div class="mrow"><span>Altimeter</span><b id="m-alt">--</b></div>
      <div class="mrow"><span>Temp / Dew point</span><b id="m-td">--</b></div>
      <div class="mrow"><span>Density altitude</span><b id="m-da">--</b></div>
      <div class="raw" id="m-raw"></div>
    </div>
    <div class="card"><div class="lbl" id="m-tafname">TAF forecast</div><div id="m-taf"></div></div>
  </section>

  <section class="pane" id="p-traffic">
    <div class="tmap" id="tmap"><div class="layer" id="t-base"></div><div class="layer dim"></div><div class="layer" id="t-wx" style="opacity:.55"></div><svg id="t-svg"></svg>
      <div class="maptag" id="t-count">--</div></div>
    <div class="ranges" id="t-range"></div>
    <div class="seg" id="t-seg"></div>
    <div class="card listcard" id="t-list"></div>
    <div class="card" id="pushcard" style="margin-top:12px">
      <div class="lbl">Phone alerts</div>
      <div class="sub" id="pushmsg" style="font-size:14px;margin:6px 0 10px">Get a notification when a helicopter or military aircraft is nearby, even when the app is closed.</div>
      <div class="seg" style="margin:0"><button id="pushon" class="on">Turn on alerts</button><button id="pushtest" style="display:none">Send a test</button><button id="pushoff" style="display:none">Turn off</button></div>
    </div>
    <div class="note">Aircraft: adsb.lol, airplanes.live &amp; adsb.fi &middot; Photos: Planespotters.net, airport-data.com, Wikimedia Commons &middot; Not for navigation</div>
  </section>
</main>

<div id="shade"></div>
<div id="sheet"></div>

<nav id="tabs">
  <button data-p="lake" class="on"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M2 15c2 0 2-1.5 4-1.5S8 15 10 15s2-1.5 4-1.5 2 1.5 4 1.5 2-1.5 4-1.5M2 19.5c2 0 2-1.5 4-1.5s2 1.5 4 1.5 2-1.5 4-1.5 2 1.5 4 1.5 2-1.5 4-1.5"/><path d="M12 3v8M9 8l3 3 3-3"/></svg>Lake</button>
  <button data-p="weather"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="9" cy="8" r="3.2"/><path d="M9 1.8v1.4M3.2 8H1.8M4.8 3.8l1 1M13.2 3.8l-1 1"/><path d="M8 20h9a4 4 0 0 0 0-8 5.5 5.5 0 0 0-10.4 2A3 3 0 0 0 8 20z"/></svg>Weather</button>
  <button data-p="radar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><path d="M12 12l6-6"/></svg>Radar</button>
  <button data-p="avn"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21V4M4 4h11l-2 4 2 4H4"/></svg>METAR</button>
  <button data-p="traffic"><span class="dot"></span><svg viewBox="-20 -20 40 40" fill="currentColor"><path d="M0,-17 L2.6,-11 L2.6,-4 L16,4 L16,7.5 L2.6,3.5 L2,12 L6,15.5 L6,18 L0,16 L-6,18 L-6,15.5 L-2,12 L-2.6,3.5 L-16,7.5 L-16,4 L-2.6,-4 L-2.6,-11 Z" transform="rotate(45)"/></svg>Traffic</button>
</nav>

<script>
const $ = id => document.getElementById(id);
const CFG = {lat: __TLAT__, lon: __TLON__, label: '__RLABEL__', rzoom: __RZOOM__, alertNm: __ALERTNM__, alertHeli: __ALERTHELI__, alertMil: __ALERTMIL__};
const TITLES = {lake: 'Lake', weather: 'Weather', radar: 'Radar', avn: 'Aviation', traffic: 'Air Traffic'};
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const fx = (x, n = 1) => x == null ? '--' : Number(x).toFixed(n);
const tm = d => d.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
const cmp16 = d => ['N','NNE','NE','ENE','E','ESE','SE','SSE','S','SSW','SW','WSW','W','WNW','NW','NNW'][Math.round(((d % 360) + 360) % 360 / 22.5) % 16];
const APP_VERSION = '__APPVER__';
async function api(url) {
  const r = await fetch(url, {cache: 'no-store'});
  if (r.status === 401) { location.href = '/login'; throw new Error('login'); }
  const v = r.headers.get('X-App-Version');          // the Pi has a newer version of this app: load it
  if (v && v !== APP_VERSION && !sessionStorage.getItem('lw-reloaded-' + v)) {
    sessionStorage.setItem('lw-reloaded-' + v, '1'); location.replace('/?v=' + v); }
  if (!r.ok) throw new Error(r.status);
  return r.json();
}
__SKYICONS__

// ------------------------------------------------------------------ tabs
let pane = 'lake';
function go(p) {
  pane = p;
  document.querySelectorAll('.pane').forEach(el => el.classList.toggle('on', el.id === 'p-' + p));
  document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.p === p));
  $('title').textContent = TITLES[p];
  scrollTo(0, 0);
  if (p === 'radar') startRadar(); else stopRadar();
  if (p === 'traffic') startTraffic(); else stopTraffic();
  checkAlerts();
  try { localStorage.setItem('lw-pane', p); } catch (e) {}
}
$('tabs').addEventListener('click', e => { const b = e.target.closest('button'); if (b) go(b.dataset.p); });

// ------------------------------------------------------------------ lake, weather, aviation
let S = null, chartRange = 'week';
async function refresh() {
  try {
    S = await api('/api/status');
    $('offline').style.display = 'none';
    $('upd').textContent = 'Updated ' + tm(new Date());
    renderLake(); renderWeather(); renderAvn();
  } catch (e) { if (e.message !== 'login') $('offline').style.display = 'block'; }
}
function renderLake() {
  const s = S;
  if (s.level_ft != null) {
    $('lv').innerHTML = s.level_ft.toFixed(2) + '<small>ft</small>';
    const arrow = s.direction === 'rising' ? '&#9650;' : s.direction === 'falling' ? '&#9660;' : '&#9679;';
    $('trend').className = s.direction;
    $('trend').innerHTML = `${arrow} ${s.direction.charAt(0).toUpperCase() + s.direction.slice(1)}` +
      (s.direction === 'steady' ? '' : ` <span style="color:var(--text);font-weight:500">${s.rate_ft_per_hr.toFixed(2)} ft/hr</span>`);
    const diff = s.level_ft - s.full_pond_ft;
    $('pond').textContent = Math.abs(diff) < .005 ? 'At full pond' : `${Math.abs(diff).toFixed(2)} ft ${diff < 0 ? 'below' : 'above'} full pond`;
  }
  if (s.reading_time) {
    const d = new Date(s.reading_time);
    $('rt').textContent = tm(d); $('rd').textContent = d.toLocaleDateString([], {weekday: 'short', month: 'short', day: 'numeric'});
  }
  if (s.water_temp_f != null) {
    $('wt').innerHTML = s.water_temp_f.toFixed(1) + '&deg;F';
    const dl = s.water_temp_delta || 0;
    const ageH = s.water_temp_time ? (Date.now() - new Date(s.water_temp_time).getTime()) / 3.6e6 : 0;
    const ago = ageH >= 48 ? `${Math.round(ageH / 24)} days ago` : `${Math.round(ageH)} hr ago`;
    // the sensors sometimes stop reporting: show the reading's age instead of a trend
    if (ageH > 24 * 7) $('wt').innerHTML = '--';
    $('wt').style.opacity = ageH > 3 ? 0.5 : '';
    $('wtc').innerHTML = ageH > 24 * 7 ? 'No recent reading' : ageH > 3 ? 'Last reading ' + ago :
      dl === 0 ? 'Steady' : `${dl < 0 ? '&#8595;' : '&#8593;'} ${Math.abs(dl).toFixed(1)}&deg; per hour`;
  }
  const src = `/chart/${chartRange}.gif?v=${s.chart_version || ''}`;
  if ($('chart').getAttribute('src') !== src) $('chart').src = src;
}
$('chartseg').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  chartRange = b.dataset.r;
  [...$('chartseg').children].forEach(x => x.classList.toggle('on', x === b));
  if (S) renderLake();
});
function renderWeather() {
  const W = S.weather; if (!W) return;
  const F = W.forecast, T = W.temp, Wd = W.wind, R = W.rain, B = W.baro, So = W.solar;
  $('w-icon').innerHTML = skyIcon(F.group, W.is_day);
  $('w-now').innerHTML = `${fx(T.now, 0)}&deg;`;
  $('w-feel').innerHTML = `Feels like ${fx(T.feels, 0)}&deg;`;
  $('w-text').textContent = F.text;
  $('w-hl').innerHTML = `High ${fx(F.high, 0)}&deg; &middot; Low ${fx(F.low, 0)}&deg; &middot; ${F.rain_chance ?? '--'}% rain`;
  $('w-wind').innerHTML = `${fx(Wd.now ?? Wd.avg, 0)} <span style="font-size:15px">mph</span>`;
  $('w-gust').textContent = `${Wd.dir} · gusts ${fx(Wd.gust, 0)} · max ${fx(Wd.max_gust, 0)}`;
  const deg = Wd.deg ?? null;
  $('w-comp').innerHTML = `<circle r="27" fill="none" stroke="#3a5778" stroke-width="3"/><text y="-17" text-anchor="middle" font-size="9" fill="#9fb3c8" font-weight="700">N</text>` +
    (deg != null ? `<path d="M0,-22 L6,4 L0,0 L-6,4 Z" fill="#ff8a5a" transform="rotate(${deg + 180})"/>` : '');
  $('w-hum').textContent = `${T.humidity}%`; $('w-dew').innerHTML = `Dew point ${fx(T.dew, 0)}&deg;`;
  $('w-rain').textContent = `${fx(R.today, 2)}"`;
  $('w-rain2').textContent = `${R.raining ? 'Raining now · ' : ''}Month ${fx(R.month, 2)}" · Year ${fx(R.year, 1)}"`;
  $('w-baro').textContent = fx(B.now, 2);
  $('w-baro2').textContent = `${B.trend_word} · ${B.outlook || ''}`;
  $('w-uv').innerHTML = `${fx(So.uv)} <span style="font-size:15px">${So.uv_level}</span>`;
  $('w-sun').textContent = `Sunrise ${So.sunrise} · Sunset ${So.sunset}`;
  $('w-range').innerHTML = `${fx(T.low, 0)}&deg; / ${fx(T.high, 0)}&deg;`;
  $('w-range2').textContent = `Low ${T.low_time} · High ${T.high_time}`;
  const srcs = W.sources || {};
  document.querySelectorAll('.src[data-src]').forEach(el => {
    const v = srcs[el.dataset.src] === 'station' ? 'station' : 'model';
    el.className = 'src ' + v; el.textContent = v === 'station' ? 'STATION' : 'MODEL';
  });
  const st = W.station || {};
  $('w-srcline').textContent = (st.fresh ? `${st.brand || 'Weather'} station live` : 'Open-Meteo estimates') + ' · ' + W.place;
}
function renderAvn() {
  const A = S.aviation; if (!A || !A.metar) return;
  const M = A.metar;
  $('m-id').textContent = M.station;
  $('m-obs').textContent = M.obs_time ? new Date(M.obs_time).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hour12: false}) : '--:--';
  $('m-cat').className = 'mtile cat-' + (M.category || 'none');
  $('m-cat').innerHTML = `<b>${M.category || '---'}</b><small>CATEGORY</small>`;
  $('m-wind').textContent = M.wind; $('m-clouds').textContent = M.clouds;
  $('m-wxrow').style.display = M.wx ? '' : 'none'; $('m-wx').textContent = M.wx || '';
  $('m-vis').textContent = M.vis;
  $('m-alt').textContent = M.altim != null ? M.altim.toFixed(2) + ' inHg' : '--';
  $('m-td').textContent = `${fx(M.temp)}°C / ${fx(M.dewp)}°C`;
  $('m-da').textContent = M.da != null ? `${M.da > 0 ? '+' : ''}${M.da.toLocaleString()} ft` : '--';
  $('m-raw').textContent = M.raw || '';
  $('m-tafname').textContent = 'TAF · ' + (M.name || '').replace(/, US$/, '');
  const T = A.taf || [], today = new Date().getDate();
  const h = d => d.toLocaleTimeString([], {hour: 'numeric'});
  $('m-taf').innerHTML = T.length ? T.map(p => {
    const f = new Date(p.from), to = new Date(p.to);
    const day = f.getDate() !== today ? f.toLocaleDateString([], {weekday: 'short'}) + ' ' : '';
    return `<div class="taf"><div class="tc cat-${p.category || 'none'}">${p.category || '--'}</div><div>
      <div class="tt">${day}${h(f)} – ${h(to)}${p.change ? `<em>${esc(p.change)}</em>` : ''}</div>
      <div class="td">${[p.wind, p.vis, p.clouds, p.wx].filter(Boolean).map(esc).join(' · ')}</div></div></div>`;
  }).join('') : '<div class="sub">No forecast available right now</div>';
}

// ------------------------------------------------------------------ map helpers
function mercPx(lat, lon, z) {
  const n = 256 * 2 ** z, s = Math.sin(lat * Math.PI / 180);
  return [(lon + 180) / 360 * n, (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * n];
}
function tiles(el, z, scale, urlFor, W, H, fbFor) {
  const T = 256 * scale, n = 2 ** z, [cx, cy] = mercPx(CFG.lat, CFG.lon, z).map(v => v * scale), ox = cx - W / 2, oy = cy - H / 2;
  let html = '';
  for (let ty = Math.floor(oy / T); ty <= Math.floor((oy + H) / T); ty++) {
    if (ty < 0 || ty >= n) continue;
    for (let tx = Math.floor(ox / T); tx <= Math.floor((ox + W) / T); tx++)
      html += `<img src="${urlFor(z, ((tx % n) + n) % n, ty)}"${fbFor ? ` data-fb="${fbFor(z, ((tx % n) + n) % n, ty)}" onerror="if(this.dataset.fb){this.src=this.dataset.fb;this.dataset.fb=''}"` : ''} style="left:${(tx * T - ox).toFixed(1)}px;top:${(ty * T - oy).toFixed(1)}px;width:${Math.ceil(T) + 1}px;height:${Math.ceil(T) + 1}px" alt="">`;
  }
  el.innerHTML = html;
}
const IEM = 'https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/nexrad-n0q-900913';
// Flat radar base map: dark gray background + major lakes and rivers, state lines, highways and
// big-city names, drawn by USGS's public-domain National Map services in our own colors (no terrain).
const NM_CARTO = 'https://carto.nationalmap.gov/arcgis/rest/services/';
const NM_HYDRO = 'https://hydro.nationalmap.gov/arcgis/rest/services/nhd/MapServer/export';
const CITY_MIN_POP = 95000;          // Roanoke-size and larger, plus a few regional cities:
const CITY_FILTER = `(POPULATION >= ${CITY_MIN_POP} OR (STATE_NAME = 'Kentucky' AND POPULATION >= 60000)` +
                    ` OR (STATE_NAME = 'West Virginia' AND PLACE_NAME = 'Charleston')) AND PLACE_NAME <> 'Lexington-Fayette'`;
const EXTRA_CITIES = [['Lexington', 38.0406, -84.5037]];   // drawn here so the label reads "Lexington", not "Lexington-Fayette"
const NOLINE = {type: 'esriSLS', style: 'esriSLSNull', color: [0, 0, 0, 0], width: 0};
const dyn = (id, src, extra) => Object.assign({id, source: {type: 'mapLayer', mapLayerId: src}, minScale: 0, maxScale: 0}, extra);
const MAP_STYLE = {
  water: [dyn(901, 10, {definitionExpression: 'AREASQKM >= 8', drawingInfo: {renderer: {type: 'simple',
            symbol: {type: 'esriSFS', style: 'esriSFSSolid', color: [46, 84, 122, 255], outline: NOLINE}}}}),
          dyn(902, 4, {definitionExpression: 'StreamOrde >= 7', drawingInfo: {renderer: {type: 'simple',
            symbol: {type: 'esriSLS', style: 'esriSLSSolid', color: [56, 98, 140, 255], width: 1.6}}}})],
  states: [dyn(911, 21, {drawingInfo: {renderer: {type: 'simple', symbol: {type: 'esriSFS', style: 'esriSFSNull',
            color: [0, 0, 0, 0], outline: {type: 'esriSLS', style: 'esriSLSSolid', color: [178, 188, 200, 230], width: 1.5}}}}})],
  cities: [dyn(921, 24, {definitionExpression: CITY_FILTER, drawingInfo: {
            renderer: {type: 'simple', symbol: {type: 'esriSFS', style: 'esriSFSNull', color: [0, 0, 0, 0], outline: NOLINE}},
            showLabels: true, labelingInfo: [{labelExpression: '[PLACE_NAME]', useCodedValues: false, minScale: 0, maxScale: 0,
              labelPlacement: 'esriServerPolygonPlacementAlwaysHorizontal',
              symbol: {type: 'esriTS', color: [236, 241, 246, 255], haloColor: [24, 28, 33, 255], haloSize: 1.6,
                       font: {family: 'Arial', size: 11, weight: 'bold'}}}]}})],
};
const merc = (lat, lon) => [lon * 20037508.34 / 180, Math.log(Math.tan((90 + lat) * Math.PI / 360)) * 6378137];
function nmBox(lat, lon, res, W, H) {
  const mx = lon * 20037508.34 / 180, my = Math.log(Math.tan((90 + lat) * Math.PI / 360)) * 6378137;
  return [mx - W / 2 * res, my - H / 2 * res, mx + W / 2 * res, my + H / 2 * res].map(v => v.toFixed(1)).join(',');
}
function nmUrl(base, box, W, H, k, extra) {
  return `${base}?bbox=${box}&bboxSR=3857&imageSR=3857&size=${Math.round(W * k)},${Math.round(H * k)}` +
         `&dpi=${Math.round(96 * k * 1.35)}&format=png32&transparent=true&f=image&${extra}`;
}
function flatLayers(lat, lon, res, W, H, k) {
  const box = nmBox(lat, lon, res, W, H), enc = x => encodeURIComponent(JSON.stringify(x));
  const gov = NM_CARTO + 'govunits/MapServer/export', trn = NM_CARTO + 'transportation/MapServer/export';
  // each layer has a plainer fallback in case the styled request is ever refused
  const img = (cls, url, fb) => `<img class="${cls}" src="${url}"${fb ? ` data-fb="${fb}"` : ''}
    onerror="if(this.dataset.fb){this.src=this.dataset.fb;this.dataset.fb='';this.classList.add('fbk')}else{this.style.display='none'}"
    style="left:0;top:0;width:${W}px;height:${H}px" alt="">`;
  return img('fb-water', nmUrl(NM_HYDRO, box, W, H, k, 'dynamicLayers=' + enc(MAP_STYLE.water))) +
         img('fb-lines', nmUrl(gov, box, W, H, k, 'dynamicLayers=' + enc(MAP_STYLE.states)),
             nmUrl(gov, box, W, H, k, 'layers=show:21,22')) +
         img('fb-roads', nmUrl(trn, box, W, H, k, 'layers=show:8,9,29,30')) +
         img('fb-labels', nmUrl(gov, box, W, H, k, 'dynamicLayers=' + enc(MAP_STYLE.cities)),
             nmUrl(gov, box, W, H, k, 'layers=show:4&layerDefs=' + enc({4: CITY_FILTER}))) +
         EXTRA_CITIES.map(([name, la, lo]) => {
           const [cx, cy] = merc(lat, lon), [px, py] = merc(la, lo);
           const x = W / 2 + (px - cx) / res, y = H / 2 - (py - cy) / res;
           return x < -100 || y < -30 || x > W + 100 || y > H + 30 ? '' :
             `<div class="fb-city" style="left:${x.toFixed(0)}px;top:${y.toFixed(0)}px">${name}</div>`;
         }).join('');
}

const imagery = (z, x, y) => `https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/${z}/${y}/${x}`;

// ------------------------------------------------------------------ radar
const OFFS = [50, 40, 30, 20, 10, 0];
let rz = CFG.rzoom, rOn = false, rAnim = null, rFrame = 5, rValid = null, rPoll = null;
function drawRadar() {
  const el = $('rmap'), W = el.clientWidth, H = el.clientHeight;
  $('r-base').innerHTML = flatLayers(CFG.lat, CFG.lon, 156543.03392 / 2 ** rz, W, H, Math.min(2, devicePixelRatio || 1));
  const stamp = (rValid || mrmsNow()).getTime();
  $('r-frames').innerHTML = OFFS.map(() => '<div class="layer frame"></div>').join('');
  [...$('r-frames').children].forEach((f, i) =>
    tiles(f, rz, 1, (z, x, y) => `${TILECACHE}${mrmsLayer(new Date(stamp - OFFS[i] * 60000))}/${z}/${x}/${y}.png`, W, H,
          (z, x, y) => `${IEM}${OFFS[i] ? '-m' + String(OFFS[i]).padStart(2, '0') + 'm' : ''}/${z}/${x}/${y}.png?v=${stamp}`));
  $('r-prog').innerHTML = OFFS.map(() => '<span></span>').join('');
  showFrame(rFrame);
}
function showFrame(i) {
  rFrame = i;
  [...$('r-frames').children].forEach((f, k) => f.classList.toggle('on', k === i));
  [...$('r-prog').children].forEach((f, k) => f.classList.toggle('on', k <= i));
  const t = rValid ? new Date(rValid.getTime() - OFFS[i] * 60000) : null;
  $('r-time').textContent = t ? tm(t) + (i === OFFS.length - 1 ? ' · latest' : '') : (OFFS[i] ? `-${OFFS[i]} min` : 'Latest');
}
function animate() { clearTimeout(rAnim); const last = rFrame === OFFS.length - 1; rAnim = setTimeout(() => { showFrame(last ? 0 : rFrame + 1); animate(); }, last ? 2500 : 650); }
const TILECACHE = 'https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/';
function mrmsLayer(t) {
  const p = n => String(n).padStart(2, '0');
  return `mrms::lcref-${t.getUTCFullYear()}${p(t.getUTCMonth() + 1)}${p(t.getUTCDate())}${p(t.getUTCHours())}${p(t.getUTCMinutes())}`;
}
const mrmsNow = () => new Date(Math.floor((Date.now() - 6 * 60000) / 120000) * 120000);
async function pollRadar() {
  const v = mrmsNow();
  if (!rValid || v.getTime() - rValid.getTime() >= 4 * 60000) { rValid = v; drawRadar(); }
}
function startRadar() { if (rOn) return; rOn = true; $('r-lbl').textContent = CFG.label; rFrame = 5; drawRadar(); pollRadar(); animate(); rPoll = setInterval(pollRadar, 300000); }
function stopRadar() { if (!rOn) return; rOn = false; clearTimeout(rAnim); clearInterval(rPoll); $('r-frames').innerHTML = ''; }
$('r-in').onclick = () => { if (rz < 10) { rz++; drawRadar(); } };
$('r-out').onclick = () => { if (rz > 5) { rz--; drawRadar(); } };

// ------------------------------------------------------------------ air traffic
const RANGES = [5, 10, 25, 50];
const FILTERS = [['all', 'All'], ['commercial', 'Comm'], ['private', 'Private'], ['military', 'Military'], ['heli', 'Helo']];
const isHeli = a => /helicopter/i.test((a.cat || '') + ' ' + (a.typeName || '')) || isChinook(a);
const FN = {all: () => true, commercial: a => a.kind === 'commercial', private: a => a.kind === 'private', military: a => a.kind === 'military', heli: isHeli};
const AIRPORTS = [['KROA', 37.3255, -79.9754], ['W91', 37.1086, -79.5925], ['KLYH', 37.3267, -79.2004], ['W90', 36.9862, -79.7465], ['KMTV', 36.6303, -80.0184], ['KBCB', 37.2076, -80.4078]];
const PLANE = 'M0,-17 L2.6,-11 L2.6,-4 L16,4 L16,7.5 L2.6,3.5 L2,12 L6,15.5 L6,18 L0,16 L-6,18 L-6,15.5 L-2,12 L-2.6,3.5 L-16,7.5 L-16,4 L-2.6,-4 L-2.6,-11 Z';

// map icons by size: [path, scale].  Nose points up; all fit in a -20..20 box.
const AC_SHAPES = {
  light:    ['M0,-13 L2.4,-11.5 L2.6,-6 L15,-6 L15,-1 L2.4,-1 L1.5,9 L6.5,9 L6.5,12.8 L1.2,12.8 L0,14 L-1.2,12.8 L-6.5,12.8 L-6.5,9 L-1.5,9 L-2.4,-1 L-15,-1 L-15,-6 L-2.6,-6 L-2.4,-11.5 Z', .98],
  small:    ['M0,-16 L1.9,-12 L2,-3 L12.5,3.6 L12.5,6 L2,3 L1.6,11.5 L6.2,14.6 L6.2,16.6 L0,15.6 L-6.2,16.6 L-6.2,14.6 L-1.6,11.5 L-2,3 L-12.5,6 L-12.5,3.6 L-2,-3 L-1.9,-12 Z ' +
            'M1.9,5.5 L4.8,5.5 L4.8,10.5 L1.9,10.5 Z M-4.8,5.5 L-1.9,5.5 L-1.9,10.5 L-4.8,10.5 Z', .9],
  airliner: [PLANE + ' M5.6,-3.6 L8.2,-3.6 L8.2,1.6 L5.6,1.6 Z M-8.2,-3.6 L-5.6,-3.6 L-5.6,1.6 L-8.2,1.6 Z', 1.08],
  heavy:    ['M0,-19 L3.4,-13 L3.4,-4 L19,5 L19,8.5 L3.4,4 L2.8,13 L7.5,17 L7.5,19.5 L0,17.5 L-7.5,19.5 L-7.5,17 L-2.8,13 L-3.4,4 L-19,8.5 L-19,5 L-3.4,-4 L-3.4,-13 Z ' +
            'M7,-3.2 L9.6,-3.2 L9.6,2.4 L7,2.4 Z M12.4,-.2 L15,-.2 L15,5.4 L12.4,5.4 Z M-9.6,-3.2 L-7,-3.2 L-7,2.4 L-9.6,2.4 Z M-15,-.2 L-12.4,-.2 L-12.4,5.4 L-15,5.4 Z', 1.25],
  fighter:  ['M0,-17 L2,-9 L3,-2 L13,8 L13,10.5 L3,9 L4,15 L4,16.5 L0,15 L-4,16.5 L-4,15 L-3,9 L-13,10.5 L-13,8 L-3,-2 L-2,-9 Z', .9],
  glider:   ['M0,-9 L1,-6 L1,-3 L19,-2 L19,0 L1,0 L.6,11 L4,11 L4,12.6 L-4,12.6 L-4,11 L-.6,11 L-1,0 L-19,0 L-19,-2 L-1,-3 L-1,-6 Z', .9],
};
const acShape = a => AC_SHAPES[a.size] || AC_SHAPES[a.kind === 'commercial' ? 'airliner' : 'light'];
const acPlane = (a, col, sc, sw) => { const [d, k] = acShape(a);
  return `<path d="${d}" fill="${col}" stroke="#000" stroke-width="${(sw / k).toFixed(2)}" stroke-linejoin="round" transform="rotate(${a.trk || 0}) scale(${(sc * k).toFixed(3)})"/>`; };

// CH-47 Chinook: long body, tandem three-blade rotors turning opposite ways
const isChinook = a => /^(H47|H46|B234|BV234|CH47|MH47|HH47)$/i.test(a.type || '') ||
  /chinook|\b[cmh]h-?47|\bch-?46|sea knight|vertol\s*107|(boeing|vertol)[^,]*\b234\b/i.test(a.typeName || '');
const CHINOOK_BODY = 'M-2.8,-16.5 Q0,-19.5 2.8,-16.5 L3.3,13 Q3.3,17.5 0,18.5 Q-3.3,17.5 -3.3,13 Z ' +
                     'M3.3,-3 L5.4,-3 L5.4,8 L3.3,8 Z M-5.4,-3 L-3.3,-3 L-3.3,8 L-5.4,8 Z';
const chinookRotor = (y, cls, fill, stroke) => `<g transform="translate(0,${y})"><g${cls ? ` class="${cls}"` : ' transform="rotate(30)"'}>` +
  [0, 120, 240].map(r => `<path d="M-1.4,0 L1.4,0 L1.1,-15.5 L-1.1,-15.5 Z" transform="rotate(${r})" fill="${fill}"${stroke ? ` stroke="${stroke}" stroke-width="1"` : ''}/>`).join('') +
  `<circle r="1.8" fill="${fill}"${stroke ? ` stroke="${stroke}" stroke-width="1"` : ''}/></g></g>`;
const chinookSvg = (col, spin, stroke, bladeFill) =>
  `<path d="${CHINOOK_BODY}" fill="${col}"${stroke ? ` stroke="${stroke}" stroke-width="1"` : ''}/>` +
  chinookRotor(-11.5, spin ? 'rotor' : '', bladeFill, stroke) + chinookRotor(12, spin ? 'rotor rev' : '', bladeFill, stroke);
const HELI_BODY = 'M0,-10 C4.2,-10 4.8,-4 4.3,1 C3.9,4.2 2.2,6 0,6 C-2.2,6 -3.9,4.2 -4.3,1 C-4.8,-4 -4.2,-10 0,-10 Z M-1.2,5 L1.2,5 L1.2,15 L-1.2,15 Z M-4.5,14.2 L4.5,14.2 L4.5,16.8 L-4.5,16.8 Z';
const ROTOR = '<g transform="translate(0,-3)"><g class="rotor"><path d="M-20,-1.6 L20,-1.6 L20,1.6 L-20,1.6 Z M-1.6,-20 L1.6,-20 L1.6,20 L-1.6,20 Z" fill="#f2f6fa" fill-opacity=".9" stroke="#000" stroke-width="1.2"/></g></g>';
const STOPS = [[0, [255, 122, 26]], [2000, [255, 212, 0]], [5000, [95, 224, 95]], [12000, [38, 215, 232]], [25000, [59, 123, 255]], [40000, [212, 92, 255]]];
function altColor(alt) {
  if (alt === 'ground' || alt == null) return '#a0a0a0';
  for (let i = 1; i < STOPS.length; i++) { const [a1, c1] = STOPS[i - 1], [a2, c2] = STOPS[i];
    if (alt <= a2) { const f = Math.max(0, (alt - a1) / (a2 - a1)); return `rgb(${c1.map((v, k) => Math.round(v + (c2[k] - v) * f))})`; } }
  return 'rgb(212,92,255)';
}
const altShort = a => a === 'ground' ? 'GND' : a == null ? '' : a >= 18000 ? 'FL' + Math.round(a / 100) : (Math.round(a / 100) * 100).toLocaleString() + "'";
const altLong = a => a === 'ground' ? 'Ground' : a == null ? '---' : a >= 18000 ? 'FL' + String(Math.round(a / 100)).padStart(3, '0') : a.toLocaleString() + ' ft';
const nm = d => d < 10 ? d.toFixed(1) : Math.round(d);
const nameOf = a => a.flight || a.reg || a.hex.toUpperCase();
const vArrow = vr => vr > 300 ? '▲' : vr < -300 ? '▼' : '';
let tr = 25, tFilter = 'all', tWx = false, tOn = false, tPoll = null, tTick = null, tData = null, tAt = 0, tSel = null, details = {}, seen = {};
try { seen = JSON.parse(localStorage.getItem('lw-seen') || '{}'); } catch (e) {}
function saveSeen() { try { localStorage.setItem('lw-seen', JSON.stringify(seen)); } catch (e) {} }
const alerting = a => CFG.alertNm > 0 && a.alt !== 'ground' && a.alt != null && a.dist <= CFG.alertNm && ((CFG.alertHeli && isHeli(a)) || (CFG.alertMil && a.kind === 'military'));
const unseen = a => !(seen[a.hex] && Date.now() - seen[a.hex] < 3 * 3600e3);
const markSeen = a => { seen[a.hex] = Date.now(); saveSeen(); };
const alertsFor = k => (tData ? tData.aircraft : []).filter(a => alerting(a) && unseen(a) && FN[k](a) && (k === 'heli' ? isHeli(a) : a.kind === 'military'));
function geo() {
  const el = $('tmap'), W = el.clientWidth, H = el.clientHeight, R = Math.min(W, H) / 2 - 22, ppn = R / tr, cosl = Math.cos(CFG.lat * Math.PI / 180);
  const native = z => 256 * 2 ** z / (360 * 60 * cosl), z = Math.max(3, Math.min(16, Math.floor(Math.log2(ppn / native(0))))), s = ppn / native(z);
  const [cx, cy] = mercPx(CFG.lat, CFG.lon, z).map(v => v * s);
  return {W, H, R, z, s, xy: (la, lo) => { const [x, y] = mercPx(la, lo, z); return [x * s - cx + W / 2, y * s - cy + H / 2]; }};
}
let G = null;
function tLayout() {
  G = geo();
  tiles($('t-base'), G.z, G.s, imagery, G.W, G.H);
  if (tWx) tiles($('t-wx'), G.z, G.s, (z, x, y) => `${TILECACHE}${mrmsLayer(mrmsNow())}/${z}/${x}/${y}.png`, G.W, G.H,
                 (z, x, y) => `${IEM}/${z}/${x}/${y}.png?v=${Math.floor(Date.now() / 300000)}`); else $('t-wx').innerHTML = '';
  $('t-range').innerHTML = RANGES.map(r => `<button data-r="${r}" class="${r === tr ? 'on' : ''}">${r} NM</button>`).join('') + `<button class="wx ${tWx ? 'on' : ''}" data-wx="1">WX</button>`;
  tDraw();
}
function now(a) {
  const dt = Math.min(20, (Date.now() - tAt) / 1000);
  if (!a.gs || a.trk == null || a.alt === 'ground' || dt <= 0) return [a.lat, a.lon];
  const d = a.gs * dt / 216000, t = a.trk * Math.PI / 180;
  return [a.lat + d * Math.cos(t), a.lon + d * Math.sin(t) / Math.cos(a.lat * Math.PI / 180)];
}
function tDraw() {
  if (!G || !tOn) return;
  const C = [G.W / 2, G.H / 2];
  let svg = [0.5, 1].map(f => `<circle cx="${C[0]}" cy="${C[1]}" r="${G.R * f}" fill="none" stroke="#7fd4ff" stroke-opacity=".45" stroke-width="1.5"/>` +
    `<text x="${C[0] + G.R * f * .707 + 4}" y="${C[1] - G.R * f * .707 - 4}" fill="#9fdcff" font-size="11">${tr * f} NM</text>`).join('');
  AIRPORTS.forEach(([id, la, lo]) => { const [x, y] = G.xy(la, lo); if (x > -20 && y > -20 && x < G.W + 20 && y < G.H + 20)
    svg += `<circle cx="${x}" cy="${y}" r="5" fill="none" stroke="#8fe3ff" stroke-width="2"/><text x="${x + 8}" y="${y - 6}" fill="#8fe3ff" font-size="11" font-weight="700">${id}</text>`; });
  svg += `<circle cx="${C[0]}" cy="${C[1]}" r="6" fill="#ff3b30" stroke="#fff" stroke-width="2"/><text x="${C[0] + 9}" y="${C[1] + 15}" fill="#fff" font-size="13" font-weight="800">${esc(CFG.label)}</text>`;
  const list = (tData ? tData.aircraft : []).filter(a => a.dist <= tr * 1.45);
  const near = [], spots = [];   // label the closest planes, skipping any that would sit on top of another label
  list.filter(a => a.hex === tSel).concat(list.filter(a => a.hex !== tSel && a.dist <= tr && FN[tFilter](a))).forEach(a => {
    const [x, y] = G.xy(...now(a));
    if (a.hex === tSel || (near.length < 10 && !spots.some(([sx, sy]) => Math.abs(sx - x) < 70 && Math.abs(sy - y) < 30)) &&
        Math.hypot(x - C[0], y - C[1]) > 18) { near.push(a.hex); spots.push([x, y]); }
  });
  list.forEach(a => { if (a.trail && a.trail.length > 1 && (FN[tFilter](a) || a.hex === tSel))
    svg += `<polyline points="${a.trail.concat([now(a)]).map(p => G.xy(p[0], p[1]).map(v => v.toFixed(1)).join(',')).join(' ')}" fill="none" stroke="${altColor(a.alt)}" stroke-width="${a.hex === tSel ? 3 : 1.6}" stroke-opacity=".55"/>`; });
  list.slice().reverse().forEach(a => {
    const [x, y] = G.xy(...now(a)); if (x < -30 || y < -30 || x > G.W + 30 || y > G.H + 30) return;
    const col = a.emergency ? '#ff2a2a' : altColor(a.alt), sel = a.hex === tSel, sc = sel ? .95 : .75, op = FN[tFilter](a) || sel ? 1 : .3;
    svg += `<g class="ac" data-hex="${a.hex}" opacity="${op}" transform="translate(${x.toFixed(1)},${y.toFixed(1)})"><circle r="20" fill="transparent"/>` +
      (sel ? `<circle r="22" fill="none" stroke="#fff" stroke-width="2"/>` : '') +
      (isChinook(a) ? `<g transform="rotate(${a.trk || 0}) scale(${sc * 1.15})">${chinookSvg(col, a.alt !== 'ground', '#000', '#f2f6fa')}</g>`
      : isHeli(a) ? `<g transform="rotate(${a.trk || 0}) scale(${sc})"><path d="${HELI_BODY}" fill="${col}" stroke="#000" stroke-width="1" transform="scale(1.5)"/>${ROTOR}</g>`
                 : acPlane(a, col, sc, 1.4));
    if (near.includes(a.hex) || sel) svg += `<text x="15" y="-2" fill="#fff" font-size="12" font-weight="700">${esc(nameOf(a))}</text><text x="15" y="12" fill="${col}" font-size="11" font-weight="600">${altShort(a.alt)}</text>`;
    svg += '</g>';
  });
  $('t-svg').innerHTML = svg;
}
function tList() {
  const all = tData ? tData.aircraft.filter(a => a.dist <= tr) : [];
  $('t-count').textContent = `${all.length} aircraft within ${tr} NM`;
  $('t-seg').innerHTML = FILTERS.map(([k, l]) => `<button data-f="${k}" class="${k === tFilter ? 'on' : ''}${k !== tFilter && (k === 'heli' || k === 'military') && alertsFor(k).length ? ' flash' : ''}">${l}<small>${all.filter(FN[k]).length}</small></button>`).join('');
  const list = all.filter(FN[tFilter]);
  $('t-list').innerHTML = list.length ? list.slice(0, 25).map(a => `<div class="arow" data-hex="${a.hex}"><div class="bar" style="background:${a.emergency ? '#ff2a2a' : altColor(a.alt)}"></div>
      <div style="min-width:0"><b>${esc(nameOf(a))}<small>${esc(a.type || '')}</small></b><div class="s">${esc(a.airline || a.typeName || a.cat || '')}</div></div>
      <div class="r"><div>${altShort(a.alt) || '---'} ${vArrow(a.vr)}</div><div>${nm(a.dist)} NM ${cmp16(a.brg)}</div></div></div>`).join('')
    : `<div class="sub" style="padding:18px;text-align:center">${tData ? 'Nothing in this group within ' + tr + ' NM right now.' : 'Loading…'}</div>`;
}
async function tRefresh() {
  try { tData = await api('/api/traffic'); tAt = Date.now(); } catch (e) { return; }
  if (tOn) { tList(); tDraw(); if (tSel) renderSheet(); }
  checkAlerts(); clearOldNotifications();
}
async function clearOldNotifications() {   // remove lock-screen alerts for aircraft that have left the alert range
  try {
    if (!('serviceWorker' in navigator)) return;
    const reg = await navigator.serviceWorker.getRegistration('/'); if (!reg || !reg.getNotifications) return;
    const active = new Set((tData ? tData.aircraft : []).filter(alerting).map(a => a.hex));
    (await reg.getNotifications()).forEach(n => { if (n.tag && !active.has(n.tag)) n.close(); });
  } catch (e) {}
}
function startTraffic() { if (tOn) return; tOn = true; tLayout(); tList(); tRefresh(); tPoll = setInterval(tRefresh, 5000); tTick = setInterval(tDraw, 1000); }
function stopTraffic() { if (!tOn) return; tOn = false; clearInterval(tPoll); clearInterval(tTick); $('t-base').innerHTML = ''; $('t-wx').innerHTML = ''; }
$('t-range').addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; if (b.dataset.wx) tWx = !tWx; else tr = +b.dataset.r; tLayout(); tList(); });
$('t-seg').addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; tFilter = b.dataset.f;
  if (tFilter === 'heli' || tFilter === 'military') alertsFor(tFilter).forEach(markSeen); tList(); tDraw(); checkAlerts(); });
$('t-svg').addEventListener('click', e => { const g = e.target.closest('.ac'); if (g) openSheet(g.dataset.hex); });
$('t-list').addEventListener('click', e => { const r = e.target.closest('.arow'); if (r) openSheet(r.dataset.hex); });
addEventListener('resize', () => { if (tOn) tLayout(); if (rOn) drawRadar(); });

// ------------------------------------------------------------------ aircraft detail sheet
async function openSheet(hex) {
  tSel = hex;
  const a = tData && tData.aircraft.find(p => p.hex === hex); if (a) markSeen(a);
  $('shade').style.display = 'block'; $('sheet').classList.add('on');
  renderSheet(); tDraw(); checkAlerts();
  if (!details[hex] && a) {
    details[hex] = {loading: true}; renderSheet();
    try { details[hex] = await api(`/api/aircraft?hex=${a.hex}&cs=${encodeURIComponent(a.flight || '')}&type=${encodeURIComponent(a.type || '')}&cat=${encodeURIComponent(a.cat || '')}&lat=${a.lat}&lon=${a.lon}`); }
    catch (e) { details[hex] = {}; }
    if (tSel === hex) renderSheet();
  }
}
function closeSheet() { tSel = null; $('shade').style.display = 'none'; $('sheet').classList.remove('on'); tDraw(); }
$('shade').onclick = closeSheet;
function renderSheet() {
  const a = tData && tData.aircraft.find(p => p.hex === tSel), d = details[tSel] || {};
  if (a) details[tSel + ':last'] = a;
  const p = a || details[tSel + ':last']; if (!p) return closeSheet();
  const ph = d.photo, r = d.route, info = d.info || {};
  const ap = (x, c) => `<div class="${c}"><b>${esc(x.iata || x.icao)}</b><span>${esc(x.city || x.name)}</span></div>`;
  const vr = p.vr == null ? '---' : Math.abs(p.vr) < 100 ? 'Level' : `${p.vr > 0 ? '▲' : '▼'} ${Math.abs(Math.round(p.vr / 10) * 10).toLocaleString()}<i> fpm</i>`;
  $('sheet').innerHTML = `<div class="ph">${ph ? `<img src="${esc(ph.src)}" referrerpolicy="no-referrer" alt=""><div class="credit">${ph.stock ? '' : 'Photo: '}${ph.by ? '© ' + esc(ph.by) + ' / ' : ''}${esc(ph.site || '')}${ph.license ? ' · ' + esc(ph.license) : ''}</div>`
      : `<div class="none">${'loading' in d ? 'Looking for a photo…' : 'No photo available'}</div>`}<div class="x" id="sx">✕</div></div>
    ${ph && ph.stock ? `<div class="typical">Typical ${esc(ph.label || p.type)} photo · not this exact aircraft</div>` : ''}
    <div class="body"><h2>${esc(nameOf(p))}${p.reg && p.reg !== p.flight ? `<span>${esc(p.reg)}</span>` : ''}</h2>
      <div class="sub">${esc([p.airline || (r && r.airline), p.typeName || info.typeName || p.type || p.cat].filter(Boolean).join(' · '))}</div>
      ${r && r.from && r.to ? `<div class="route">${ap(r.from, '')}<div style="padding:0 10px;color:var(--accent);font-size:24px">→</div>${ap(r.to, 'to')}</div>`
        : `<div class="route none">${'loading' in d ? 'Looking up the route…' : p.squawk === '1200' ? 'VFR flight · no flight plan filed' : p.kind === 'private' ? 'Private flight · route not public' : 'Route not published'}</div>`}
      <div class="stats">
        <div><small>ALTITUDE</small><b style="color:${altColor(p.alt)}">${altLong(p.alt)}</b></div>
        <div><small>VERTICAL</small><b>${vr}</b></div>
        <div><small>SPEED${p.gs != null ? ' · ' + Math.round(p.gs) + ' KT' : ''}</small><b>${p.gs != null ? Math.round(p.gs * 1.15078) + '<i> mph</i>' : '---'}</b></div>
        <div><small>HEADING</small><b>${p.trk != null ? Math.round(p.trk) + '°<i> ' + cmp16(p.trk) + '</i>' : '---'}</b></div>
        <div><small>FROM ${esc(CFG.label)}</small><b>${nm(p.dist)}<i> NM ${cmp16(p.brg)}</i></b></div>
        <div><small>SQUAWK</small><b>${esc(p.squawk || '---')}</b></div>
      </div>${a ? '' : '<div class="note" style="color:var(--warn)">Out of range — last position shown</div>'}</div>`;
  $('sx').onclick = closeSheet;
}

// ------------------------------------------------------------------ helicopter / military alerts
function checkAlerts() {
  const list = (tData ? tData.aircraft : []).filter(a => alerting(a) && unseen(a)).sort((x, y) => x.dist - y.dist);
  $('tabs').querySelector('[data-p="traffic"]').classList.toggle('alert', list.length > 0 && pane !== 'traffic');
  const box = $('alert');
  if (pane === 'traffic' || !list.length) { box.classList.remove('on'); return; }
  const a = list[0], heli = isHeli(a), mil = a.kind === 'military';
  let rel = '';
  if (a.trk != null) { const off = Math.abs(((a.trk - (a.brg + 180) % 360) % 360 + 540) % 360 - 180); rel = off < 45 ? ` · toward ${CFG.label}` : off > 135 ? ' · moving away' : ' · passing by'; }
  box.dataset.hex = a.hex;
  box.innerHTML = (isChinook(a) ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0}) scale(1.2)">${chinookSvg('#fff', true, '#c8102e', '#fff')}</g></svg>`
    : heli ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0})"><path d="${HELI_BODY}" fill="#fff" transform="scale(1.5)"/><g transform="translate(0,-3)"><g class="rotor"><path d="M-20,-1.6 L20,-1.6 L20,1.6 L-20,1.6 Z M-1.6,-20 L1.6,-20 L1.6,20 L-1.6,20 Z" fill="#fff"/></g></g></g></svg>`
      : `<svg viewBox="-24 -24 48 48"><circle r="21" fill="none" stroke="#fff" stroke-width="3"/><path d="M0,-17 L4,-5.5 L16.2,-5.3 L6.5,2 L10,13.8 L0,6.8 L-10,13.8 L-6.5,2 L-16.2,-5.3 L-4,-5.5 Z" fill="#fff"/></svg>`) +
    `<div class="t"><div>${mil && heli ? 'MILITARY HELICOPTER' : heli ? 'HELICOPTER' : 'MILITARY AIRCRAFT'} NEARBY${list.length > 1 ? ` · +${list.length - 1}` : ''}</div>` +
    `<div>${esc(nameOf(a))} · ${esc((a.typeName || a.type || '').replace(/ helicopter$/i, ''))}</div>` +
    `<div>${nm(a.dist)} NM ${cmp16(a.brg)} · ${altLong(a.alt)}${a.trk != null ? ' · heading ' + cmp16(a.trk) : ''}${rel}</div></div><div class="ax" id="ax">✕</div>`;
  box.classList.add('on');
}
$('alert').addEventListener('click', e => {
  const hex = $('alert').dataset.hex, a = tData && tData.aircraft.find(p => p.hex === hex);
  if (e.target.closest('#ax')) { if (a) markSeen(a); checkAlerts(); return; }
  if (!a) return;
  if (tr < a.dist) tr = RANGES.find(r => r >= a.dist) || 50;
  go('traffic'); openSheet(hex);
});

// ------------------------------------------------------------------ push notifications
const pushOK = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone;
async function pushSub() { if (!pushOK) return null; const r = await navigator.serviceWorker.getRegistration('/'); return r && r.pushManager.getSubscription(); }
async function pushUI() {
  const sub = await pushSub().catch(() => null);
  $('pushon').style.display = sub ? 'none' : ''; $('pushtest').style.display = sub ? '' : 'none'; $('pushoff').style.display = sub ? '' : 'none';
  if (!pushOK) $('pushmsg').textContent = standalone ? 'This phone does not support notifications (iOS 16.4 or newer is needed).'
    : 'To get alerts, add Lakewatch to your Home Screen first (Share \u2192 Add to Home Screen), then open it from there.';
  else if (sub) $('pushmsg').textContent = `Alerts are on for this phone: helicopters and military aircraft within ${CFG.alertNm} NM.`;
  else if (Notification.permission === 'denied') $('pushmsg').textContent = 'Notifications are blocked. Turn them on in Settings \u2192 Notifications \u2192 Lakewatch.';
  $('pushon').disabled = !pushOK;
}
$('pushon').onclick = async () => {
  try {
    const perm = await Notification.requestPermission();
    if (perm !== 'granted') return pushUI();
    const reg = await navigator.serviceWorker.register('/sw.js');
    await navigator.serviceWorker.ready;
    const key = (await api('/api/push-key')).key;
    if (!key) { $('pushmsg').textContent = 'The Pi needs one more package for alerts: sudo apt install -y python3-cryptography'; return; }
    const raw = Uint8Array.from(atob(key.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((key.length + 3) % 4)), c => c.charCodeAt(0));
    const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: raw});
    await fetch('/api/push-subscribe', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(sub)});
    await fetch('/api/push-test', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(sub)});
  } catch (e) { $('pushmsg').textContent = 'Could not turn on alerts: ' + e.message; return; }
  pushUI();
};
$('pushtest').onclick = async () => {
  const sub = await pushSub(); if (!sub) return pushUI();
  const r = await (await fetch('/api/push-test', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(sub)})).json();
  $('pushmsg').textContent = r.ok ? 'Test sent. It should arrive in a few seconds.' : 'The test could not be sent. Check the Pi has internet.';
};
$('pushoff').onclick = async () => {
  const sub = await pushSub();
  if (sub) { await fetch('/api/push-unsubscribe', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(sub)}); await sub.unsubscribe(); }
  pushUI();
};
if (pushOK) navigator.serviceWorker.register('/sw.js').catch(() => {});
pushUI();

// ------------------------------------------------------------------ start
refresh(); setInterval(refresh, 30000);
setInterval(() => { if (!tOn) tRefresh(); }, 20000); tRefresh();
document.addEventListener('visibilitychange', () => { if (!document.hidden) { refresh(); tRefresh(); } });
let startPane = 'lake'; try { startPane = localStorage.getItem('lw-pane') || 'lake'; } catch (e) {}
if (location.search.startsWith('?v=')) history.replaceState(null, '', '/');
const linkHex = new URLSearchParams(location.search).get('hex');      // opened from an alert notification
if (linkHex) {
  history.replaceState(null, '', '/');
  go('traffic');
  (async function wait(n) {
    const a = tData && tData.aircraft.find(p => p.hex === linkHex);
    if (a) { if (tr < a.dist) { tr = RANGES.find(r => r >= a.dist) || 50; tLayout(); } openSheet(linkHex); }
    else if (n < 20) setTimeout(() => wait(n + 1), 500);
  })(0);
} else go(TITLES[startPane] ? startPane : 'lake');
</script>
</body></html>
"""

SKY_JS = PAGE[PAGE.index("const ICONS = {"):PAGE.index("function moonPhase")]
PHONE_VERSION = hashlib.sha1((PHONE_PAGE + SKY_JS + repr((ALERT_RANGE_NM, ALERT_HELICOPTERS, ALERT_MILITARY,
    TRAFFIC_LAT, TRAFFIC_LON, RADAR_ZOOM, RADAR_LABEL))).encode()).hexdigest()[:10]   # settings changes reload phones too
ICON_180 = base64.b64decode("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")
ICON_512 = base64.b64decode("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")
MANIFEST = json.dumps({"name": "Lakewatch", "short_name": "Lakewatch", "start_url": "/", "display": "standalone",
                       "background_color": "#0b1724", "theme_color": "#0b1724",
                       "icons": [{"src": "/icon-180.png", "sizes": "180x180", "type": "image/png"},
                                 {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]}).encode()
LOGIN_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="Lakewatch">
<link rel="apple-touch-icon" href="/icon-180.png"><title>Lakewatch</title>
<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0b1724;color:#eef4fb;
font-family:-apple-system,BlinkMacSystemFont,sans-serif}form{width:280px;text-align:center}img{width:96px;border-radius:22px}
h1{font-size:26px;margin:14px 0 20px}input{width:100%;font-size:28px;text-align:center;letter-spacing:.3em;padding:12px;border-radius:14px;
border:1px solid #22405f;background:#13253a;color:#fff;box-sizing:border-box}button{margin-top:14px;width:100%;font-size:18px;font-weight:700;
padding:14px;border:0;border-radius:14px;background:#2b5583;color:#fff}p{color:#ff8a8a;min-height:1.2em}</style></head>
<body><form method="post" action="/login"><img src="/icon-180.png" alt=""><h1>Lakewatch</h1>
<input name="pin" type="password" inputmode="numeric" autocomplete="current-password" placeholder="PIN" autofocus>
<p>__MSG__</p><button>Open</button></form></body></html>"""


def _phone_secret():
    f = DATA_DIR / "phone_secret"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
    return f.read_text().strip()


def phone_token():
    return hmac.new(_phone_secret().encode(), ("pin:" + PHONE_PIN).encode(), hashlib.sha256).hexdigest()


# ----------------------------------------------------- phone push alerts ---
# Web Push (the standard iPhone home-screen apps use since iOS 16.4). Needs the
# "cryptography" package, which Raspberry Pi OS normally has; if it's missing:
#   sudo apt install -y python3-cryptography
PUSH_SUBS_FILE = DATA_DIR / "push_subs.json"
PUSH_CONTACT = "https://github.com/mdlong754/lakewatch"     # required by Apple's push service
_push_lock = threading.Lock()
_push_sent = {}      # hex -> time a push went out for it


def _b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64u(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _vapid_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    f = DATA_DIR / "vapid_private.pem"
    if f.exists():
        return serialization.load_pem_private_key(f.read_bytes(), password=None)
    key = ec.generate_private_key(ec.SECP256R1())
    f.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    return key


def _point(pub):
    from cryptography.hazmat.primitives import serialization
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def push_public_key():
    try:
        return _b64u(_point(_vapid_key().public_key()))
    except ImportError:
        return ""


def _vapid_header(endpoint):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    key = _vapid_key()
    u = urllib.parse.urlparse(endpoint)
    head = _b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = _b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600,
                             "sub": PUSH_CONTACT}, separators=(",", ":")).encode())
    r, s = decode_dss_signature(key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
    jwt = f"{head}.{body}.{_b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={jwt}, k={_b64u(_point(key.public_key()))}"


def _encrypt(sub, plaintext):
    """RFC 8291 message encryption (aes128gcm)."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    ua_pub = _unb64u(sub["keys"]["p256dh"])
    auth = _unb64u(sub["keys"]["auth"])
    eph = ec.generate_private_key(ec.SECP256R1())
    as_pub = _point(eph.public_key())
    shared = eph.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    hm = lambda k, m: hmac.new(k, m, hashlib.sha256).digest()
    ikm = hm(hm(auth, shared), b"WebPush: info\x00" + ua_pub + as_pub + b"\x01")
    salt = secrets.token_bytes(16)
    prk = hm(salt, ikm)
    cek = hm(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = hm(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    ct = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_pub)]) + as_pub + ct


def push_subs():
    try:
        return json.loads(PUSH_SUBS_FILE.read_text())
    except Exception:
        return []


def push_save(subs):
    PUSH_SUBS_FILE.write_text(json.dumps(subs))


def send_push(sub, payload):
    """Returns False if the phone has unsubscribed (so it can be forgotten)."""
    req = urllib.request.Request(sub["endpoint"], data=_encrypt(sub, json.dumps(payload).encode()), method="POST",
                                 headers={"TTL": "3600", "Urgency": "high", "Content-Encoding": "aes128gcm",
                                          "Content-Type": "application/octet-stream",
                                          "Authorization": _vapid_header(sub["endpoint"])})
    try:
        with urllib.request.urlopen(req, timeout=15):
            return True
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return False
        print(f"push failed ({e.code}): {e.read()[:200]!r}", flush=True)
        return True


def push_all(payload):
    with _push_lock:
        subs = push_subs()
        keep = []
        for s in subs:
            try:
                ok = send_push(s, payload)
            except Exception as e:
                print(f"push error: {e}", flush=True)
                ok = True
            if ok:
                keep.append(s)
        if len(keep) != len(subs):
            push_save(keep)
        return len(keep)


TANDEM_TYPES = re.compile(r"^(H47|H46|B234|BV234|CH47|MH47|HH47)$", re.I)
TANDEM_NAMES = re.compile(r"chinook|\b[cmh]h-?47|\bch-?46|sea knight|vertol\s*107|(boeing|vertol)[^,]*\b234\b", re.I)


def _is_heli(a):
    return ("helicopter" in f"{a.get('cat', '')} {a.get('typeName', '')}".lower()
            or bool(TANDEM_TYPES.match(a.get("type") or "")) or bool(TANDEM_NAMES.search(a.get("typeName") or "")))


def push_alert_loop():
    """Watch for helicopters and military aircraft and push one alert per aircraft every 3 hours."""
    time.sleep(30)
    while True:
        try:
            if ALERT_RANGE_NM and push_subs():
                now = time.time()
                planes = get_traffic().get("aircraft", [])
                active = [a["hex"] for a in planes if a.get("alt") not in (None, "ground") and a["dist"] <= ALERT_RANGE_NM
                          and ((ALERT_HELICOPTERS and _is_heli(a)) or (ALERT_MILITARY and a.get("kind") == "military"))]
                for a in planes:
                    heli, mil = _is_heli(a), a.get("kind") == "military"
                    if a.get("alt") in (None, "ground") or a["dist"] > ALERT_RANGE_NM:
                        continue
                    if not ((ALERT_HELICOPTERS and heli) or (ALERT_MILITARY and mil)):
                        continue
                    if now - _push_sent.get(a["hex"], 0) < 3 * 3600:
                        continue
                    _push_sent[a["hex"]] = now
                    what = "Military helicopter" if heli and mil else "Helicopter" if heli else "Military aircraft"
                    name = a.get("flight") or a.get("reg") or a["hex"].upper()
                    model = re.sub(r" helicopter$", "", a.get("typeName") or a.get("type") or "", flags=re.I)
                    alt = "on the ground" if a["alt"] == "ground" else (
                        f"FL{round(a['alt'] / 100)}" if a["alt"] >= 18000 else f"{a['alt']:,} ft")
                    heading = f", heading {compass(a['trk'])[0]}" if a.get("trk") is not None else ""
                    push_all({"title": f"{what} nearby",
                              "body": f"{name}{' · ' + model if model else ''} — {round(a['dist'])} NM "
                                      f"{compass(a['brg'])[0]} of {RADAR_LABEL}, {alt}{heading}",
                              "tag": a["hex"], "url": f"/?hex={a['hex']}", "active": active})
                for h in [h for h, t in _push_sent.items() if now - t > 6 * 3600]:
                    del _push_sent[h]
        except Exception as e:
            print(f"push alerts: {e}", flush=True)
        time.sleep(30)


SW_JS = b"""self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data.json(); } catch (x) { d = {title: 'Lakewatch', body: e.data ? e.data.text() : ''}; }
  e.waitUntil(self.registration.showNotification(d.title || 'Lakewatch',
    {body: d.body || '', icon: '/icon-180.png', badge: '/icon-180.png', tag: d.tag, data: {url: d.url || '/'}})
    .then(() => d.active ? self.registration.getNotifications() : [])
    .then(list => list.forEach(n => { if (n.tag && n.tag !== d.tag && !d.active.includes(n.tag)) n.close(); }))
    .catch(() => {}));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || '/';
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(list => {
    for (const c of list) { if ('navigate' in c) { c.navigate(url); return c.focus(); } }
    return self.clients.openWindow(url);
  }));
});
"""


_pin_fails = []      # times of recent wrong PINs (shared by everyone, so guessing from many devices doesn't help)


class PhoneHandler(Handler):
    OPEN = {"/manifest.json", "/icon-180.png", "/icon-512.png", "/login", "/sw.js"}

    def _authed(self):
        if not PHONE_PIN:
            return True
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "lw" and hmac.compare_digest(v, phone_token()):
                return True
        return False

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/manifest.json":
            return self._send(200, "application/manifest+json", MANIFEST, cache="max-age=86400")
        if path in ("/icon-180.png", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"):
            return self._send(200, "image/png", ICON_180, cache="max-age=86400")
        if path == "/icon-512.png":
            return self._send(200, "image/png", ICON_512, cache="max-age=86400")
        if path == "/login":
            return self._send(200, "text/html; charset=utf-8", LOGIN_PAGE.replace("__MSG__", "").encode())
        if path == "/sw.js":
            return self._send(200, "text/javascript", SW_JS)
        if not self._authed():
            if path.startswith("/api/"):
                return self._send(401, "application/json", b'{"error":"login"}')
            self.send_response(303)
            self.send_header("Location", "/login")
            self.end_headers()
            return
        if path == "/":
            page = (PHONE_PAGE.replace("__TLAT__", str(TRAFFIC_LAT)).replace("__TLON__", str(TRAFFIC_LON))
                    .replace("__RLABEL__", RADAR_LABEL.replace("'", "")).replace("__RZOOM__", str(RADAR_ZOOM))
                    .replace("__ALERTNM__", str(ALERT_RANGE_NM))
                    .replace("__ALERTHELI__", "true" if ALERT_HELICOPTERS else "false")
                    .replace("__ALERTMIL__", "true" if ALERT_MILITARY else "false")
                    .replace("__SKYICONS__", SKY_JS).replace("__APPVER__", PHONE_VERSION))
            return self._send(200, "text/html; charset=utf-8", page.encode())
        if path == "/api/push-key":
            return self._send(200, "application/json", json.dumps({"key": push_public_key()}).encode())
        if path.startswith(("/api/status", "/api/traffic", "/api/aircraft", "/chart/", "/stock/")):
            self._app_version = True
            return super().do_GET()
        self._send(404, "text/plain", b"not found")

    def do_POST(self):
        path = self.path.split("?")[0]
        if path.startswith("/api/push-"):
            if not self._authed():
                return self._send(401, "application/json", b'{"error":"login"}')
            n = min(int(self.headers.get("Content-Length") or 0), 5000)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                body = {}
            with _push_lock:
                subs = [x for x in push_subs() if x.get("endpoint") != body.get("endpoint")]
                if path == "/api/push-subscribe" and body.get("endpoint", "").startswith("https://") and body.get("keys"):
                    subs.append({"endpoint": body["endpoint"], "keys": body["keys"]})
                    push_save(subs)
                elif path == "/api/push-unsubscribe":
                    push_save(subs)
            if path == "/api/push-test":
                sub = {"endpoint": body.get("endpoint", ""), "keys": body.get("keys") or {}}
                try:
                    ok = sub["endpoint"].startswith("https://") and send_push(sub, {
                        "title": "Lakewatch alerts are on",
                        "body": f"You'll get a notice when a helicopter or military aircraft is within {ALERT_RANGE_NM} NM of {RADAR_LABEL}.",
                        "url": "/"})
                except Exception as e:
                    print(f"test push: {e}", flush=True)
                    ok = False
                return self._send(200, "application/json", json.dumps({"ok": bool(ok)}).encode())
            return self._send(200, "application/json", b'{"ok":true}')
        if path != "/login":
            return self._send(404, "text/plain", b"not found")
        n = min(int(self.headers.get("Content-Length") or 0), 1000)
        pin = (urllib.parse.parse_qs(self.rfile.read(n).decode(errors="ignore")).get("pin") or [""])[0].strip()
        now = time.time()
        _pin_fails[:] = [t for t in _pin_fails if now - t < 900]
        if len(_pin_fails) >= 10:
            print("phone app: too many wrong PINs, locked for 15 minutes", flush=True)
            return self._send(429, "text/html; charset=utf-8",
                              LOGIN_PAGE.replace("__MSG__", "Too many tries. Wait 15 minutes.").encode())
        if PHONE_PIN and hmac.compare_digest(pin, PHONE_PIN):
            self.send_response(303)
            self.send_header("Set-Cookie", f"lw={phone_token()}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Lax")
            self.send_header("Location", "/")
            self.end_headers()
        else:
            _pin_fails.append(now)
            time.sleep(1.5)            # slow down guessing
            self._send(200, "text/html; charset=utf-8", LOGIN_PAGE.replace("__MSG__", "Wrong PIN").encode())


def main():
    global _status
    if STATUS_FILE.exists():  # show the last reading right away after a reboot
        try:
            _status = json.loads(STATUS_FILE.read_text())
        except Exception:
            pass
    station_load()
    threading.Thread(target=updater_loop, daemon=True).start()
    threading.Thread(target=flow_loop, daemon=True).start()
    threading.Thread(target=stock_prefetch_loop, daemon=True).start()
    threading.Thread(target=vrs_prewarm_loop, daemon=True).start()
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
    if PHONE_PORT:
        try:
            ph_srv = ThreadingHTTPServer(("0.0.0.0", PHONE_PORT), PhoneHandler)
            threading.Thread(target=ph_srv.serve_forever, daemon=True).start()
            threading.Thread(target=push_alert_loop, daemon=True).start()
            print(f"Phone app on port {PHONE_PORT}" + ("" if PHONE_PIN else " (no PIN set)"), flush=True)
        except OSError as e:
            print(f"Couldn't start the phone app on port {PHONE_PORT}: {e}", flush=True)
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


def map_check():
    """python3 lakewatch.py --mapcheck : test the radar base-map layers against the USGS servers."""
    noline = {"type": "esriSLS", "style": "esriSLSNull", "color": [0, 0, 0, 0], "width": 0}
    def dyn(i, src, extra):
        d = {"id": i, "source": {"type": "mapLayer", "mapLayerId": src}, "minScale": 0, "maxScale": 0}
        d.update(extra)
        return d
    box = "-9173958.2,4283552.6,-8586921.8,4650450.3"
    tests = {
        "lakes": ("https://hydro.nationalmap.gov/arcgis/rest/services/nhd/MapServer/export",
                  [dyn(901, 10, {"definitionExpression": "AREASQKM >= 8", "drawingInfo": {"renderer": {"type": "simple",
                   "symbol": {"type": "esriSFS", "style": "esriSFSSolid", "color": [46, 84, 122, 255], "outline": noline}}}})]),
        "rivers": ("https://hydro.nationalmap.gov/arcgis/rest/services/nhd/MapServer/export",
                   [dyn(902, 4, {"definitionExpression": "StreamOrde >= 7", "drawingInfo": {"renderer": {"type": "simple",
                    "symbol": {"type": "esriSLS", "style": "esriSLSSolid", "color": [56, 98, 140, 255], "width": 1.6}}}})]),
        "states": ("https://carto.nationalmap.gov/arcgis/rest/services/govunits/MapServer/export",
                   [dyn(911, 21, {"drawingInfo": {"renderer": {"type": "simple", "symbol": {"type": "esriSFS",
                    "style": "esriSFSNull", "color": [0, 0, 0, 0], "outline": {"type": "esriSLS", "style": "esriSLSSolid",
                    "color": [178, 188, 200, 230], "width": 1.5}}}}})]),
        "cities": ("https://carto.nationalmap.gov/arcgis/rest/services/govunits/MapServer/export",
                   [dyn(921, 24, {"definitionExpression": "(POPULATION >= 95000 OR (STATE_NAME = 'Kentucky' AND POPULATION >= 60000)"
                                                           " OR (STATE_NAME = 'West Virginia' AND PLACE_NAME = 'Charleston'))"
                                                           " AND PLACE_NAME <> 'Lexington-Fayette'", "drawingInfo": {"renderer": {"type": "simple",
                    "symbol": {"type": "esriSFS", "style": "esriSFSNull", "color": [0, 0, 0, 0], "outline": noline}},
                    "showLabels": True, "labelingInfo": [{"labelExpression": "[PLACE_NAME]", "useCodedValues": False,
                    "minScale": 0, "maxScale": 0, "labelPlacement": "esriServerPolygonPlacementAlwaysHorizontal",
                    "symbol": {"type": "esriTS", "color": [236, 241, 246, 255], "haloColor": [24, 28, 33, 255],
                    "haloSize": 1.6, "font": {"family": "Arial", "size": 11, "weight": "bold"}}}]}})]),
    }
    for name, (base, layers) in tests.items():
        q = urllib.parse.urlencode({"bbox": box, "bboxSR": 3857, "imageSR": 3857, "size": "960,600", "format": "png32",
                                    "transparent": "true", "dynamicLayers": json.dumps(layers), "f": "json"})
        try:
            r = json.loads(http(f"{base}?{q}", timeout=60))
            print(f"{name:7} {'OK' if r.get('href') else 'ERROR ' + json.dumps(r.get('error'))[:300]}", flush=True)
        except Exception as e:
            print(f"{name:7} ERROR {e}", flush=True)


if __name__ == "__main__":
    import sys
    if "--mapcheck" in sys.argv:
        map_check()
    elif "--stock" in sys.argv:
        stock_check()
    else:
        main()
