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
# Lake map screen: marina gas prices and the food boats' GPS trackers (the data behind sml.plus/map.html).
SMLPLUS_LOCATIONS_URL = "https://app.sml.plus/sml/data/sml_locations.php"
SMLPLUS_BOATS_URL = "https://app.sml.plus/sml/data/food_boat_tracks.php"
# Lake water alerts: SML+'s notice list (mostly AEP's daily 5 AM report; only unusual AEP notices pop up) and
# Virginia Dept. of Health harmful algae sampling (ArcGIS map behind VDH's HAB dashboard; the layer's address
# is looked up from the dashboard's web map each day, with the 2026 one as a fallback).
SMLPLUS_ALERTS_URL = "https://app.sml.plus/sml/data/alerts.php"
HAB_WEBMAP_URL = "https://www.arcgis.com/sharing/rest/content/items/b571208f08fc4e5a992073275f3b2ba0/data?f=json"
HAB_POINTS_URL = "https://services5.arcgis.com/8CMfd3uYk8d4J22E/arcgis/rest/services/2025_HAB_Sample_Results/FeatureServer/0"
HAB_BOX = (-79.95, 36.98, -79.50, 37.30)              # west, south, east, north: Smith Mountain Lake and its arms
LAKE_TZ = ZoneInfo("America/New_York")
WATER_TEMP_MAX_AGE_H = 3    # older than this counts as stale (same 3 hours the screens use)
WEATHER_LAT, WEATHER_LON = 37.2318, -79.8106          # Hardy, VA (weather screen)
WEATHER_PLACE = "Hardy, VA"
METAR_STATION = "KROA"                                # airport for the METAR/TAF screen (Roanoke)
RADAR_ZOOM = 7                                        # radar screen zoom: 7 = wide region ... 10 = close-up
RADAR_LAT, RADAR_LON = 37.19986, -79.77435            # radar map is centered on the red dot here
RADAR_LABEL = "STB"                                   # name shown next to the red dot
TRAFFIC_LAT, TRAFFIC_LON = RADAR_LAT, RADAR_LON         # air traffic screen is centered on the house
TRAFFIC_RANGE_NM = 25                                 # starting range for the air traffic screen (2.5, 5, 10, 25 or 50)
TRAFFIC_MAX_NM = 50                                   # farthest aircraft fetched
ALERT_RANGE_NM = 25            # pop-up on every screen when a helicopter or military aircraft is this close (0 = off)
ALERT_HELICOPTERS = True
ALERT_MILITARY = True
ALERT_QUIET_MIN = 15           # after an alert is tapped or closed, no new alert for that same aircraft for this many minutes
WX_ALERTS = True               # National Weather Service warnings: pop-up on every screen + phone alerts
WX_ALERT_COUNTIES = {"051067": "Franklin", "051019": "Bedford"}   # NWS county codes (SAME) to watch
WX_ALERT_EVENTS = ["Tornado Warning", "Extreme Wind Warning", "Severe Thunderstorm Warning", "Flash Flood Warning",
                   "Winter Storm Warning", "Blizzard Warning", "Ice Storm Warning", "High Wind Warning"]   # most urgent first
LIGHTNING_ALERT_MI = 10        # weather station: alert when lightning strikes this close (0 = off; needs a Tempest)
FREEZE_ALERT_F = 32            # weather station: alert once a day when it's this cold or headed there (None = off)
WATER_ALERTS = True            # lake water alerts (teal): VDH harmful algae advisories + unusual AEP notices
LOCAL_ADSB_URL = ""            # optional: an ADS-B receiver on the Pi, e.g. "http://localhost/tar1090/data/aircraft.json"
FULL_POND_FT = 795.00          # Smith Mountain Lake normal full pond (AEP)
LEESVILLE_FULL_FT = 613.00     # Leesville Lake normal full pond (AEP)
FLOW_CHECK_MIN = 15            # Project Flow screen: how often to ask USGS and AEP for new numbers
LAKEMAP_MARINAS = ["Indian Point Marina", "Bridgewater Marina"]   # lake map screen: marinas whose gas prices are shown
LAKEMAP_GAS_CHECK_MIN = 30     # lake map: how often to fetch SML+'s marina list (about 1 MB)
LAKEMAP_BOAT_CHECK_MIN = 2     # lake map: how often to fetch the food boats' GPS positions (small)
DAM_LAT, DAM_LON = 37.0414, -79.5356                  # Smith Mountain Dam (net flow marker on the lake map)
USGS_API_KEY = ""              # optional, free from api.waterdata.usgs.gov (put it in local_settings.py)
FIXED_DOCK_FT = 797.00         # chart line: water this high reaches fixed docks
RECORD_LOW_FT, RECORD_LOW_YEAR = 787.60, 1970   # lowest level on record (shown on the chart screen)
CHECK_EVERY_MIN = 10           # the site itself updates about once an hour
SHOW_LAKE_LEVEL_SCREEN = False # big lake level screen (was screen 2); True puts it back in the swipe rotation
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
FLIGHTAWARE_API_KEY = ""       # optional: FlightAware AeroAPI key (Personal plan) for live flight routes; put it in local_settings.py
FLIGHTAWARE_MONTHLY_LIMIT = 900   # stop asking FlightAware after this many lookups in a month (first $5 = 1,000 lookups are free)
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
RAIN_MONTHS_FILE = DATA_DIR / "rain_months.json"
RAIN_NORMALS_FILE = DATA_DIR / "rain_normals.json"
_normals_tried = 0.0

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


def months_back(today, n):
    """The first day of the month n months before today's month."""
    y, m = divmod(today.year * 12 + today.month - 1 - n, 12)
    return date(y, m + 1, 1)


def rain_by_month(start, cutoff):
    """Rain per month ("YYYY-MM": inches) from `start` up to and including `cutoff` (Open-Meteo's archive),
    for the Rain pop-up's 12-month chart. Cached once a day."""
    if cutoff < start:
        return {}
    try:
        cached = json.loads(RAIN_MONTHS_FILE.read_text())
        if cached.get("start") == start.isoformat() and cached.get("through") == cutoff.isoformat():
            return cached["months"]
    except Exception:
        pass
    data = http_json(ARCHIVE_API, {
        "latitude": WEATHER_LAT, "longitude": WEATHER_LON, "daily": "precipitation_sum",
        "precipitation_unit": "inch", "timezone": "America/New_York",
        "start_date": start.isoformat(), "end_date": cutoff.isoformat()})
    months = {}
    for day, v in zip(data["daily"]["time"], data["daily"]["precipitation_sum"]):
        months[day[:7]] = months.get(day[:7], 0.0) + (v or 0)
    RAIN_MONTHS_FILE.write_text(json.dumps({"start": start.isoformat(), "through": cutoff.isoformat(), "months": months}))
    return months


def rain_normals():
    """Average rain for each month (Jan..Dec, inches) over the last 30 full years (in 2026: 1996-2025),
    from Open-Meteo's archive. Fetched once a year, in January, when a new year is finished;
    after a failure, tried again 6 hours later."""
    global _normals_tried
    last = date.today().year - 1
    years = f"{last - 29}-{last}"
    try:
        cached = json.loads(RAIN_NORMALS_FILE.read_text())
        if cached.get("years") == years:
            return cached["months"]
    except Exception:
        cached = None
    if time.time() - _normals_tried < 6 * 3600:
        return cached["months"] if cached else None      # last year's averages until the new ones load
    _normals_tried = time.time()
    data = http_json(ARCHIVE_API, {
        "latitude": WEATHER_LAT, "longitude": WEATHER_LON, "daily": "precipitation_sum",
        "precipitation_unit": "inch", "timezone": "America/New_York",
        "start_date": f"{last - 29}-01-01", "end_date": f"{last}-12-31"})
    tot = [0.0] * 12
    for day, v in zip(data["daily"]["time"], data["daily"]["precipitation_sum"]):
        tot[int(day[5:7]) - 1] += v or 0
    months = [round(t / 30, 2) for t in tot]
    RAIN_NORMALS_FILE.write_text(json.dumps({"years": years, "months": months}))
    return months


def get_weather():
    d = http_json(FORECAST_API, {
        "latitude": WEATHER_LAT, "longitude": WEATHER_LON,
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,dew_point_2m,"
                   "precipitation,weather_code,pressure_msl,wind_speed_10m,wind_direction_10m,"
                   "wind_gusts_10m,shortwave_radiation,uv_index,is_day",
        "minutely_15": "wind_speed_10m",
        "hourly": "temperature_2m,weather_code,pressure_msl,precipitation,precipitation_probability,"
                  "wind_speed_10m,wind_direction_10m,wind_gusts_10m,shortwave_radiation,"
                  "apparent_temperature,relative_humidity_2m,is_day",
        "daily": "temperature_2m_max,temperature_2m_min,sunrise,sunset,daylight_duration,"
                 "precipitation_sum,precipitation_probability_max,weather_code,"
                 "wind_speed_10m_max,wind_direction_10m_dominant,wind_gusts_10m_max,"
                 "uv_index_max,snowfall_sum",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch",
        "timezone": "America/New_York", "past_days": 31, "forecast_days": 7})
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
    # the last 12 months (this month so far included), for the Rain pop-up
    start12 = months_back(today, 11)
    try:
        by_month = dict(rain_by_month(start12, first_day - timedelta(days=1)))
        for i in range(ti + 1):
            if days[i] >= start12:
                k = days[i].isoformat()[:7]
                by_month[k] = by_month.get(k, 0.0) + (D["precipitation_sum"][i] or 0)
        rain_months = [{"m": months_back(today, n).isoformat()[:7],
                        "in": round(by_month.get(months_back(today, n).isoformat()[:7], 0.0), 2)} for n in range(11, -1, -1)]
    except Exception as e:
        print(f"monthly rain archive failed: {e}", flush=True)
        rain_months = []
    try:
        normals = rain_normals()
        if normals and rain_months:
            for rm in rain_months:
                rm["avg"] = normals[int(rm["m"][5:]) - 1]
    except Exception as e:
        print(f"rain averages failed: {e}", flush=True)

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

    # the next 5 days (starting tomorrow), for the forecast cards
    def daily(key, i):
        v = D.get(key)
        return v[i] if v and i < len(v) else None
    days_out = []
    for i in range(ti + 1, min(ti + 6, len(days))):
        g, words = sky(daily("weather_code", i))
        days_out.append({
            "day": days[i].strftime("%a"), "date": days[i].isoformat(), "group": g, "text": words,
            "high": r1(daily("temperature_2m_max", i), 0), "low": r1(daily("temperature_2m_min", i), 0),
            "rain_chance": daily("precipitation_probability_max", i), "rain": r1(daily("precipitation_sum", i), 2),
            "snow": r1(daily("snowfall_sum", i), 1), "gust": r1(daily("wind_gusts_10m_max", i), 0), "uv": r1(daily("uv_index_max", i), 0),
            "sunrise": hour_label(datetime.fromisoformat(daily("sunrise", i))) if daily("sunrise", i) else "",
            "sunset": hour_label(datetime.fromisoformat(daily("sunset", i))) if daily("sunset", i) else "",
            "wind": r1(daily("wind_speed_10m_max", i), 0),
            "wind_dir": compass(daily("wind_direction_10m_dominant", i) or 0)[0]
                        if daily("wind_direction_10m_dominant", i) is not None else ""})

    # hour by hour from this hour to the end of those days, for the tap pop-ups (one list per reading, same order)
    last_day = days[min(ti + 5, len(days) - 1)]
    span = [i for i, h in enumerate(hours) if h >= now.replace(minute=0, second=0, microsecond=0) and h.date() <= last_day]
    def hourly(key, n=0):
        v = H.get(key) or []
        return [r1(v[i], n) if i < len(v) else None for i in span]
    skies = [sky(c) for c in hourly("weather_code")]
    hours_out = {
        "time": [H["time"][i][:13] for i in span], "group": [g for g, _ in skies], "text": [w for _, w in skies],
        "temp": hourly("temperature_2m"), "feels": hourly("apparent_temperature"), "hum": hourly("relative_humidity_2m"),
        "chance": hourly("precipitation_probability"), "rain": hourly("precipitation", 2),
        "wind": hourly("wind_speed_10m"), "gust": hourly("wind_gusts_10m"),
        "dir": [compass(d)[0] if d is not None else "" for d in hourly("wind_direction_10m")], "is_day": hourly("is_day")}

    return {
        "place": WEATHER_PLACE, "updated": now.isoformat(),
        "days": days_out, "hours": hours_out,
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
            "noon": hour_label(sunrise + (sunset - sunrise) / 2),
            "day_hrs": int((sunset - sunrise).total_seconds() // 3600),
            "day_mins": int((sunset - sunrise).total_seconds() % 3600 // 60),
            "night_fraction": (lambda nr: max(0.0, min(1.0, (now - sunset) / (nr - sunset))) if now >= sunset
                               else max(0.0, min(1.0, 1 - (sunrise - now) / (sunrise - (sunset - timedelta(days=1))))))(
                datetime.fromisoformat(D["sunrise"][ti + 1]) if ti + 1 < len(days) else sunrise + timedelta(days=1)),
            "day_fraction": max(0.0, min(1.0, (now - sunrise) / (sunset - sunrise))),
            "left_hrs": int(left.total_seconds() // 3600), "left_mins": int(left.total_seconds() % 3600 // 60),
            "left_to": left_to, "sun_hours": r1(sun_hours, 2), "solar": solar},
        "rain": {
            "today": r1(rain_today, 2), "yesterday": r1(yesterday, 2), "month": r1(month, 2),
            "year": r1(year, 1), "rate": r1(rate, 2), "raining": rate > 0, "months": rain_months},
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
        if ra.get("months") and ra.get("month") is not None:      # this month's bar matches the station's total
            ra["months"][-1]["in"] = ra["month"]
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
    return {"place": WEATHER_PLACE, "updated": None, "is_day": True, "days": [],
            "forecast": {"group": "unknown", "text": "Forecast unavailable", "temp": None, "wind": None, "wind_dir": "",
                         "low": None, "high": None, "low_high_day": "Today", "rain_chance": None,
                         "rain_chance_day": None, "for_time": "--"},
            "temp": {"now": None, "low": None, "low_time": "", "high": None, "high_time": "", "per_hour": None,
                     "per_24h": None, "range_low": None, "range_high": None, "feels": None, "humidity": None, "dew": None},
            "wind": {"now": None, "avg": None, "gust": None, "max_gust": None, "deg": 0, "dir": "", "dir_words": "",
                     "beaufort": ""},
            "solar": {"radiation": 0, "uv": 0, "uv_level": "Low", "sunrise": "", "sunset": "", "noon": "", "day_hrs": 0, "day_mins": 0, "day_fraction": 0, "night_fraction": 0,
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
    "C17": "Boeing C-17 Globemaster III", "C5M": "Lockheed C-5 Galaxy", "C5": "Lockheed C-5 Galaxy",
    "H64": "Boeing AH-64 Apache helicopter", "V22": "Bell Boeing V-22 Osprey", "A10": "Fairchild A-10 Thunderbolt II",
    "F15": "F-15 Eagle", "F18": "F/A-18 Hornet", "F22": "F-22 Raptor", "K35R": "Boeing KC-135",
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


def _with_return_legs(legs):
    """Route lists only record the direction someone saw (DAL2383 = "KATL-KEWR"), but airlines often fly the
    same number back the other way, so add the reverse of each leg too. route_fit picks whichever matches."""
    out = list(legs)
    seen = {((l["from"] or {}).get("icao"), (l["to"] or {}).get("icao")) for l in legs}
    for l in legs:
        key = ((l["to"] or {}).get("icao"), (l["from"] or {}).get("icao"))
        if key not in seen:
            seen.add(key)
            out.append(dict(l, **{"from": l["to"], "to": l["from"]}))
    return out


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


FA_API = "https://aeroapi.flightaware.com/aeroapi/flights/{cs}"
FA_USAGE_FILE = DATA_DIR / "flightaware_usage.json"
_fa_cache = {}      # callsign -> (time, route or None)
_fa_lock = threading.Lock()


def _fa_take_one():
    """Count one FlightAware lookup against this month's limit. False once the limit is used up."""
    month = time.strftime("%Y-%m")
    with _fa_lock:
        try:
            u = json.loads(FA_USAGE_FILE.read_text())
        except Exception:
            u = {}
        if u.get("month") != month:
            u = {"month": month, "calls": 0}
        if u["calls"] >= FLIGHTAWARE_MONTHLY_LIMIT:
            return False
        u["calls"] += 1
        try:
            FA_USAGE_FILE.write_text(json.dumps(u))
        except OSError:
            pass
        return True


def _fa_airport(a):
    if not a:
        return None
    icao = a.get("code_icao") or ""
    ll = _vrs_airport(icao) if icao else None      # FlightAware doesn't send positions; the airport lists have them
    return {"icao": icao, "iata": a.get("code_iata") or "", "name": a.get("name") or "",
            "city": a.get("city") or "", "lat": (ll or {}).get("lat"), "lon": (ll or {}).get("lon")}


def route_flightaware(cs):
    """Live route from FlightAware AeroAPI: the flight with this callsign that's in the air right now.

    Only used when FLIGHTAWARE_API_KEY is set. Each callsign is looked up at most once every couple of
    hours, and there's a monthly cap, so it stays inside the Personal plan's free $5."""
    if not FLIGHTAWARE_API_KEY or not re.match(r"^[A-Z]{3}\d", cs):    # airline flights only
        return None
    hit = _fa_cache.get(cs)
    if hit and time.time() - hit[0] < (7200 if hit[1] else 1800):
        return hit[1]
    if not _fa_take_one():
        return None
    req = urllib.request.Request(FA_API.format(cs=urllib.parse.quote(cs)) + "?max_pages=1",
                                 headers={"User-Agent": USER_AGENT, "x-apikey": FLIGHTAWARE_API_KEY,
                                          "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            res = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        print(f"FlightAware route for {cs}: HTTP {e.code}", flush=True)
        if e.code == 404:
            _fa_cache[cs] = (time.time(), None)
        return None
    flights = [f for f in res.get("flights") or [] if not f.get("cancelled")]
    live = [f for f in flights if f.get("actual_off") and not f.get("actual_on")] or \
           [f for f in flights if "en route" in (f.get("status") or "").lower()]
    route = None
    if live and live[0].get("origin") and live[0].get("destination"):
        f = live[0]
        route = {"from": _fa_airport(f["origin"]), "to": _fa_airport(f["destination"]), "via": [],
                 "airline": "", "live": True}
    _fa_cache[cs] = (time.time(), route)
    return route


def get_route(callsign, lat, lon, trk=None):
    cs = (callsign or "").strip().upper()
    if not cs:
        return None
    try:
        live = route_flightaware(cs)
    except Exception as e:
        print(f"FlightAware route for {cs}: {str(e) or type(e).__name__}", flush=True)
        live = None
    if live:
        return live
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
                        cands += _with_return_legs([r])
                else:
                    answered = True
                    cands += _with_return_legs(res or [])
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
        if cands:   # the databases list this flight number, but not where it's going today
            print(f"route for {cs}: none of {len(cands)} listed legs match the plane's position", flush=True)
            return {"unmatched": True}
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
        # change over 30 days, from the saved level history (the lake charts' starter history traced
        # from lakelevels.org until the Pi's own readings reach back 30 days), else this screen's own
        lv = [p for p in history_load() if abs(p[0] - (now - 30 * 86400)) < 86400]
        if lv:
            tb, smlb = min(lv, key=lambda p: abs(p[0] - (now - 30 * 86400)))
        else:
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


# ----------------------------------------------------------------- lake map ---
# Lake map screen: gas prices at a few marinas and where the hot dog and ice cream boats are, from SML+
# (the same data sml.plus / lakelevels.org show). The boats' trackers report GPS while they're out;
# in the off season the feed keeps their last position with on_water false.
LAKEMAP_FILE = DATA_DIR / "lakemap.json"
_lakemap = {}
BOAT_NAMES = {"Hotdog Boat": ("hotdog", "Bubba Luvin\u2019 Hot Dogs"), "Ice Cream Boat": ("icecream", "The Ice Cream Boat")}


def _lake_time(txt):
    """SML+ times are lake (Eastern) time like '2026-09-09 07:58:33'; return the Pi's local ISO time."""
    t = datetime.strptime(txt, "%Y-%m-%d %H:%M:%S").replace(tzinfo=LAKE_TZ)
    return t.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")


def lakemap_marinas():
    data = json.loads(http(SMLPLUS_LOCATIONS_URL, timeout=60))
    out = []
    for want in LAKEMAP_MARINAS:
        m = next((x for x in data.get("marina") or [] if (x.get("name") or "").strip().lower() == want.lower()), None)
        if not m:
            continue
        prices = []
        for i in (1, 2, 3):
            p, g = m.get(f"gas_price_{i}"), m.get(f"gas_type_{i}")
            try:
                prices.append({"grade": (g or "").strip(), "price": float(str(p).replace("$", "").strip())})
            except (TypeError, ValueError):
                pass
        prices.sort(key=lambda q: q["grade"])
        out.append({"name": m["name"], "lat": m.get("latitude"), "lon": m.get("longitude"), "prices": prices,
                    "updated": m.get("gas_prices_updated"), "hours": m.get("hours_text")})
    if not out:
        raise ValueError("none of the marinas were in the SML+ list")
    return out


def lakemap_boats():
    out = []
    for b in json.loads(http(SMLPLUS_BOATS_URL, timeout=30)):
        key, name = BOAT_NAMES.get(b.get("device_id"), (None, b.get("device_id")))
        try:
            lat, lon = float(b["latitude"]), float(b["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        try:
            seen = _lake_time(b["timestamp"])
        except (KeyError, TypeError, ValueError):
            seen = None
        out.append({"key": key, "name": name, "lat": round(lat, 6), "lon": round(lon, 6), "seen": seen,
                    "on_water": bool(b.get("on_water")), "speed": b.get("speed"), "battery": b.get("battery")})
    return out


def lakemap_loop():
    global _lakemap
    if LAKEMAP_FILE.exists():   # show the last data right away after a reboot
        try:
            _lakemap = json.loads(LAKEMAP_FILE.read_text())
        except Exception:
            pass
    last_gas = 0
    while True:
        new, errs = dict(_lakemap), []
        if time.time() - last_gas >= LAKEMAP_GAS_CHECK_MIN * 60:
            try:
                new["marinas"] = lakemap_marinas()
                new["gas_checked"] = datetime.now().isoformat(timespec="seconds")
                last_gas = time.time()
            except Exception as e:
                errs.append(f"gas prices: {e}")
                last_gas = time.time() - LAKEMAP_GAS_CHECK_MIN * 60 + 300   # try again in 5 minutes
        try:
            new["boats"] = lakemap_boats()
            new["boats_checked"] = datetime.now().isoformat(timespec="seconds")
        except Exception as e:
            errs.append(f"food boats: {e}")
        new["error"] = "; ".join(errs) or None
        with _lock:
            _lakemap = new
        try:
            LAKEMAP_FILE.write_text(json.dumps(new))
        except Exception:
            pass
        if errs:
            print(f"lake map: {new['error']}", flush=True)
        time.sleep(LAKEMAP_BOAT_CHECK_MIN * 60)


# The lake map's base pictures: Smith Mountain Lake's outline and the main roads, drawn by the USGS
# National Map (NHD waterbodies, transportation) for exactly this view and saved here, so the screen
# never waits on USGS's servers (they were timing out). View: centered 37.118, -79.672, Web Mercator
# zoom 13 at 0.6 scale, 1920x1200, the same numbers as LM_LAT / LM_LON / LM_RES in the display page.
LAKEMAP_BASE = {
  "water": (
    "iVBORw0KGgoAAAANSUhEUgAAB4AAAASwCAMAAAAt7qfEAAADAFBMVEUAAAAubqoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAScy+TAAAAAXRSTlMAQObY"
    "ZgAAXZhJREFUeNrt3dmW4jqiaFHp/3/63nFqZyZg9Zblbs6Hqp0RdGFACxk3IQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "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"),
  "roads": (
    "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"),
}

# Michael's cut-out boat pictures (WebP), served at /lakemap/hotdog.webp and /lakemap/icecream.webp
BOAT_ICONS = {
  "hotdog": (
    "UklGRkRTAABXRUJQVlA4WAoAAAAQAAAAHwEAwgAAQUxQSPsiAAABGbRt2wZSs+n/i5P+ENH/CYDXCX6zLaYa5eHQpuGrHgVt2zAu"
    "f9i7ECJiAsirBUUtd+/Ytm3btjdbAPI7zPFe13U7T4OMHqGIUqBnj5Pi9gc5PCaE/Ir/n1BcSoUoSUlLcSkVq2IREzABfJ//X/9d"
    "jqPdcCIGMTMzMzMzM4MijphBzIwSM4iZmZmZmZmLz+f7ve9z3/fufbpc21vTW19p5H5FP/ej6VPNVuGFuwuNXAWr438gcOR+p3K/"
    "p9ruFBOulp5BV6Ng5U+YKi/8tL21WIW5Wo10y1XYWKXjanWko1TpuEJr/oFTjKvQ4ttVyJrK3bMYV2HDrfQ+VXqn4iyccDXTp+Kk"
    "M4yCnatgNVqs/CuWt8KPXIWWtwqNtrdGujVVyJo/YeQqTGer8PTbTRU2nK1C1lQhVzNV+FfM9MHvP5CpgtXRYkd3uPJUwWq0WDFv"
    "FZ3GVZirNYRTWVNExAT8U/+275fzwcUPiEr8AMvlDVlf7vf//dk6vVwhY7fz4XziH/NH+hF8WPmQx/L9fiff2jf2baaXI4ydD+FT"
    "+tK/2i/Htsdf9Be27i4vSF38bL74z+RhlqXZcPShrC43zOJT+Zw/Vrtj6yqdZHfpS/qC193lBMOH8al/bI66Bmq6G9/c5z0Wlxd+"
    "VB+X47E2pulEvmTj+PKCj/oj15Esc4Wu3/3XnZ3LCS99mIZKTUPZHXy938N6+UB9d92VMFdBfA2JywPrO/6eRihphFQsH/wzfgPd"
    "XR7Q9Tu6JTVjUVRl8Y2++7FcDlDf9zeu2khiNjX9OjJcLvi1ICnRUopl/319/V0uB1jGz//t7hfS1lDDfH3z3+G4HKD5Pr6i7ELQ"
    "ZCkaLL4+w9n/kq/gu9lPpjEgSdkvX5Pl7K/j3f8nY1e0SGtalvW2d7s8YCwf8eeyDAhNIzFbj7fbuxygn+P7281MS9q54WvXs7/s"
    "rv3sO6CTpCWTjjt805azv7Wf2cN2mUzbBtVafIMvufasL7uDz6FjJggCSXgacdY/fGIfy26YLcIyoetLflOWsz/9jLRzCVLzS76d"
    "B6Znfdl9eJ9GV50hWulMvaVlPftbfVof/nGSzpUkKTV8AHXWv/hzROmkaCuk477/k+WsbywPedFl1cZ8NWYX3+ydR8/+fLD9MbE5"
    "UpT6egxn/bt8mlakmUSJwH75hvWsb/QhH+cySG0MQiz5zr4ty9mfT3W/I82maYv6Q5997Vnf4n0KVZ10ZuNbEmf7Y7ni4+9QBDXN"
    "3Lo8ruXsL5/Eh3gckQgRdGbJd35bPetrP1mzbU0LndS7/D7Xs77sPtSXNSakk0xm68cWZ/vDx33zMlO1ZYr90TdpOeuLT95iGhJU"
    "EZY88tu/HGDn1cmMUFvXez7eO9sf/cg+HmOuZrOJd+nsf/iEP7TjzG2s0LIeP67lrI9Pks5lLkpiybd9/8sBduMTFPNNJxXTxbvc"
    "7Z3tj17xMXWEIDKJ+Xi4s//h4/uQdlC0nXTD/iW/BctZH69aJykSKnOL1/HAnP3t8ksZk6ZUaTe9wLI62x+9+U4ySRMRMQ3xhzr7"
    "j3ufO54pTSGT1toHWc6moifn+S1QSiYEWfIdXK9nLes4gYxaDO0J1e1lomjnii6+me9n3Z2tZLdsl+74cL/nY9alJ7Dbf4wiSBJa"
    "RCvxysRZavoJ3Fu2SO/+st/6R/iVvMvv9MK7e0XSrYaP8ooOCBpiGjr6y+pptltmMslJqBJE27484iCf9Xv+v65tNqQHX/Ptr96v"
    "nyFP8399lVeNZZv42C/sMilCzIf1u/g2LNtlLlsE+7UkHd2WmVM0I217pluPls+rNz/KhuRD/xqf9eigO5an+6Ef/vpf0Ha/lHYS"
    "qM4Ei6uefYyoViedW7a47H9+/urBhcPDWC9euHRwbj/2kfUwB4eH5w73B+u4cOHw8OK+y0uuR9/1/R/9On7VF9zBGl30zLTuM3Yf"
    "/d97UwxrZsbuC32i470R3S9Hn/Rn/Dvtj7dYPJ1kUjTJpEW9Z/udrQeHh/uDdb/f23fdH1w6vPAff//VP/bP/gX/7z/+8fPX3/v5"
    "z7/+8+//84+fv//8+Ovvv5cLFy5cYKzDqXj06Af+qk/6rXyrd9iZrmnbM87uuMsP/C3f7651OI4ajN1H8WvvBikd+34GWWzOcvgx"
    "SCe0WlsOD8p1L/svfCSXzl+84cJ+L8lwcGF/sB6MNaPDcCp3oUUJRSxJo6NKR/cP+KTwgne4/tt7HY9zq+9xB2No2zNG1s/0xe76"
    "Eb35i8djceVypw+7qeGzuvE45rvuPpk38FjrbpPb3a6JEhLpJOh636v6RT2Dy7LV1si0jjXassWWZIYYNmcRVMyX0OOKS08N3+1r"
    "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"
    "/oY0aMDp3zXex1El6/9ACREux2AAAAAA"),
  "icecream": (
    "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"),
}


MIL_JS = r"""// ---- custom icons for well-known military aircraft (shared by the display and the phone app)
// Each shape is drawn nose up and fits a -20..20 box.  [key, type codes, name pattern]
const MIL_MATCH = [
  ['blackhawk', /^(H60|UH60|HH60|MH60|SH60|S70|S70I)$/i, /black ?hawk|sea ?hawk|pave ?hawk|jayhawk|\b[uhms]h-?60|\bs-?70\b/i],
  ['apache',    /^(H64|AH64)$/i, /apache|\bah-?64/i],
  ['osprey',    /^(V22|CV22|MV22)$/i, /osprey|\b[cmh]?v-22/i],
  ['c130',      /^(C130|C30J|L382|K130)$/i, /hercules|\b[a-z]{0,2}c-130/i],
  ['c5',        /^(C5|C5A|C5B|C5M)$/i, /\bc-5\b|c-5 ?galaxy|lockheed[^,]*galaxy/i],
  ['c17',       /^C17$/i, /globemaster|\bc-17\b/i],
  ['a10',       /^A10$/i, /\ba-10\b|thunderbolt ii|warthog/i],
  ['fighter',   /^(F4|F5|F14|F15|F15E|F16|F18|F18H|F18S|F22|F35|F117|EUFI|RFAL|T38)$/i,
                /\bf(\/a)?-(4|5|14|15|16|18|22|35|117)\b|fighting falcon|hornet|raptor|lightning ii|strike eagle|typhoon|rafale|\bt-38\b/i],
];
const milKind = a => { for (const [k, t, n] of MIL_MATCH) if (t.test(a.type || '') || n.test(a.typeName || '')) return k; return null; };
// right half of an outline (x >= 0, from the nose down the side to the tail); mirrored to make the whole shape
const symPath = pts => 'M' + pts.concat(pts.slice().reverse().filter(p => p[0] !== 0).map(([x, y]) => [-x, y]))
  .map(p => p.join(',')).join(' L') + ' Z';
const milBox = (x1, y1, x2, y2) => `M${x1},${y1} L${x2},${y1} L${x2},${y2} L${x1},${y2} Z`;
const MIL_SHAPES = {   // size: how big it draws next to other aircraft; body: outlines; pods: drawn on top (mirrored); rotors
  blackhawk: {size: 1.1, body: [symPath([[0,-13],[2.2,-12.6],[3.6,-10.5],[4.2,-6],[4.2,3],[3.4,5.6],[1.3,7],[1.1,13.8],[5.8,13.4],[5.8,16.2],[1,16.2],[.8,17.5],[0,17.5]])],
              extra: [milBox(1.3, 12, 2.5, 18.5)], rotors: [[0, -2, 4, 19, 1]]},
  apache:    {size: 1.1, body: [symPath([[0,-15],[1.6,-14.4],[2.3,-11],[2.4,-5],[3.4,-3.5],[3.6,-1.2],[7.5,-1.2],[7.5,-4],[10,-4],[10,3],[7.5,3],[7.5,1.2],[3.6,1.2],[3.4,4],[2.2,6.5],[1,7.6],[.9,15],[4.8,15],[4.8,17.4],[0,17.4]])],
              extra: [milBox(-2.4, 13.5, -1.2, 19)], rotors: [[0, -3, 4, 17.5, 1]]},
  osprey:    {size: 1.15, body: [symPath([[0,-17],[1.6,-16.6],[2.7,-14],[3,-10],[3,-3],[11,-3],[11,-6.5],[14,-6.5],[14,4],[11,4],[11,1.5],[3,1.5],[3,10],[2,11],[5.5,11],[5.5,9.5],[7,9.5],[7,15],[5.5,15],[5.5,13.5],[1.6,13.5],[1.2,14.5],[0,14.5]])],
              rotors: [[12.5, -7, 3, 9, 1], [-12.5, -7, 3, 9, -1]]},
  c130:      {size: 1.2, body: [symPath([[0,-17],[1.8,-16.5],[2.6,-14],[2.8,-11],[2.8,-3.6],[19,-2.6],[19,-.2],[2.8,1.2],[2.8,9],[2,11],[8,12.4],[8,14.4],[1.4,14.4],[1.2,16],[0,16]])],
              pods: [milBox(5.6, -7.2, 7.6, 0), milBox(10.8, -6.8, 12.8, 0), milBox(4.1, -8.3, 9.1, -7.3), milBox(9.3, -7.9, 14.3, -6.9)]},
  c17:       {size: 1.3, body: [symPath([[0,-18],[2,-17.4],[3,-15],[3.3,-11],[3.3,-5],[19,1.8],[19,3.8],[3.3,2.6],[3.3,9],[2.2,13],[8.5,16.4],[8.5,18],[1.2,17.4],[0,18]])],
              pods: [milBox(7, -5.5, 9, 0), milBox(12.5, -3, 14.5, 2.5)]},
  c5:        {size: 1.42, body: [symPath([[0,-19.5],[1.8,-19.1],[3,-17],[3.4,-12],[3.4,-6],[19,3],[19,5],[3.4,2],[3.4,10],[2.4,14],[9,17.6],[9,19.2],[1.4,18.6],[0,19]])],
              pods: [milBox(7, -6.2, 9, -.6), milBox(12.5, -3.2, 14.5, 2.4)]},
  a10:       {size: 1.0, body: [symPath([[0,-16],[1.4,-15],[1.8,-11],[2,-4],[16.5,-3.2],[17,-2.4],[17,.8],[2,1.6],[1.6,13],[6.5,13],[6.5,11.5],[8,11.5],[8,17],[6.5,17],[6.5,15.5],[1.2,15.5],[0,16.5]])],
              pods: ['M2,3.4 Q3.7,2.4 5.4,3.4 L5.4,9 L2,9 Z']},
  fighter:   {size: .95, body: [symPath([[0,-19],[1.2,-14],[2,-8],[2.4,-4],[3,-2],[12.5,5],[12.5,7.5],[3.4,7.5],[3.6,10],[8,14.5],[8,16.5],[2.2,16],[1.6,18],[0,18]])],
              pods: ['M3.6,8.5 L5,8.5 L5.6,13.5 L4.2,13.5 Z']},
};
// a spinning rotor: [x, y, blades, length, direction]
const milRotor = ([x, y, n, len, dir], spin, fill, stroke, sw) =>
  `<g transform="translate(${x},${y})"><g${spin ? ` class="rotor${dir < 0 ? ' rev' : ''}"` : ` transform="rotate(${180 / n})"`}>` +
  Array.from({length: n}, (_, i) => `<path d="M-1.3,0 L1.3,0 L1,-${len} L-1,-${len} Z" transform="rotate(${i * 360 / n})" fill="${fill}" stroke="${stroke}" stroke-width="${sw}"/>`).join('') +
  `<circle r="1.9" fill="${fill}" stroke="${stroke}" stroke-width="${sw}"/></g></g>`;
// fit: same size for every type with thin outlines (for the alert pop-up, where the icon fills its circle)
const milSvg = (k, col, spin, stroke, bladeFill, fit) => {
  const s = MIL_SHAPES[k], w = fit ? .6 : 1.2 / s.size, sw = `stroke="${stroke}" stroke-width="${w.toFixed(2)}" stroke-linejoin="round"`;
  return `<g transform="scale(${fit ? 1.12 : s.size})">` +
    s.body.map(d => `<path d="${d}" fill="${col}" ${sw}/>`).join('') +
    (s.pods || []).map(d => `<path d="${d}" fill="${col}" ${sw}/><path d="${d}" fill="${col}" ${sw} transform="scale(-1,1)"/>`).join('') +
    (s.extra || []).map(d => `<path d="${d}" fill="${col}" ${sw}/>`).join('') +
    (s.rotors || []).map(r => milRotor(r, spin, bladeFill, stroke, fit ? .6 : 1)).join('') + '</g>';
};
"""


WX_JS = r"""// ---- weather warning icons and text (shared by the display and the phone app)
const WX_ICON = {
  tornado: c => `<svg viewBox="-24 -24 48 48" fill="none" stroke="${c}" stroke-width="3.2" stroke-linecap="round"><path d="M-19,-15 H19"/><path d="M-15,-8 H14"/><path d="M-10,-1 H10"/><path d="M-6,6 H6"/><path d="M-2,13 H3"/><path d="M1,19 H2"/></svg>`,
  storm: c => `<svg viewBox="-24 -24 48 48"><path d="M-14,4 a9,9 0 0 1 1,-17 a12,12 0 0 1 23,2 a8,8 0 0 1 3,15 Z" fill="${c}"/><path d="M1,2 L-7,14 L-1,14 L-5,23 L7,9 L1,9 L5,2 Z" fill="#ffd400" stroke="#c8102e" stroke-width="1.2"/></svg>`,
  lightning: c => `<svg viewBox="-24 -24 48 48"><path d="M5,-22 L-12,3 L-2,3 L-7,22 L13,-5 L3,-5 L9,-22 Z" fill="#ffd400" stroke="${c}" stroke-width="2" stroke-linejoin="round"/></svg>`,
  flood: c => `<svg viewBox="-24 -24 48 48" fill="none" stroke="${c}" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M-12,-2 L0,-14 L12,-2"/><path d="M-9,-5 V4 H9 V-5"/><path d="M-21,10 q5,-4 10,0 t10,0 t10,0 t10,0"/><path d="M-21,18 q5,-4 10,0 t10,0 t10,0 t10,0"/></svg>`,
  snow: c => `<svg viewBox="-24 -24 48 48" stroke="${c}" stroke-width="3" stroke-linecap="round" fill="none">${[0, 60, 120, 180, 240, 300].map(r => `<g transform="rotate(${r})"><path d="M0,0 V-20"/><path d="M-6,-16 L0,-11 L6,-16"/></g>`).join('')}</svg>`,
  ice: c => `<svg viewBox="-24 -24 48 48" fill="${c}"><rect x="-21" y="-20" width="42" height="6" rx="3"/><path d="M-16,-14 L-12,10 L-8,-14 Z M-4,-14 L0,18 L4,-14 Z M8,-14 L12,6 L16,-14 Z"/></svg>`,
  wind: c => `<svg viewBox="-24 -24 48 48" fill="none" stroke="${c}" stroke-width="3.2" stroke-linecap="round"><path d="M-20,-8 H8 a6,6 0 1 0 -6,-6"/><path d="M-20,1 H16 a6,6 0 1 1 -6,6"/><path d="M-20,10 H0"/></svg>`,
  freeze: c => `<svg viewBox="-24 -24 48 48" fill="none" stroke="${c}" stroke-width="3" stroke-linecap="round"><path d="M-4,8 V-16 a5,5 0 0 1 10,0 V8"/><circle cx="1" cy="14" r="8"/><path d="M12,-14 h8 M12,-6 h6 M12,2 h8"/></svg>`,
  algae: c => `<svg viewBox="0 0 48 48"><path d="M24 4 C24 4 9 21 9 31 a15 15 0 0 0 30 0 C39 21 24 4 24 4Z" fill="none" stroke="${c}" stroke-width="3.2"/>` +
    `<circle cx="19" cy="30" r="3" fill="${c}"/><circle cx="28" cy="35" r="2.4" fill="${c}"/><circle cx="29" cy="26" r="2" fill="${c}"/><circle cx="21" cy="39" r="1.8" fill="${c}"/></svg>`,
  aep: c => `<svg viewBox="0 0 48 48" fill="none" stroke="${c}" stroke-width="3.2" stroke-linejoin="round"><path d="M6 12 H42 L36 40 H12 Z"/>` +
    `<path d="M4 44 q5 -4 10 0 t10 0 t10 0 t10 0" stroke-width="3"/><path d="M24 18 v14 M18 26 l6 6 6-6" stroke-width="3"/></svg>`};
const wxIcon = (a, c) => (WX_ICON[a.kind] || WX_ICON.storm)(c || (a.source === 'aep' ? '#5fe0e8' : '#fff'));
// lake water alerts (algae advisories, AEP notices) are teal; weather warnings red
const wxGrp = a => a.group !== 'water' ? 'wx' : a.source === 'aep' ? 'aep' : 'water';
const wxSrc = (a, short) => ({nws: 'NATIONAL WEATHER SERVICE', station: 'WEATHER STATION',
  vdh: short ? 'VA DEPT. OF HEALTH' : 'VIRGINIA DEPT. OF HEALTH \u00B7 WATER QUALITY', aep: short ? 'AEP NOTICE' : 'AEP \u00B7 SMITH MOUNTAIN PROJECT NOTICE'})[a.source] || 'ALERT';
const wxIssued = a => a.group === 'water' && a.source === 'vdh' ? 'Sampled ' + wxDay(a.sampled) + ' by ' :
  a.sent ? 'Issued ' + wxTime(a.sent).replace(/<\/?i>/g, '') + ' by ' : '';
const wxDay = t => new Date(t * 1000).toLocaleDateString([], {month: 'short', day: 'numeric'});
function wqMini(a, w, h) {   // a crop of the lake map (the same picture as the lake map screen) around the sample spot
  if (a.lat == null || a.lon == null) return '';
  const R = 156543.03392 / 2 ** 13 / 0.6, mx = (la, lo) => [lo * 20037508.34 / 180, Math.log(Math.tan((90 + la) * Math.PI / 360)) * 6378137];
  const [cx, cy] = mx(37.118, -79.672), [px, py] = mx(a.lat, a.lon), x = 960 + (px - cx) / R, y = 600 - (py - cy) / R;
  if (x < 0 || x > 1920 || y < 0 || y > 1200) return '';
  const k = w / 640;          // shows a third of the lake map's width
  return `<div class="wqmini" style="width:${w}px;height:${h}px;background-image:url(/lakemap/water.png);background-size:${1920 * k}px ${1200 * k}px;` +
    `background-position:${w / 2 - x * k}px ${h / 2 - y * k}px"><b></b><span>${esc((a.place || '').toUpperCase())}</span></div>`;
}

const wxTime = t => { const d = new Date(t * 1000), n = new Date();
  const tm = d.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'}).replace(/\s?([AP]M)/, '<i> $1</i>');
  if (d.toDateString() === n.toDateString()) return tm;
  const tmr = new Date(n.getTime() + 86400e3);
  return (d.toDateString() === tmr.toDateString() ? 'Tmrw ' : d.toLocaleDateString([], {weekday: 'short'}) + ' ') + tm; };
const wxLeft = t => { const m = Math.max(0, Math.round((t * 1000 - Date.now()) / 60000));
  return m < 60 ? `${m}<i> min</i>` : m < 600 ? `${Math.floor(m / 60)}<i> h</i> ${m % 60}<i> min</i>`
    : m < 2880 ? `${Math.round(m / 60)}<i> hours</i>` : `${Math.round(m / 1440)}<i> days</i>`; };
const wxWhere = a => a.here === true ? ` \u00B7 includes ${esc(wxLabel)}` : a.here === false ? ` \u00B7 ${esc(wxLabel)} is outside the warned area` : '';
function wxParas(a) {   // NWS text: 'HAZARD...Tornado.' paragraphs become headings
  const paras = String(a.text || '').replace(/\n\s*\*\s+/g, '\n\n').split(/\n\s*\n/)
    .map(t => t.replace(/\.\.\.\s*\n(?=\S)/g, '... ').replace(/\.\.\.\n/g, ', ').replace(/\s+/g, ' ').replace(/^\*\s*/, '').trim()).filter(Boolean).map(t => {
    const m = t.match(/^([A-Z][A-Za-z ]{2,40})\.\.\.\s*(.*)$/);
    return m ? `<div class="sec"><h4>${esc(m[1].toUpperCase())}</h4><p>${esc(m[2])}</p></div>` : `<p>${esc(t)}</p>`; }).join('');
  return paras + (a.instruction ? `<div class="sec"><h4>WHAT TO DO</h4><p>${esc(a.instruction.replace(/\s+/g, ' '))}</p></div>` : '');
}
"""


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Smith Mountain Lake</title>

<style>
  :root { --bg:#0b1d2e; --card:#12304a; --text:#f2f6fa; --muted:#9db3c7;
          --up:#5cd18a; --down:#ff8a65; --flat:#ffd166; --accent:#3d8bd9; }
  * { box-sizing:border-box; margin:0; padding:0; }
  html,body { height:100%; background:var(--bg); color:var(--text);
              font-family:"Helvetica Neue",Arial,sans-serif; overflow:hidden;
              -webkit-user-select:none; user-select:none; touch-action:none;
              -webkit-touch-callout:none; -webkit-text-size-adjust:100%; }
  button { font:inherit; border:none; cursor:pointer; -webkit-tap-highlight-color:transparent; }
  html:not(.mouse), html:not(.mouse) * { cursor:none !important; }   /* the arrow only shows for a real mouse (see "mouse") */
  html.mouse { cursor:default; }
  .bx-tap, .lm-boat, #alert-pop, #wx-pop, #wq-pop, #wx-chip, #wq-chip { cursor:pointer; }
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

  /* ---- lake map screen: fixed 1920x1200 stage, scaled to fit the display ---- */
  #s-lakemap { padding:0; background:#0b1d2e; overflow:hidden; }
  #lm-stage { position:absolute; left:50%; top:50%; width:1920px; height:1200px; transform-origin:0 0; overflow:hidden; }
  #lm-stage > img.lm-layer { position:absolute; left:0; top:0; width:1920px; height:1200px; }
  #lm-roads { opacity:.35; filter:grayscale(1) brightness(2); }
  #lm-lines { position:absolute; left:0; top:0; width:1920px; height:1200px; overflow:visible; pointer-events:none; }
  #lm-lines line { stroke:#fff; stroke-width:2.5; opacity:.85; }
  .lm-pin { position:absolute; width:20px; height:20px; margin:-10px 0 0 -10px; border-radius:50%; background:#ffb020; border:3px solid #fff; box-shadow:0 0 0 2px rgba(0,0,0,.4); }
  .lm-bpin { position:absolute; width:16px; height:16px; margin:-8px 0 0 -8px; border-radius:50%; background:#fff; border:3px solid #e2455a; }
  .lm-bpin.on { background:#5cd18a; }
  .lm-card { position:absolute; left:0; top:0; min-width:300px; background:rgba(22,52,80,.95); border-radius:16px; padding:14px 18px; box-shadow:0 6px 24px rgba(0,0,0,.45); }
  .lm-hd { display:flex; gap:12px; align-items:center; margin-bottom:8px; }
  .lm-ic { font-size:34px; width:52px; height:52px; border-radius:12px; display:flex; align-items:center; justify-content:center; flex:none; background:#ffb020; color:#1a1200; }
  .lm-ic svg { width:1em; height:1em; }
  .lm-nm { font-size:25px; font-weight:700; white-space:nowrap; }
  .lm-sb { font-size:17px; color:var(--muted); white-space:nowrap; }
  .lm-pr { display:flex; justify-content:space-between; align-items:baseline; gap:16px; font-size:20px; color:var(--muted); padding:3px 0; white-space:nowrap; }
  .lm-pr b { font-size:34px; color:var(--text); font-variant-numeric:tabular-nums; }
  .lm-dam .v { font-size:54px; font-weight:800; line-height:1; white-space:nowrap; font-variant-numeric:tabular-nums; }
  .lm-dam .v small { font-size:24px; font-weight:600; margin-left:6px; }
  .lm-boat { position:absolute; filter:drop-shadow(0 4px 10px rgba(0,0,0,.6)); }
  .lm-boat img { width:100%; display:block; }
  .lm-bl { position:absolute; left:50%; transform:translateX(-50%); bottom:-34px; background:rgba(22,52,80,.95); padding:4px 12px; border-radius:999px; font-size:19px; font-weight:700; white-space:nowrap; }
  #lm-pop { position:absolute; display:none; background:rgba(22,52,80,.97); border-radius:16px; padding:16px 20px; min-width:350px; box-shadow:0 6px 24px rgba(0,0,0,.5); border:2px solid #e2455a; }
  #lm-pop.on { border-color:#5cd18a; }
  #lm-pop .st { font-size:18px; color:#ff8a65; margin:2px 0 10px; } #lm-pop.on .st { color:#5cd18a; }
  .lm-kv { display:flex; justify-content:space-between; gap:14px; font-size:18px; color:var(--muted); padding:4px 0; white-space:nowrap; }
  .lm-kv b { color:var(--text); font-size:20px; font-variant-numeric:tabular-nums; }
  #lm-title { position:absolute; right:40px; top:30px; background:rgba(22,52,80,.95); border-radius:18px; padding:18px 28px; }
  #lm-title h1 { font-size:40px; letter-spacing:.14em; text-transform:uppercase; font-weight:700; white-space:nowrap; }
  .lm-home { position:absolute; width:18px; height:18px; margin:-9px 0 0 -9px; border-radius:50%; background:#e23b3b; border:3px solid #fff; }
  .lm-homel { position:absolute; font-weight:800; font-size:22px; color:#fff; text-shadow:0 0 4px #000,0 0 8px #000; }
  #lm-legend { position:absolute; left:40px; bottom:40px; background:rgba(22,52,80,.95); border-radius:14px; padding:12px 18px; font-size:18px; color:var(--muted); display:flex; gap:22px; align-items:center; }
  #lm-legend > span { display:flex; align-items:center; gap:8px; white-space:nowrap; }
  #lm-legend .lm-ic { width:30px; height:30px; font-size:20px; border-radius:8px; }
  #lm-attr { position:absolute; right:30px; bottom:14px; font-size:15px; color:var(--muted); }
  #lm-err { position:absolute; right:30px; top:30px; font-size:17px; color:#ffd166; background:rgba(22,52,80,.95); border-radius:10px; padding:6px 12px; display:none; }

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
  /* level in context: the bar keeps its height, the rows share whatever is left (fonts differ between the Pi and an iPad) */
  .lc-lvl > * { flex:0 0 auto; }
  .lc-lvl .row { flex:1 1 auto; align-items:center; padding:.3vh 0; }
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
  /* ---- weather screen (screen 1): now + tiles + 5-day forecast ---- */
  #s-weather { padding:2vh 2.8vw 6vh; display:none; background:#000; }
  #s-weather.show { display:grid; }
  #s-weather { grid-template-columns:52fr 48fr; grid-template-rows:auto minmax(0,1fr) 32vh; gap:1.6vh 1.2vw;
               align-items:stretch; justify-items:stretch; }
  .blue { color:#4ea4ff !important; } .red { color:#ff6f6f !important; } .orange { color:#ffb24a !important; }
  .wx-top { grid-column:1/3; display:flex; justify-content:space-between; align-items:center; }
  .wx-clock { font-size:3.4vh; white-space:nowrap; } .wx-clock b { font-weight:700; } .wx-clock span { color:#8fa8c8; margin-left:.8vw; }
  .wx-pills { display:flex; gap:1vw; align-items:center; }
  .wx-pill { display:inline-flex; align-items:center; border:.2vh solid #2c5a8a; background:#0a1a2c; border-radius:.8vh;
             padding:.5vh 1vw; font-size:2.3vh; color:#fff; white-space:nowrap; }
  .dot { display:inline-block; width:1.3vh; height:1.3vh; border-radius:50%; margin-right:.6vw; }
  .dot.ok { background:#3fd46b; box-shadow:0 0 .8vh #3fd46b; } .dot.warn { background:#ffb24a; } .dot.info { background:#7fb2e5; }
  .wx-now { border:.25vh solid #7fb2e5; border-radius:1vh; padding:2vh 1.8vw; display:flex; flex-direction:column;
            justify-content:space-between; min-width:0; min-height:0; position:relative; }
  .wx-hero { display:flex; align-items:center; gap:1.4vw; min-width:0; }
  .wx-hero svg { width:17vh; height:17vh; flex:none; }
  #t-now { font-size:19vh; font-weight:300; color:#6bf08f; line-height:.9; letter-spacing:-.02em; white-space:nowrap; }
  #t-now .deg { font-size:.5em; vertical-align:.75em; margin-left:.02em; }
  .wx-cond { font-size:3.2vh; color:#fff; line-height:1.3; flex:none; width:14vw; } .wx-cond div { font-size:2.6vh; color:#d6e6ff; margin-top:.8vh; }
  .wx-lh { display:flex; align-items:center; gap:1vw; font-size:3vh; font-weight:700; }
  .wx-lh small { display:block; font-size:1.9vh; font-weight:400; color:#d6e6ff; text-align:center; }
  .wx-lh .bar { flex:1; position:relative; height:1.2vh; border-radius:.6vh; background:linear-gradient(90deg,#4ea4ff,#7ee0c0,#ffd23a,#ff8a5a); }
  .wx-lh .bar i { position:absolute; top:50%; width:1.6vh; height:1.6vh; border-radius:50%; background:#fff; border:.25vh solid #333;
                  transform:translate(-50%,-50%); }
  #t-hr { font-size:2.3vh; font-weight:400; color:#d6e6ff; width:9vw; text-align:right; white-space:nowrap; }
  .wx-four { display:grid; grid-template-columns:repeat(4,1fr); text-align:center; border-top:.2vh solid #1f4466; padding-top:1.6vh; }
  .wx-moon { display:flex; align-items:center; border-top:.2vh solid #1f4466; padding-top:1.4vh; color:#d6e6ff; white-space:nowrap; }
  .wx-moon .cur { font-size:2.6vh; margin-right:1.2vw; } .wx-moon .cur b { color:#fff; } .wx-moon .cur .e { font-size:4vh; vertical-align:middle; }
  .wx-moon .cur small { display:block; font-size:1.9vh; color:#8fa8c8; margin-left:4.8vh; }
  .wx-moon .mi { display:inline-block; vertical-align:middle; }
  .wx-moon .cur .mi { width:4.6vh; height:4.6vh; } .wx-moon .nx .mi { width:3.4vh; height:3.4vh; }
  .wx-moon .nx { flex:1; text-align:center; border-left:.2vh solid #1f4466; }
  .wx-moon .nx .e { font-size:3vh; } .wx-moon .nx .n { font-size:1.7vh; color:#8fa8c8; } .wx-moon .nx .d { font-size:2.3vh; color:#fff; }
  .wx-four .l { font-size:2.3vh; color:#8fa8c8; } .wx-four .v { font-size:4.4vh; color:#fff; margin-top:.3vh; white-space:nowrap; }
  #t-lake { color:#7fb2e5; } #t-lake.stale { color:#5f7f9c; } #t-lakec { font-size:1.8vh; color:#8fa8c8; white-space:nowrap; }
  .uvbadge { display:inline-block; font-size:2.2vh; font-weight:700; color:#000; padding:0 .5vw; border-radius:.5vh;
             vertical-align:middle; margin-left:.4vw; }
  .wx-tiles { min-height:0; display:grid; grid-template-columns:1fr 1fr; grid-template-rows:minmax(0,3fr) minmax(0,2fr); gap:1.4vh .9vw; }
  .wx-tile { min-height:0; min-width:0; overflow:hidden; border:.25vh solid #2c4f74; border-radius:1vh; padding:1.4vh 1vw;
             display:flex; flex-direction:column; justify-content:space-between; }
  .wx-tile h4 { font-size:2.2vh; color:#8fa8c8; letter-spacing:.12em; text-transform:uppercase; font-weight:700; }
  .wx-tile .v { font-size:5.4vh; color:#fff; white-space:nowrap; } .wx-tile .v small { font-size:2.6vh; color:#d6e6ff; margin-left:.3vw; }
  .wx-tile .s { font-size:2.3vh; color:#d6e6ff; line-height:1.45; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .wx-wind { position:relative; } .wx-wind h4 { position:absolute; top:1.4vh; left:1vw; }
  .wx-wind .wrap { position:absolute; inset:.6vh 0; }
  .wx-wind .corner { position:absolute; bottom:1vh; font-size:2.1vh; color:#8fa8c8; line-height:1.1; }
  .wx-wind .corner b { display:block; font-size:3.4vh; font-weight:400; color:#fff; }
  #wind-svg { width:100%; height:100%; display:block; }
  .lightning { color:#ffd23a; }
  .wx-sun { background:linear-gradient(180deg,#0b0f1c,#141a2c 70%,#1b1a24); border-color:#3a3550; }
  .wx-sun .head { display:flex; justify-content:space-between; align-items:center; }
  .wx-sun .tag { background:#3a2a10; color:#ffcf5a; border-radius:2vh; padding:.3vh .8vw; font-size:2.1vh; font-weight:700; white-space:nowrap; }
  .wx-sun .tag.night { background:#1c2440; color:#b9c8ff; }
  .srow { display:flex; justify-content:space-between; align-items:flex-end; font-size:2.7vh; font-weight:700; color:#fff; white-space:nowrap; }
  .srow em { font-style:normal; font-size:2vh; font-weight:400; margin-left:.3vw; }
  .srow small { display:block; font-size:1.9vh; font-weight:400; color:#8fa8c8; }
  .srow .mid { text-align:center; color:#d6e6ff; font-size:2.2vh; font-weight:400; }
  #sun-svg { width:100%; height:100%; display:block; }
  .wx-fc { grid-column:1/3; display:grid; grid-template-columns:repeat(5,1fr); gap:.9vw; min-height:0; }
  .wx-day { border:.25vh solid #2c4f74; border-radius:1vh; background:#06111e; display:flex; flex-direction:column;
            align-items:center; justify-content:space-between; padding:1.4vh .6vw 1.6vh; min-width:0; }
  .wx-day .d { font-size:3vh; font-weight:700; color:#fff; } .wx-day svg { width:10vh; height:10vh; }
  .wx-day .t { font-size:4.4vh; white-space:nowrap; }
  .wx-day .r { font-size:2.4vh; color:#d6e6ff; display:flex; gap:1.2vw; white-space:nowrap; }
  .wx-fcnone { grid-column:1/-1; display:flex; align-items:center; justify-content:center; font-size:2.6vh; color:#8fa8c8;
               border:.25vh solid #2c4f74; border-radius:1vh; }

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
  #t-svg .ring { fill:none; stroke:#7fd4ff; stroke-opacity:.45; stroke-width:.167vh; }
  #t-svg .ringlbl { fill:#9fdcff; font-size:1.9vh; }
  #t-svg .tick { fill:#cfe9ff; font-size:2.2vh; font-weight:700; }
  #t-svg .ac { cursor:pointer; }
  #t-svg .lbl1 { fill:#fff; font-size:2.3vh; font-weight:700; }
  #t-svg .lbl2 { font-size:2vh; font-weight:600; }
  #t-svg .apt { fill:#8fe3ff; font-size:1.9vh; font-weight:700; }
  #t-svg .home { fill:#ff3b30; stroke:#fff; stroke-width:.25vh; }
  #t-svg .homelbl { fill:#fff; font-size:2.4vh; font-weight:800; }
  #t-svg .sel-ring { fill:none; stroke:#fff; stroke-width:.25vh; animation:selpulse 1.4s infinite; }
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
  #t-alert .tap { margin-left:1.2vw; padding:.2vh .6vw; border:.15vh solid currentColor; border-radius:.6vh; font-size:1.7vh; letter-spacing:.05em; opacity:.85; }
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
  .dtitle { display:flex; align-items:center; gap:.8vw; flex-wrap:wrap; }
  .dtitle b { font-size:4.6vh; line-height:1; }
  .dtitle .reg { font-size:2vh; padding:.2vh .6vw; border:.15vh solid #56708a; border-radius:.5vh; color:#cfe0f0; }
  .dsub { font-size:2.1vh; color:#9fb3c8; margin-top:.3vh; }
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
  /* iPad: draw the radar map at the Pi's size and shrink it, so it covers the same area with the same labels */
  .tablet #radar-map .layer { inset:auto; left:0; top:0; width:1920px; height:1200px; transform-origin:0 0; transform:scale(var(--fit,1)); }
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
  .mmoon b { display:flex; align-items:center; gap:.8vw; } .mmoon b .mi { width:3.6vh; height:3.6vh; }
  .mmoon b small { color:var(--muted); font-size:2.4vh; font-weight:600; } #m-moonrs { white-space:nowrap; font-size:2.9vh; }
  #m-moonup.up { color:#ffe9a6; } #m-moonup.down { color:var(--muted); }
  .mraw { margin-top:auto; padding-top:1vh; font-family:'DejaVu Sans Mono',monospace; font-size:1.75vh; color:var(--muted); line-height:1.45; }
  .tafrow { display:grid; grid-template-columns:9vh 1fr; gap:1.2vw; align-items:center; padding:1.05vh 0; border-bottom:.15vh solid #22405f; }
  .tafrow:last-child { border-bottom:0; }
  .tafrow .chip { border-radius:1vh; font-weight:800; font-size:2.2vh; height:6.2vh; display:flex; align-items:center; justify-content:center; }
  .tafrow .tt { font-size:2.9vh; font-weight:700; } .tafrow .tt em { font-style:normal; font-size:2vh; color:#ffb347; margin-left:.8vw; font-weight:700; }
  .tafrow .td { font-size:2.15vh; color:var(--muted); margin-top:.3vh; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .tnone { color:var(--muted); font-size:2.6vh; padding:2vh 0; }
  /* ---- exit to desktop: press and hold anywhere for 3 seconds; a ring fills under the finger ---- */
  /* Barometer / Rain / Humidity / Dew point tap pop-ups */
  .bx-tap { position:relative; }
  .bx-i { position:absolute; top:1.2vh; right:.9vw; width:3.6vh; height:3.6vh; border-radius:50%; border:.25vh solid #5f86b0; color:#9cc4ec;
          font:italic 700 2.4vh Georgia,serif; display:flex; align-items:center; justify-content:center; }
  .wx-four .bx-i { position:static; display:inline-flex; width:2.7vh; height:2.7vh; font-size:1.8vh; margin-left:.35vw; vertical-align:.15vh; line-height:1; }
  #bx-back { position:fixed; inset:0; background:rgba(0,0,0,.62); z-index:70; display:none; align-items:center; justify-content:center; }
  #bx-back.show { display:flex; }
  #bx-pop { width:80vw; max-height:92vh; overflow:hidden; background:#0d1b2c; border:.3vh solid #3d6a96; border-radius:2vh; padding:3vh 2.6vw 2vh;
            position:relative; box-shadow:0 1vh 5vh rgba(0,0,0,.6); color:#d6e6ff; font-size:2.5vh; line-height:1.4; }
  #bx-pop .bx-x { position:absolute; right:1.4vw; top:2vh; width:5.4vh; height:5.4vh; border-radius:50%; background:#1d3450; color:#fff;
                  font-size:3.6vh; display:flex; align-items:center; justify-content:center; }
  #bx-pop h3 { font-size:2.4vh; color:#8fa8c8; letter-spacing:.12em; text-transform:uppercase; font-weight:700; margin:0 0 .6vh; }
  #bx-pop .bx-foot { text-align:center; color:#5f7f9c; font-size:1.9vh; margin-top:1.4vh; }
  .bx-top { display:flex; align-items:baseline; gap:1vw; } .bx-big { font-size:7vh; color:#fff; line-height:1.05; } .bx-u { font-size:2.8vh; }
  .bx-tw { font-size:4vh; font-weight:700; }
  .bx-h { font-size:2vh; color:#8fa8c8; letter-spacing:.1em; text-transform:uppercase; font-weight:700; margin-bottom:.3vh; }
  .bx-sec { margin-top:1.6vh; }
  .bx-exp { background:#14283e; border-left:.6vh solid #ffb43a; border-radius:1vh; padding:1.4vh 1.2vw; font-size:3vh; color:#fff; line-height:1.3; }
  .bx-row { display:flex; gap:2.4vw; align-items:flex-start; } .bx-left { flex:none; } .bx-right { flex:1; min-width:0; }
  .bx-dial { width:52vh; height:52vh; display:block; } .bx-chart { width:100%; height:46vh; display:block; }
  .bx-two { display:grid; grid-template-columns:1fr 1fr; gap:2.4vw; }
  /* hour-by-hour pop-ups (current temperature, forecast days) */
  #bx-pop.wide { width:93vw; padding-left:2vw; padding-right:2vw; display:flex; flex-direction:column; }
  .wide #bx-body { min-height:0; display:flex; flex-direction:column; } .wide #bx-body > * { flex:none; } .wide #bx-body > .hr-chart { flex:0 1 auto; min-height:0; }   /* a long story squeezes the chart */
  .hr-top { display:flex; align-items:center; gap:1.4vw; } .hr-top > svg { width:13vh; height:13vh; flex:none; }
  .hr-t { font-size:8vh; color:#fff; line-height:1; white-space:nowrap; } .hr-t small { display:block; font-size:2.8vh; color:#d6e6ff; margin-top:.8vh; }
  .hr-t .hi { color:#ff8a5a; } .hr-t .lo { color:#7fb2e5; }
  .hr-stats { flex:1; display:grid; grid-template-columns:repeat(4,auto); justify-content:space-evenly; gap:.6vh 1.4vw; line-height:1.3; margin-right:4vw; }
  .hr-stats small { display:block; font-size:2vh; color:#8fa8c8; } .hr-stats b { font-size:2.8vh; font-weight:600; color:#fff; white-space:nowrap; }
  .hr-say { font-size:2.7vh; } .hr-chart { width:100%; height:auto; display:block; margin-top:1.6vh; }
  .bx-note { margin-top:1.4vh; color:#8fa8c8; font-size:2.1vh; } .bx-note b { color:#fff; } .bx-l { font-size:2.5vh; } .bx-rt { text-align:right; } .bx-c { text-align:center; }
  #exithold { position:fixed; width:16vh; height:16vh; margin:-8vh 0 0 -8vh; z-index:9999; pointer-events:none;
              display:none; border-radius:50%; background:rgba(10,25,40,.55); }
  #exithold.on { display:block; }
  #exithold svg { width:100%; height:100%; transform:rotate(-90deg); }
  #exithold .ring-bg { fill:none; stroke:#2d4f6e; stroke-width:4; }
  #exithold .ring { fill:none; stroke:#ff8a65; stroke-width:4.5; stroke-linecap:round; stroke-dasharray:132; stroke-dashoffset:132; }
  #exithold .glyph { fill:none; stroke:#cfe0f0; stroke-width:2.6; stroke-linecap:round; stroke-linejoin:round;
                     transform:rotate(90deg); transform-origin:24px 24px; }
  #exithold .lbl { position:absolute; left:50%; top:100%; transform:translateX(-50%); margin-top:1vh; white-space:nowrap;
                   font-size:2.2vh; font-weight:700; color:#fff; text-shadow:0 0 .6vh #000; }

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
  #ap-title.long { font-size:1.9vh; letter-spacing:.04em; }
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
  /* aircraft pop-up colors: helicopters yellow, military olive drab (weather warnings stay red) */
  #alert-pop.heli { background:#ffd400; color:#111; border-color:#111; }
  #alert-pop.heli #ap-x { border-color:rgba(0,0,0,.7); background:rgba(0,0,0,.08); }
  #alert-pop.heli .ap-dir { border-color:rgba(0,0,0,.35); }
  #alert-pop.mil { background:#4b5320; border-color:#e8e2c4; }
  #alert-pop.heli.show { animation:appulse-y 1.6s infinite; } #alert-pop.mil.show { animation:appulse-o 1.6s infinite; }
  @keyframes appulse-y { 0%,100% { box-shadow:0 1vh 4vh rgba(0,0,0,.6), 0 0 0 0 rgba(255,212,0,.7); }
                         50% { box-shadow:0 1vh 4vh rgba(0,0,0,.6), 0 0 0 1.6vh rgba(255,212,0,0); } }
  @keyframes appulse-o { 0%,100% { box-shadow:0 1vh 4vh rgba(0,0,0,.6), 0 0 0 0 rgba(140,150,70,.8); }
                         50% { box-shadow:0 1vh 4vh rgba(0,0,0,.6), 0 0 0 1.6vh rgba(140,150,70,0); } }
  /* weather warning pop-up (NWS, lightning, freeze): stays until tapped or closed */
  :is(#wx-pop, #wq-pop) { position:fixed; left:50%; top:2vh; transform:translate(-50%,-160%); z-index:62; width:93vw; padding:1.4vh 1.6vw;
    background:#c8102e; color:#fff; border:.35vh solid #fff; border-radius:1.6vh; box-shadow:0 1vh 4vh rgba(0,0,0,.6); transition:transform .35s; }
  :is(#wx-pop, #wq-pop).show { transform:translate(-50%,0); animation:appulse 1.6s infinite; }
  :is(#wx-pop, #wq-pop) .row { display:flex; align-items:center; gap:1.8vw; }
  :is(#wx-pop, #wq-pop) .ic { width:10vh; height:10vh; flex:none; } :is(#wx-pop, #wq-pop) .ic svg { width:100%; height:100%; }
  :is(#wx-pop, #wq-pop) .tt { flex:1; min-width:0; }
  :is(#wx-pop, #wq-pop) .t1 { font-size:2.1vh; font-weight:800; letter-spacing:.12em; white-space:nowrap; }
  :is(#wx-pop, #wq-pop) .t2 { font-size:4.4vh; font-weight:800; line-height:1.12; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  :is(#wx-pop, #wq-pop) .t3 { font-size:2.2vh; font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  :is(#wx-pop, #wq-pop) .info { display:flex; gap:2vw; flex:none; padding-right:1.6vw; border-right:.2vh solid rgba(255,255,255,.45); }
  :is(#wx-pop, #wq-pop) .info small { display:block; font-size:1.6vh; letter-spacing:.14em; font-weight:700; opacity:.85; }
  :is(#wx-pop, #wq-pop) .info b { display:block; font-size:3.6vh; font-weight:800; line-height:1.15; white-space:nowrap; }
  :is(#wx-pop, #wq-pop) .info i { font-style:normal; font-size:2.2vh; font-weight:600; }
  :is(#wx-pop, #wq-pop) .side { flex:none; display:flex; flex-direction:column; align-items:flex-end; gap:.6vh; }
  :is(#wx-pop, #wq-pop) .wx-x { width:5.5vh; height:5.5vh; line-height:5.5vh; text-align:center; font-size:3vh; border-radius:50%; background:rgba(0,0,0,.3); border:.2vh solid rgba(255,255,255,.7); }
  :is(#wx-pop, #wq-pop) .more { font-size:1.8vh; font-weight:700; } :is(#wx-pop, #wq-pop) .tap { font-size:1.6vh; letter-spacing:.12em; opacity:.85; }
  :is(#wx-pop, #wq-pop) .todo { margin-top:1.2vh; padding:1vh 1.2vw; background:rgba(0,0,0,.25); border-radius:1vh; font-size:2.6vh; font-weight:600; line-height:1.3;
    display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
  :is(#wx-pop, #wq-pop) .todo b { letter-spacing:.1em; font-size:1.8vh; margin-right:.8vw; opacity:.9; }
  /* after it's closed: a small badge in the corner until the warning ends */
  #wx-chips { position:fixed; left:1vw; bottom:1vh; z-index:58; display:flex; flex-direction:column-reverse; align-items:flex-start; gap:.9vh; }
  #wx-chip, #wq-chip { display:none; align-items:center; gap:.7vw; padding:.6vh 1.1vw .6vh .6vw;
    background:#c8102e; color:#fff; border:.25vh solid #fff; border-radius:3vh; font-size:2.1vh; font-weight:700; white-space:nowrap;
    box-shadow:0 .6vh 2vh rgba(0,0,0,.6); animation:chipglow 2.4s infinite; }
  #wx-chip.show, #wq-chip.show { display:flex; }
  #wx-chip svg, #wq-chip svg { width:3.6vh; height:3.6vh; flex:none; } #wx-chip small, #wq-chip small { font-weight:600; opacity:.9; font-size:1.8vh; }
  @keyframes chipglow { 0%,100% { box-shadow:0 .6vh 2vh rgba(0,0,0,.6), 0 0 0 0 rgba(255,60,60,.7); }
                        50% { box-shadow:0 .6vh 2vh rgba(0,0,0,.6), 0 0 0 1vh rgba(255,60,60,0); } }
  /* lake water alerts: algae advisories teal, unusual AEP notices dark with a teal edge */
  #wq-chip { background:#00808a; animation:chipglow-t 2.4s infinite; } #wq-chip.aep { background:#0b2a30; border-color:#00a3ad; }
  @keyframes chipglow-t { 0%,100% { box-shadow:0 .6vh 2vh rgba(0,0,0,.6), 0 0 0 0 rgba(0,200,210,.7); }
                          50% { box-shadow:0 .6vh 2vh rgba(0,0,0,.6), 0 0 0 1vh rgba(0,200,210,0); } }
  :is(#wx-pop, #wq-pop).water { background:#00808a; } :is(#wx-pop, #wq-pop).aep { background:#0b2a30; border-color:#00a3ad; border-width:.5vh; } :is(#wx-pop, #wq-pop).aep .t1 { color:#5fe0e8; }
  :is(#wx-pop, #wq-pop).water.show, :is(#wx-pop, #wq-pop).aep.show { animation:appulse-t 1.6s infinite; }
  @keyframes appulse-t { 0%,100% { box-shadow:0 1vh 4vh rgba(0,0,0,.6), 0 0 0 0 rgba(0,200,210,.7); }
                         50% { box-shadow:0 1vh 4vh rgba(0,0,0,.6), 0 0 0 1.6vh rgba(0,200,210,0); } }
  .wqmini { flex:none; border-radius:1vh; border:.2vh solid rgba(255,255,255,.7); background-color:#0b1622; background-repeat:no-repeat; position:relative; overflow:hidden; }
  .wqmini b { position:absolute; left:50%; top:50%; width:5vh; height:5vh; margin:-2.5vh 0 0 -2.5vh; border-radius:50%; background:rgba(0,229,255,.35); border:.4vh solid #fff; }
  .wqmini span { position:absolute; left:.6vw; bottom:.4vh; font-size:1.5vh; font-weight:700; letter-spacing:.08em; color:#fff; text-shadow:0 0 .4vh #000; }
  #wx-full.water .box, #wx-full.aep .box { border-color:#00a3ad; } #wx-full.water .hd { background:#00808a; } #wx-full.aep .hd { background:#0b2a30; }
  #wx-full.water .bd h4, #wx-full.aep .bd h4 { color:#5fe0e8; } #wx-full .tabs button.on.water, #wx-full .tabs button.on.aep { background:#00808a; }
  #wx-full .bd .wqmini { margin:0 0 2vh; }
  /* full NWS text */
  #wx-full { position:fixed; inset:0; z-index:90; background:rgba(0,0,0,.6); display:none; align-items:center; justify-content:center; }
  #wx-full.show { display:flex; }
  #wx-full .box { width:94vw; height:92vh; background:#0c1420; border:.35vh solid #c8102e; border-radius:1.6vh; display:flex; flex-direction:column; overflow:hidden; }
  #wx-full .hd { background:#c8102e; color:#fff; padding:1.6vh 2vw; display:flex; align-items:center; gap:1.6vw; flex:none; }
  #wx-full .hd .ic { width:7vh; height:7vh; flex:none; } #wx-full .hd svg { width:100%; height:100%; }
  #wx-full .hd h2 { margin:0; font-size:4vh; } #wx-full .hd .s { font-size:2.2vh; font-weight:600; }
  #wx-full .hd .wx-x { margin-left:auto; width:5.4vh; height:5.4vh; border-radius:50%; border:.25vh solid #fff; display:flex; align-items:center; justify-content:center; font-size:3vh; flex:none; }
  #wx-full .tabs { display:flex; gap:.8vw; padding:1vh 2vw 0; flex:none; }
  #wx-full .tabs button { font:inherit; font-size:2vh; font-weight:700; color:#ffb3bd; background:#1a2433; border:.2vh solid #3a4656; border-radius:1vh; padding:.6vh 1vw; }
  #wx-full .tabs button.on { background:#c8102e; color:#fff; border-color:#fff; }
  #wx-full .bd { flex:1; padding:2vh 2.4vw; color:#e6edf5; font-size:2.5vh; line-height:1.45; overflow-y:auto; column-count:2; column-gap:3vw; column-fill:auto; }
  #wx-full .bd h4 { margin:0 0 .4vh; font-size:1.8vh; letter-spacing:.14em; color:#ff8a9a; }
  #wx-full .bd p { margin:0 0 1.6vh; } #wx-full .bd .sec { break-inside:avoid; }
  #wx-full .ft { padding:1vh 2.4vw; font-size:1.9vh; color:#8aa0b8; border-top:.15vh solid #233; display:flex; justify-content:space-between; flex:none; }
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
    <div class="lc-panel lc-ctx lc-lvl" style="flex:1">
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
</div>

<div id="exithold"><svg viewBox="0 0 48 48"><circle class="ring-bg" cx="24" cy="24" r="21"/><circle class="ring" id="exitring" cx="24" cy="24" r="21"/>
  <g class="glyph"><path d="M21 15h-5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h5"/><path d="M26 18l6 6-6 6"/><path d="M32 24H20"/></g></svg>
  <div class="lbl">Keep holding to exit</div></div>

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
  <div class="wx-top"><div class="wx-clock"><b id="c-time"></b><span id="c-date"></span></div>
    <div class="wx-pills"><span class="wx-pill" id="w-place"></span></div></div>
  <div class="wx-now">
    <span class="bx-i bx-tap" data-pop="now">i</span>
    <div class="wx-hero bx-tap" data-pop="now"><svg id="fc-icon" viewBox="0 0 100 100"></svg><div id="t-now">--</div>
      <div class="wx-cond"><span id="fc-text">--</span><div id="t-feel"></div></div></div>
    <div class="wx-lh bx-tap" data-pop="now"><div><span class="blue" id="t-lo">--</span><small id="t-lot"></small></div>
      <div class="bar"><i id="t-dot"></i></div><div><span class="red" id="t-hi">--</span><small id="t-hit"></small></div>
      <div id="t-hr"></div></div>
    <div class="wx-four">
      <div><div class="l">Lake</div><div class="v" id="t-lake">--</div><div id="t-lakec"></div></div>
      <div class="bx-tap" data-pop="hum"><div class="l">Humidity<span class="bx-i">i</span></div><div class="v" id="t-hum">--</div></div>
      <div class="bx-tap" data-pop="dew"><div class="l">Dew Point<span class="bx-i">i</span></div><div class="v" id="t-dew">--</div></div>
      <div><div class="l">UV</div><div class="v"><span id="s-uv">--</span><span class="uvbadge" id="s-uvl"></span></div></div></div>
    <div class="wx-moon" id="w-moon"></div>
  </div>
  <div class="wx-tiles">
    <div class="wx-tile wx-wind"><h4>Wind</h4>
      <div class="wrap"><svg id="wind-svg" viewBox="0 0 200 200" preserveAspectRatio="xMidYMid meet"></svg></div>
      <div class="corner" style="left:1vw">Gust<b id="w-gust">--</b></div>
      <div class="corner" style="right:1vw;text-align:right">Max<b class="orange" id="w-max">--</b></div></div>
    <div class="wx-tile wx-sun"><div class="head"><h4>Sun</h4><span class="tag" id="s-tag"></span></div>
      <div style="flex:1;min-height:0;margin:.6vh -.4vw"><svg id="sun-svg" viewBox="0 0 400 150" preserveAspectRatio="xMidYMid meet"></svg></div>
      <div class="srow"><div><span id="s-rise">--</span><em id="s-risem"></em><small><span style="color:#ffb43a">&#9650;</span> Sunrise</small></div>
        <div class="mid"><span id="s-len"></span><small id="s-noon"></small></div>
        <div style="text-align:right"><span id="s-set">--</span><em id="s-setm"></em><small>Sunset <span style="color:#ff7a5a">&#9660;</span></small></div></div></div>
    <div class="wx-tile bx-tap" data-pop="rain"><h4>Rain</h4><span class="bx-i">i</span><div class="v"><span id="r-today">--</span><small>today</small></div>
      <div><div class="s" id="r-sub"></div><div class="s" id="r-state"></div></div></div>
    <div class="wx-tile bx-tap" data-pop="baro"><h4>Barometer</h4><span class="bx-i">i</span><div class="v"><span id="b-now">--</span><small>inHg</small></div>
      <div class="s"><span class="orange" id="b-tw"></span> <span id="b-out"></span></div></div>
  </div>
  <div class="wx-fc" id="w-days"></div>
</div>

<div class="screen" id="s-lakemap">
  <div id="lm-stage">
    <img class="lm-layer" id="lm-water" alt=""><img class="lm-layer" id="lm-roads" alt="">
    <svg id="lm-lines"></svg>
    <div id="lm-marks"></div>
    <div id="lm-title"><h1>Smith Mountain Lake</h1></div>
    <div id="lm-legend"><span><span class="lm-ic" id="lm-lg-gas"></span>Marine gas</span><span><span class="lm-ic" id="lm-lg-dam" style="background:#ff6b5b;color:#fff"></span>Net flow at the dam</span><span>Tap a boat for its position</span></div>
    <div id="lm-pop"></div>
    <div id="lm-err"></div>
    <div id="lm-attr">Gas &amp; boats: SML+ &middot; Flow: USGS &amp; AEP &middot; Map: USGS The National Map</div>
  </div>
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
      <div class="mr mmoon"><span>Moon illumination</span><b id="m-moon">--</b></div>
      <div class="mr mmoon"><span id="m-moonup">Moon</span><b id="m-moonrs">--</b></div>
      <div class="mraw" id="m-raw"></div>
    </div>
    <div class="mcard"><h3>TAF FORECAST<span id="m-tafname"></span></h3><div id="m-taf"><div class="tnone">Forecast loading&hellip;</div></div></div>
  </div>
</div>

<button class="nav" id="prev">&#8249;</button>
<button class="nav" id="next">&#8250;</button>
<div class="dots" id="dots"></div>
<div id="bx-back"><div id="bx-pop"><div class="bx-x">&times;</div><h3 id="bx-title"></h3><div id="bx-body"></div><div class="bx-foot">Tap anywhere to close</div></div></div>
<div id="alert-pop"><div id="ap-icon"></div><div class="ap-text"><div id="ap-title"></div><div id="ap-name"></div><div id="ap-model"></div></div>
  <div id="ap-info"></div>
  <div class="ap-dir"><div id="ap-arrow"></div><div><div id="ap-hdg"></div><div id="ap-rel"></div></div></div>
  <div class="ap-side"><div id="ap-x">&#10005;</div><div id="ap-more"></div><div class="ap-tap">TAP TO VIEW</div></div></div>
<div id="wx-pop"></div><div id="wq-pop"></div><div id="wx-chips"><div id="wx-chip"></div><div id="wq-chip"></div></div>
<div id="wx-full"><div class="box"><div class="hd"></div><div class="tabs"></div><div class="bd"></div><div class="ft"></div></div></div>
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
const ON_TABLET = __TABLET__;        // true when this page is being shown on an iPad instead of the Pi's own screen
if (ON_TABLET) {
  const fit = () => document.documentElement.style.setProperty('--fit', innerHeight / 1200);
  document.documentElement.classList.add('tablet'); fit(); addEventListener('resize', fit);
}
const FULL_POND = __FULLPOND__, LEE_FULL = __LEEFULL__;
const ALL_SCREENS = ['weather', 'radar', 'info', 'charts', 'flow', 'lakemap', 'metar', 'traffic'];
const HIDDEN_SCREENS = __HIDDEN__;   // turned off in lakewatch.py settings (code kept, just not shown)
const SCREENS = ALL_SCREENS.filter(n => !HIDDEN_SCREENS.includes(n));
let idx = 0, version = '', resetTimer = null;
const getStatus = window.getStatus || (async () => (await fetch('/api/status', {cache:'no-store'})).json());
const $ = id => document.getElementById(id);

$('dots').innerHTML = SCREENS.map(() => '<span></span>').join('');
function show(i) {
  idx = (i + SCREENS.length) % SCREENS.length;
  if (typeof bxClose === 'function') bxClose();
  ALL_SCREENS.forEach(n => $('s-' + n).classList.toggle('show', n === SCREENS[idx]));
  [...$('dots').children].forEach((d, k) => d.classList.toggle('on', k === idx));
  $('foot').style.display = SCREENS[idx] === 'info' ? '' : 'none';     // lake reading warnings belong to the level screen
  if (SCREENS[idx] === 'weather') requestAnimationFrame(fitTemp);
  if (SCREENS[idx] === 'flow') requestAnimationFrame(flowWire);
  if (SCREENS[idx] === 'charts') requestAnimationFrame(drawLevel);
  if (SCREENS[idx] === 'lakemap') lmShow(); else lmHidePop();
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
const lcDayY = t => new Date(t).getFullYear() === new Date().getFullYear() ? lcDay(t) :   // add the year when it isn't this year
  new Date(t).toLocaleDateString('en-US', {month: 'short', day: 'numeric', year: 'numeric'});
const lcSameDay = (a, b) => new Date(a).toDateString() === new Date(b).toDateString();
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
  let prev = null;   // last reading before the range starts (the Pi may have been off across the start, e.g. while it was moved)
  for (const p of pts) { if (p[0] >= t0) break; prev = p; }
  [...$('lc-seg').children].forEach(b => b.classList.toggle('on', b.dataset.r === LC.range));
  // draw our own chart once the saved readings reach back to the start of the range; gaps in between
  // (Pi switched off, site down) are bridged with a dashed line instead of falling back to the website's picture
  const slack = Math.max(0.1 * span, 3 * 3.6e6), full_ = sel.length >= 2 && (sel[0][0] - t0 <= slack || !!prev);
  const gifChart = () => {   // not enough of our own readings yet: show smithmountainlakelevel.com's chart for this range
    const gif = {'1D': 'week', '7D': 'week', '30D': 'month', '1Y': 'year'}[LC.range];
    const left = Math.max(1, Math.ceil(((sel.length ? sel[0][0] - t0 : span) - slack) / 864e5));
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
  const when = t => LC.range === '1D' ? fmtTime(new Date(t)) + (lcSameDay(t, t1) ? '' : ' yesterday') : lcDayY(t);
  $('lc-lo').textContent = lcF(lo[1]); $('lc-los').textContent = when(lo[0]);
  $('lc-hi').textContent = lcF(hi[1]); $('lc-his').textContent = when(hi[0]);
  $('lc-avg').textContent = full_ ? lcF(avg) : '--';
  $('lc-avgs').textContent = full_ ? `${sel.length.toLocaleString()} readings` : 'Needs more readings';
  lcSet('lc-chg', lcSign(chg) + '<small>ft</small>', lcCls(chg));
  $('lc-chgs').textContent = (sel[0][0] - t0 > slack && LC.range !== '1D' ? 'since first reading, ' : 'since ') + when(sel[0][0]);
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
  // gaps of more than 6 hours (Pi off, site down) are drawn as a dashed line, so it's clear there were no readings there
  const every = Math.max(1, Math.floor(sel.length / W)), draw = sel.filter((p, i) => i % every === 0 || i === sel.length - 1);  // about one point per pixel
  // readings start late in the range but there's an older one: start the line at the left edge, level estimated between the two
  const lead = prev && sel[0][0] > t0 ? [t0, prev[1] + (sel[0][1] - prev[1]) * (t0 - prev[0]) / (sel[0][0] - prev[0])] : null;
  if (lead) draw.unshift(lead);
  const segs = [[]];
  draw.forEach((p, i) => { if (i && (p[0] - draw[i - 1][0] > 6 * 3.6e6 * every || (i === 1 && lead && sel[0][0] - prev[0] > 6 * 3.6e6))) segs.push([]); segs[segs.length - 1].push(p); });
  const xy = p => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`;
  let body = `<polygon points="${x(draw[0][0]).toFixed(1)},${y(ymin)} ${draw.map(xy).join(' ')} ${x(last[0]).toFixed(1)},${y(ymin)}" fill="url(#lcfill)"/>`;
  segs.forEach((sg, i) => {
    if (i) {   // bridge from the end of the previous stretch
      const a = segs[i - 1][segs[i - 1].length - 1], b = sg[0], wpx = x(b[0]) - x(a[0]);
      body += `<line x1="${x(a[0])}" y1="${y(a[1])}" x2="${x(b[0])}" y2="${y(b[1])}" stroke="#8cc4ff" stroke-width="${2.5 * k}" stroke-dasharray="${7 * k} ${6 * k}" opacity=".85"/>`;
      if (wpx > 150 * k) body += `<text x="${(x(a[0]) + x(b[0])) / 2}" y="${Math.min(y(a[1]), y(b[1])) - 14 * k}" fill="#9db3c7" font-size="${18 * k}" text-anchor="middle">no readings</text>`;
    }
    if (sg.length > 1) body += `<polyline points="${sg.map(xy).join(' ')}" fill="none" stroke="#8cc4ff" stroke-width="${2.5 * k}" stroke-linejoin="round"/>`;
  });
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
// mouse: show the arrow (and the edge arrows) while someone moves a real mouse, on a computer or over remote control
// of the Pi. The Pi can report finger taps as mouse clicks, each with one jump to the spot, so only several moves in a
// row with no button down count. On the Pi's own screen the arrow goes away after a few seconds without moving.
(() => {
  const root = document.documentElement; let n = 0, last = 0, lx = null, ly = null, tHide = null;
  const hide = () => { n = 0; root.classList.remove('mouse'); };
  document.addEventListener('pointermove', e => {
    if (e.pointerType !== 'mouse') return;
    if (e.clientX === lx && e.clientY === ly) return;      // the browser repeats the last spot when the page changes
    lx = e.clientX; ly = e.clientY;
    const on = root.classList.contains('mouse');
    if (!on) {
      if (e.buttons) return;
      const now = performance.now();
      n = now - last < 500 ? n + 1 : 1; last = now;
      if (n < 4) return;
      root.classList.add('mouse');
    }
    if (!e.buttons) navHint();
    clearTimeout(tHide); if (!ON_TABLET) tHide = setTimeout(hide, 5000);
  }, true);
  document.addEventListener('pointerdown', e => { n = 0; if (e.pointerType !== 'mouse') hide(); }, true);
})();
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
const whole = x => x == null ? '--' : String(Math.round(x) || 0);   // whole degrees, never "-0"
function polar(cx, cy, r, deg) { const a = (deg - 90) * Math.PI / 180; return [cx + r * Math.cos(a), cy + r * Math.sin(a)]; }
function drawWind(w) {   // big compass: letters round the dial, an arrow where the wind comes from, speed in the middle
  const C = 100, R = 92;
  let t = '';
  for (let a = 0; a < 360; a += 5) {
    const long = a % 45 === 0, mid = a % 15 === 0;
    const [x0, y0] = polar(C, C, R - (long ? 10 : mid ? 6 : 3), a), [x1, y1] = polar(C, C, R, a);
    t += `<line x1="${x0}" y1="${y0}" x2="${x1}" y2="${y1}" stroke="#7fb2e5" stroke-width="${long ? 2.2 : 1}" opacity="${long || mid ? 1 : .6}"/>`;
  }
  ['N', 'E', 'S', 'W'].forEach((n, i) => {
    const [x, y] = polar(C, C, 70, i * 90);
    t += `<text x="${x}" y="${y}" text-anchor="middle" dominant-baseline="central" font-size="20" font-weight="700" fill="#fff">${n}</text>`;
  });
  const [px, py] = polar(C, C, R - 13, w.deg), [b1x, b1y] = polar(C, C, R + 2, w.deg - 7), [b2x, b2y] = polar(C, C, R + 2, w.deg + 7);
  $('wind-svg').innerHTML = `<circle cx="${C}" cy="${C}" r="${R}" fill="#06111e" stroke="#7fb2e5" stroke-width="2.5"/>${t}
    <polygon points="${px},${py} ${b1x},${b1y} ${b2x},${b2y}" fill="#ff8a5a"/>
    <text x="${C}" y="${C - 22}" text-anchor="middle" font-size="17" font-weight="700" fill="#c8f04a">${w.dir || '--'} ${w.deg != null ? w.deg + '&#176;' : ''}</text>
    <text x="${C}" y="${C + 14}" text-anchor="middle" font-size="38" fill="#fff">${fx(w.now)}</text>
    <text x="${C}" y="${C + 32}" text-anchor="middle" font-size="13" fill="#d6e6ff">mph</text>`;
}
function drawSun(S, isDay) {   // the sun's path over the day; the dot is where the sun is now
  const W = 400, H = 150, hz = H * .68, A = H * .55, x0 = .2, x1 = .8;
  const f = x => { const v = Math.sin(Math.PI * (x - x0) / (x1 - x0)); return hz - A * v * (v < 0 ? .35 : 1); };
  const pts = [], day = [];
  for (let i = 0; i <= 120; i++) {
    const x = i / 120, p = `${(x * W).toFixed(1)},${f(x).toFixed(1)}`;
    pts.push(p); if (x >= x0 && x <= x1) day.push(p);
  }
  let sx;
  if (isDay) sx = x0 + (x1 - x0) * (S.day_fraction || 0);
  else { sx = x1 + (1 - x1 + x0) * (S.night_fraction || 0); if (sx > 1) sx -= 1; }
  const sy = f(sx), lit = isDay ? day.filter(p => parseFloat(p) <= sx * W) : [];
  const stars = [[.08,.15],[.3,.1],[.62,.08],[.9,.2],[.75,.3],[.15,.38]]
    .map(([a, b]) => `<circle cx="${a * W}" cy="${b * H}" r="1.6" fill="#fff" opacity=".7"/>`).join('');
  const sun = isDay
    ? `<circle cx="${sx * W}" cy="${sy}" r="${H * .16}" fill="url(#sglow)"/><circle cx="${sx * W}" cy="${sy}" r="${H * .055}" fill="#fff6d0" stroke="#ffcf5a" stroke-width="3"/>`
    : `<circle cx="${sx * W}" cy="${sy}" r="${H * .05}" fill="#8a94a8" stroke="#c9d2e0" stroke-width="2"/>`;
  $('sun-svg').innerHTML = `<defs><linearGradient id="sfill" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffb43a" stop-opacity=".55"/><stop offset="1" stop-color="#ff8a3a" stop-opacity=".05"/></linearGradient>
    <radialGradient id="sglow"><stop offset="0" stop-color="#ffe9a0" stop-opacity=".9"/><stop offset="1" stop-color="#ffb43a" stop-opacity="0"/></radialGradient>
    <linearGradient id="sarc" x1="0" x2="1"><stop offset="0" stop-color="#ffcf5a"/><stop offset="1" stop-color="#ff7a5a"/></linearGradient></defs>${stars}
    <rect x="0" y="${hz}" width="${W}" height="${H - hz}" fill="#0a1626"/>
    <polygon points="${x0 * W},${hz} ${day.join(' ')} ${x1 * W},${hz}" fill="url(#sfill)" opacity="${isDay ? 1 : .35}"/>
    <polyline points="${pts.join(' ')}" fill="none" stroke="#5f6f86" stroke-width="2.5"/>
    <polyline points="${day.join(' ')}" fill="none" stroke="url(#sarc)" stroke-width="3.5" opacity="${isDay ? 1 : .5}"/>
    ${lit.length ? `<polyline points="${lit.join(' ')} ${sx * W},${sy}" fill="none" stroke="#ffe07a" stroke-width="5"/>` : ''}
    <line x1="0" y1="${hz}" x2="${W}" y2="${hz}" stroke="#8fa8c8" stroke-width="1.5" stroke-dasharray="6 6" opacity=".6"/>
    <line x1="${W / 2}" y1="${hz}" x2="${W / 2}" y2="${hz - A}" stroke="#8fa8c8" stroke-width="1.2" stroke-dasharray="4 5" opacity=".45"/>
    <circle cx="${x0 * W}" cy="${hz}" r="5" fill="#ffb43a"/><circle cx="${x1 * W}" cy="${hz}" r="5" fill="#ff7a5a"/>${sun}`;
}
// ---- tap pop-ups for Barometer, Rain, Humidity and Dew point (shared with the phone through SKY_JS)
// B is W.baro (sea-level inHg; trend = inHg per hour over the last 3 hours); days is the 5-day forecast.
const BARO_ZONES = [[28.6, 29.5, '#b25bd6', 'Stormy'], [29.5, 29.8, '#4ea4ff', 'Rain'], [29.8, 30.2, '#8fa8c8', 'Change'],
                    [30.2, 30.5, '#ffd23a', 'Fair'], [30.5, 31.0, '#ff9a1f', 'Very dry']];
// An old-style round dial, 270 degrees from lo to hi. o: v, lo, hi, zones, step (small ticks), big (is tick k long?),
// text and unit (the middle), prev (a second pointer at an earlier value, or null).
function bxDial(o) {
  const {lo, hi} = o, cx = 200, cy = 200;
  const A = v => (-225 + 270 * (Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo)) * Math.PI / 180;
  const P = (v, r) => [cx + r * Math.cos(A(v)), cy + r * Math.sin(A(v))], gap = (hi - lo) / 240;
  const arc = (a, b, r) => { const [x1, y1] = P(a, r), [x2, y2] = P(b, r);
    return `M${x1} ${y1}A${r} ${r} 0 ${(b - a) / (hi - lo) * 270 > 180 ? 1 : 0} 1 ${x2} ${y2}`; };
  let s = '<circle cx="200" cy="200" r="190" fill="#14283e" stroke="#3d6a96" stroke-width="4"/>';
  o.zones.forEach(([a, b, c, n]) => {
    const on = (o.v >= a || a === lo) && (o.v < b || b === hi), [tx, ty] = P((a + b) / 2, 112);
    s += `<path d="${arc(a + gap, b - gap, 160)}" stroke="${c}" stroke-width="${on ? 22 : 14}" fill="none" opacity="${on ? 1 : .45}"/>` +
         `<text x="${tx}" y="${ty + 8}" text-anchor="middle" font-size="${on ? 25 : 21}" font-weight="${on ? 700 : 400}" fill="${on ? '#fff' : '#8fa8c8'}">${n}</text>`;
  });
  for (let k = 0; k <= Math.round((hi - lo) / o.step); k++) {
    const v = lo + k * o.step, big = o.big(k), [x1, y1] = P(v, 175), [x2, y2] = P(v, big ? 188 : 182);
    s += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="#6f8aa8" stroke-width="${big ? 3 : 2}"/>`;
  }
  const tri = (v, rt, rb, w, c) => {   // a pointer on the ring, tip at radius rt
    const a = A(v), tx = cx + rt * Math.cos(a), ty = cy + rt * Math.sin(a), bx = cx + rb * Math.cos(a), by = cy + rb * Math.sin(a);
    const px = -Math.sin(a) * w, py = Math.cos(a) * w;
    return `<path d="M${tx} ${ty}L${bx + px} ${by + py}L${bx - px} ${by - py}z" fill="${c}"/>`;
  };
  if (o.prev != null) s += tri(o.prev, 158, 188, 12, '#ffb43a');
  s += tri(o.v, 146, 196, 15, '#fff');
  s += `<text x="200" y="214" text-anchor="middle" font-size="50" fill="#fff">${o.text}</text>` +
       `<text x="200" y="244" text-anchor="middle" font-size="22" fill="#8fa8c8">${o.unit}</text>`;
  return `<svg class="bx-dial" viewBox="-6 -6 412 412">${s}</svg>`;
}
const baroDial = (p, d3) => bxDial({v: p, lo: 28.6, hi: 31.0, zones: BARO_ZONES, step: .1, big: k => k % 5 === 4,
  text: fx(p, 2), unit: 'inHg', prev: Math.abs(d3) >= 0.005 ? p - d3 : null});
function baroPop(B, days) {
  if (!B || B.now == null) return '<div class="bx-sec">No barometer reading yet.</div>';
  const p = B.now, d3 = (B.trend || 0) * 3, ad = Math.abs(d3);
  const lvl = p >= 30.2 ? 'H' : p >= 29.8 ? 'N' : 'L';
  const tr = d3 <= -0.06 ? 'ff' : d3 < -0.015 ? 'f' : d3 >= 0.06 ? 'rr' : d3 > 0.015 ? 'r' : 's';
  const LEVEL = p >= 30.5 ? 'Very high. The air is dry and sinking, so clouds have a hard time forming.'
    : p >= 30.2 ? 'Above average. High pressure like this usually means fair weather.'
    : p >= 29.8 ? 'About average (29.92 is normal at sea level). On its own it doesn\u2019t say much, so the direction it\u2019s moving matters more.'
    : p >= 29.5 ? 'Below average. Low pressure means rising air, which builds clouds and rain.'
    : 'Very low. A strong storm system is nearby.';
  const amt = ad < 0.005 ? 'Almost no change' : `${d3 < 0 ? 'Down' : 'Up'} ${ad.toFixed(2)} inHg`;
  const TREND = {
    ff: 'That\u2019s a fast drop. It usually means a storm or a strong front is close.',
    f: 'A slow drop like this usually means a low-pressure system or front is heading this way.',
    s: 'The weather pattern is holding.',
    r: 'A slow rise means high pressure is moving in behind the weather.',
    rr: 'A fast rise usually comes right after a cold front passes, and it often brings gusty wind.'}[tr] +
    (tr === 'f' || tr === 'r' ? ' Pressure also rises and falls a little twice a day on its own, so a small change isn\u2019t always the weather.' : '');
  const EXPECT = {
    ffH: 'Pressure is still high but dropping quickly. A front is likely on the way: clouds and wind should pick up within about 12 hours, and rain may follow.',
    ffN: 'A storm system is moving in. Expect clouds, rising wind and rain within about 6 to 12 hours.',
    ffL: 'Stormy weather is close. Expect rain and gusty wind soon, and thunderstorms are possible in warm weather.',
    fH: 'Fair for now. Clouds will probably increase over the next day, but rain isn\u2019t very likely while the pressure stays this high.',
    fN: 'The weather is likely to change. Clouds should thicken, with a chance of rain in the next 12 to 24 hours.',
    fL: 'Unsettled. Rain is likely and may keep going until the pressure starts to rise.',
    sH: 'Settled, fair weather should continue: mostly clear skies and light wind.',
    sN: 'No big change expected over the next 12 hours. Today\u2019s weather should carry on.',
    sL: 'Cloudy, damp weather will likely hang around until the pressure starts to rise.',
    rH: 'Fair and dry. High pressure is building in.',
    rN: 'Improving. Skies should clear and it should turn drier.',
    rL: 'The storm is moving away. Rain should taper off and skies start to clear, though it may stay unsettled for a while.',
    rrH: 'Clear and dry, but a fast rise often brings brisk, gusty wind for a while.',
    rrN: 'Clearing quickly behind a front. Expect drier air and gusty wind for a while.',
    rrL: 'The rain is ending as the storm pulls away. Expect clearing skies and gusty wind.'}[tr + lvl];
  const WORD = {ff: 'Falling fast', f: 'Falling', s: 'Steady', r: 'Rising', rr: 'Rising fast'}[tr];
  const COL = {ff: '#ff6b5b', f: '#ffb43a', s: '#8fa8c8', r: '#5cd18a', rr: '#5cd18a'}[tr];
  const f = days && days[0];
  const fc = f ? `<div class="bx-sec"><div class="bx-h">The forecast for ${f.day}</div>${f.text}` +
    (f.rain_chance != null ? `, ${f.rain_chance}% chance of rain` : '') +
    (f.high != null ? `, high ${Math.round(f.high)}&deg;` : '') + '.</div>' : '';
  return `<div class="bx-row"><div class="bx-left">${baroDial(p, d3)}` +
    (ad >= 0.005 ? '<div class="bx-note bx-c"><span style="color:#ffb43a">&#9650;</span> where it was 3 hours ago</div>' : '') + '</div>' +
    `<div class="bx-right"><div class="bx-tw" style="color:${COL}">${WORD}</div>` +
    `<div class="bx-sec bx-exp" style="border-color:${COL}"><div class="bx-h">What to expect</div>${EXPECT}</div>` +
    `<div class="bx-sec"><div class="bx-h">What the number means</div>${LEVEL}</div>` +
    `<div class="bx-sec"><div class="bx-h">Which way it\u2019s going</div>${amt} in the last 3 hours. ${TREND}</div>${fc}</div></div>`;
}
const MONTH_NAMES = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
function rainPop(R, narrow) {   // narrow: the phone, where the chart needs bigger text
  const M = (R && R.months) || [];
  if (!M.length) return '<div class="bx-sec">The monthly rain totals aren\u2019t ready yet. They load with the next weather update.</div>';
  const vals = M.map(m => m.in || 0), tot = vals.reduce((a, b) => a + b, 0);
  const mx = Math.max(5, Math.ceil(Math.max(...vals))), W = narrow ? 700 : 1400, top = 40, bot = 360, bw = W / M.length;
  const Y = v => bot - (bot - top) * v / mx, step = mx > 8 ? 2 : 1;
  let s = '';
  for (let v = step; v <= mx; v += step)
    s += `<line x1="0" x2="${W}" y1="${Y(v)}" y2="${Y(v)}" stroke="#1f3a58" stroke-width="2"/><text x="${W + 10}" y="${Y(v) + 7}" fill="#6f8aa8" font-size="22">${v}"</text>`;
  M.forEach((m, i) => {
    const v = m.in || 0, x = i * bw + bw * .18, w = bw * .64, last = i === M.length - 1, lab = MONTH_NAMES[+m.m.slice(5) - 1].slice(0, 3);
    const inside = m.avg != null && Math.abs(Y(v) - 22 - Y(m.avg)) < 30 && bot - Y(v) > 50;   // keep the number clear of the average line
    s += `<rect x="${x}" y="${Y(v)}" width="${w}" height="${Math.max(0, bot - Y(v))}" rx="8" fill="#4ea4ff" opacity="${last ? .55 : 1}"/>` +
         `<text x="${x + w / 2}" y="${inside ? Y(v) + 34 : Y(v) - 12}" text-anchor="middle" fill="${inside ? '#0d1b2c' : '#fff'}" font-size="28" font-weight="700">${v.toFixed(1)}</text>` +
         `<text x="${x + w / 2}" y="${bot + 36}" text-anchor="middle" fill="${last ? '#ffd23a' : '#d6e6ff'}" font-size="26">${lab}</text>`;
    if (last) s += `<text x="${x + w / 2}" y="${bot + 62}" text-anchor="middle" fill="#ffd23a" font-size="20">so far</text>`;
  });
  const hasAvg = M.every(m => m.avg != null);
  if (hasAvg) {   // the long-term average for each month, as a dotted line across the bars
    const pts = M.map((m, i) => [i * bw + bw / 2, Y(m.avg)]);
    s += `<polyline points="${pts.map(q => q.join(',')).join(' ')}" fill="none" stroke="#fff" stroke-width="4" stroke-dasharray="3 9" stroke-linecap="round"/>` +
         pts.map(([x, y]) => `<circle cx="${x}" cy="${y}" r="7" fill="#0d1b2c" stroke="#fff" stroke-width="4"/>`).join('');
  }
  const whole = M.slice(0, -1), wet = whole.reduce((a, b) => (b.in || 0) > (a.in || 0) ? b : a, whole[0] || M[0]),
        dry = whole.reduce((a, b) => (b.in || 0) < (a.in || 0) ? b : a, whole[0] || M[0]);
  const nm = m => MONTH_NAMES[+m.m.slice(5) - 1].slice(0, 3), cur = M[M.length - 1];
  return `<div class="bx-top"><span class="bx-big">${tot.toFixed(1)}"</span><span class="bx-u">in the last 12 months</span></div>` +
    `<svg class="bx-chart" viewBox="0 0 ${W + 60} 432">${s}</svg>` +
    `<div class="bx-two"><div class="bx-note bx-l">Wettest: <b>${nm(wet)} ${fx(wet.in, 1)}"</b> &middot; Driest: <b>${nm(dry)} ${fx(dry.in, 1)}"</b></div>` +
    `<div class="bx-note bx-l bx-rt">${MONTH_NAMES[+cur.m.slice(5) - 1]} so far: <b style="color:#ffd23a">${fx(cur.in, 1)}"</b>` +
    (hasAvg ? ` &middot; average <b>${fx(cur.avg, 1)}"</b>` : '') + '</div></div>' +
    (hasAvg ? '<div class="bx-note bx-l"><b>&middot; &middot; &#9675; &middot; &middot;</b> average for that month</div>' : '');
}
// Humidity and dew point. T is W.temp. The dew point words follow the National Weather Service's comfort
// guide (55 or less dry and comfortable, 55 to 65 sticky, 65 and up muggy).
const HUM_ZONES = [[0, 30, '#ff9a1f', 'Dry'], [30, 60, '#ffd23a', 'Medium'], [60, 85, '#7fc4e8', 'Moist'], [85, 100, '#4ea4ff', 'Damp']];
const DEW_ZONES = [[0, 55, '#ffd23a', 'Low'], [55, 65, '#5cd18a', 'Sticky'], [65, 80, '#ff6b5b', 'Muggy']];
const zoneOf = (Z, v) => Z.find(z => v < z[1]) || Z[Z.length - 1];
const dewWord = d => d < 30 ? 'Very low' : d >= 70 ? 'Very muggy' : zoneOf(DEW_ZONES, d)[3];
const bxSec = (h, t) => t ? `<div class="bx-sec"><div class="bx-h">${h}</div>${t}</div>` : '';
const bxPage = (dial, col, word, head, main, secs) => `<div class="bx-row"><div class="bx-left">${dial}</div><div class="bx-right">` +
  `<div class="bx-tw" style="color:${col}">${word}</div>` +
  `<div class="bx-sec bx-exp" style="border-color:${col}"><div class="bx-h">${head}</div>${main}</div>${secs}</div></div>`;
function humPop(T) {
  if (!T || T.humidity == null || T.now == null) return '<div class="bx-sec">No humidity reading yet.</div>';
  const h = T.humidity, t = Math.round(T.now), d = T.dew ?? 0, z = zoneOf(HUM_ZONES, h);
  let feel = t >= 70 || d >= 60 ? (d >= 70 ? 'Very muggy. Sweat hardly dries, so your body has trouble cooling off. Take breaks and drink water.'
        : d >= 65 ? 'Muggy. Sweat dries slowly, so it feels hotter than the thermometer says.'
        : d >= 55 ? 'A little sticky, but not bad.' : 'Comfortable. The air is dry enough for sweat to dry quickly.')
    : t >= 45 ? (h >= 85 ? 'Damp, but too cool to feel muggy. Wet decks and docks will be slow to dry.'
        : h < 30 ? 'Dry and comfortable.' : 'Comfortable. At this temperature you won\u2019t notice the moisture much.')
    : (h >= 85 ? 'Cold and damp. Anything wet will be slow to dry.'
        : h < 30 ? 'Cold and dry. Skin and lips can dry out.' : 'Cold, but the moisture in the air won\u2019t change how it feels much.');
  if (T.feels != null && Math.round(T.feels) - t >= 3) feel += ` It feels like ${Math.round(T.feels)}&deg;.`;
  const es = f => { const c = (f - 32) / 1.8; return Math.exp(17.625 * c / (243.04 + c)); };   // how much moisture air can hold
  const inside = T.dew != null && t < 50 ? Math.min(100, Math.round(100 * es(d) / es(70))) : null;
  return bxPage(bxDial({v: h, lo: 0, hi: 100, zones: HUM_ZONES, step: 5, big: k => k % 5 === 0, text: h + '%', unit: 'humidity'}),
    z[2], z[3], 'What it feels like', feel,
    bxSec('What the number means', `The air is holding ${h}% of the moisture it can hold at ${t}&deg;. ` +
      (h >= 95 ? 'That\u2019s full or close to it, which is when fog, mist and dew form.' : 'At 100% it would be full, and fog or dew would form.')) +
    bxSec('Why it changes during the day', 'Warm air can hold more moisture than cold air. So humidity is usually highest around sunrise and lowest in the afternoon, even if the moisture in the air stays the same.') +
    bxSec('Inside the house', inside == null ? '' : `Heated to 70&deg;, this outside air would be only about ${inside}% humidity. That\u2019s why houses feel dry in winter.`));
}
function dewPop(T, days) {   // days[0] is tomorrow
  if (!T || T.dew == null || T.now == null) return '<div class="bx-sec">No dew point reading yet.</div>';
  const d = Math.round(T.dew) || 0, t = Math.round(T.now) || 0, gap = Math.max(0, t - d), z = zoneOf(DEW_ZONES, d);
  const f = days && days[0], low = f && f.low != null ? Math.round(f.low) || 0 : null;
  let next = '';
  if (gap <= 2) next = 'The air is nearly full of moisture right now, so fog or mist is possible' + (t <= 32 ? ', and it can freeze on roads and docks.' : '.') + ' ';
  if (low != null) {
    const lead = `${f.day}\u2019s low is forecast at ${low}&deg;, `, over = low - d, ice = low <= 34 ? 'frost' : 'dew';
    next += over <= 2 ? lead + (over < 0 ? 'below' : over === 0 ? 'the same as' : 'just above') + ` the dew point. Expect ${ice}` +
        (ice === 'dew' ? ' and maybe fog' : ' on cars and grass') + ' if it\u2019s clear and calm.'
      : over <= 6 ? lead + `close to the dew point. Some ${ice} is possible on cars and grass if it\u2019s clear and calm.`
      : lead + `well above the dew point, so dew, frost and fog aren\u2019t likely.`;
  }
  const feel = d >= 70 ? 'Very muggy. Sweat hardly dries, and there\u2019s plenty of moisture to feed thunderstorms.'
    : d >= 65 ? 'Muggy. Sweat dries slowly, and there\u2019s moisture to feed thunderstorms.'
    : d >= 55 ? (t >= 65 ? 'A little sticky, mostly in the evening.' : 'The air is moist, but it\u2019s too cool to feel muggy.')
    : d >= 30 ? (t >= 65 ? 'Dry and comfortable.' : gap <= 5 ? 'Damp, but not muggy. Air this cool can\u2019t hold much moisture.' : 'Not muggy. You won\u2019t notice the moisture much.')
    : t < 50 ? 'Not muggy. There\u2019s very little moisture in the air, so skin and lips can dry out and you may get static shocks indoors.'
    : 'Very dry air. Skin and lips can dry out, and you may get static shocks indoors.';
  return bxPage(bxDial({v: d, lo: 0, hi: 80, zones: DEW_ZONES, step: 5, big: k => k % 4 === 0, text: d + '&deg;', unit: 'dew point'}),
    z[2], dewWord(d), next ? 'What to expect' : 'How the air feels', next || feel,
    bxSec('What the number means', `If the air cooled to ${d}&deg;, it would be full and ${d <= 32 ? 'frost' : 'dew'} or fog would start to form. ` +
      (gap ? `It\u2019s ${t}&deg; now, so that\u2019s ${gap} degree${gap === 1 ? '' : 's'} away.` : 'It\u2019s there now.')) +
    bxSec('How the air feels', next ? feel : '') +
    bxSec('Dew point or humidity?', 'Humidity goes up and down with the temperature all day. Dew point only changes when the moisture does, so it\u2019s the better guide to how muggy it feels.'));
}
// Hour-by-hour pop-ups: 'now' (tap the current temperature: the next 24 hours) and 'day:2026-12-27' (tap a forecast day).
// W.hours holds one list per reading, all in the same order; times are Smith Mountain Lake time, like "2026-12-27T14".
const hrIdx = (H, day) => {   // which entries to show
  if (!H || !H.time) return [];
  const all = H.time.map((t, i) => i);
  if (day) return all.filter(i => H.time[i].slice(0, 10) === day);
  const p = {}; new Intl.DateTimeFormat('en-US', {timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', hourCycle: 'h23'})
    .formatToParts(new Date()).forEach(x => { p[x.type] = x.value; });
  return all.filter(i => H.time[i] >= `${p.year}-${p.month}-${p.day}T${p.hour}`).slice(0, 24);
};
const hrNum = t => (+t.slice(11, 13) % 12) || 12, hrAp = t => +t.slice(11, 13) < 12 ? 'AM' : 'PM', hrLab = t => `${hrNum(t)} ${hrAp(t)}`;
const dayName = (d, o) => new Date(d + 'T12:00').toLocaleDateString('en-US', o || {weekday: 'long'});
function hrStory(H, ix) {   // the hours in a few plain sentences
  const out = [], first = H.time[ix[0]].slice(0, 10);
  const at = i => hrLab(H.time[i]) + (H.time[i].slice(0, 10) !== first ? ` ${dayName(H.time[i].slice(0, 10))}` : '');
  const best = (k, up) => ix.filter(i => H[k][i] != null).reduce((a, i) => a == null || (up ? H[k][i] > H[k][a] : H[k][i] < H[k][a]) ? i : a, null);
  // rain or snow: the stretches with a 40% chance or more
  const runs = [];
  ix.forEach((i, n) => { if ((H.chance[i] || 0) < 40) return;
    const r = runs[runs.length - 1]; if (r && r.end === n - 1) { r.end = n; r.ix.push(i); } else runs.push({end: n, ix: [i]}); });
  const kind = L => { const g = L.map(i => H.group[i]), r = g.includes('rain'), s = g.includes('snow');
    return g.includes('storm') ? 'Thunderstorms' : r && s ? 'Rain or snow' : s ? 'Snow' : 'Rain'; };
  const pk = best('chance', true), pc = pk == null ? null : H.chance[pk];
  if (runs.length) {
    runs.slice(0, 2).forEach((r, n) => {
      const a = r.ix[0], b = r.ix[r.ix.length - 1], top = Math.max(...r.ix.map(i => H.chance[i])), all = r.ix.length === ix.length;
      const when = all ? 'all through these hours' : a === b ? `around ${at(a)}` : a === ix[0] ? `until about ${at(b)}`
        : b === ix[ix.length - 1] ? `from about ${at(a)} on` : `from about ${at(a)} to ${at(b)}`;
      out.push(n ? `${kind(r.ix)} again ${when} (${top}%).` : `${kind(r.ix)} ${top >= 70 ? 'likely' : 'possible'} ${when} (${top}% chance).`);
    });
  } else if (pc != null) out.push(pc >= 15 || ix.some(i => ['rain', 'snow', 'storm'].includes(H.group[i])) ? `Only a small chance of ${kind(ix).toLowerCase()}, highest around ${at(pk)} (${pc}%).` : 'No rain expected.');
  const lo = best('temp', false), hi = best('temp', true);
  if (lo != null) {
    out.push(`Coldest around ${at(lo)} at ${whole(H.temp[lo])}&deg;, warmest around ${at(hi)} at ${whole(H.temp[hi])}&deg;.`);
    const fl = best('feels', false), fh = best('feels', true);
    if (fl != null && H.feels[fl] <= 45 && H.feels[fl] <= H.temp[fl] - 5) out.push(`It will feel like ${whole(H.feels[fl])}&deg; around ${at(fl)}.`);
    else if (fh != null && H.feels[fh] >= 85 && H.feels[fh] >= H.temp[fh] + 4) out.push(`It will feel like ${whole(H.feels[fh])}&deg; around ${at(fh)}.`);
  }
  const g = best('gust', true);
  if (g != null && H.gust[g] >= 20) out.push(`Wind gusts up to ${whole(H.gust[g])} mph around ${at(g)}.`);
  return out.join(' ');
}
function hrChart(H, ix) {   // the display: every hour across, temperature line on top, chance of rain bars below
  const X0 = 96, CW = 66, n = ix.length, WW = X0 + CW * n, x = k => X0 + CW * k + CW / 2;
  const T = ix.map(i => H.temp[i]), ok = T.filter(v => v != null), lo = Math.min(...ok), hi = Math.max(...ok);
  const yT = v => 262 - 82 * (v - lo) / Math.max(6, hi - lo), yR = v => 460 - 96 * v / 100;
  const tx = (px, y, t, size, fill, o) => `<text x="${px}" y="${y}" text-anchor="middle" font-size="${size}" fill="${fill}" ${o || ''}>${t}</text>`;
  const side = (y, t) => t.split('|').map((w, k) => `<text x="0" y="${y + k * 25}" font-size="22" fill="#8fa8c8">${w}</text>`).join('');
  const big = ix.some(i => H.temp[i] > 99 || H.feels[i] > 99);   // three digits need smaller numbers
  let s = '', pts = [];
  ix.forEach((i, k) => {
    const t = H.time[i], px = x(k), day = H.is_day[i] !== 0;
    if (!day) s += `<rect x="${X0 + CW * k}" y="0" width="${CW + .5}" height="604" fill="#081220"/>`;
    if (k && t.endsWith('T00')) s += `<line x1="${X0 + CW * k}" x2="${X0 + CW * k}" y1="0" y2="604" stroke="#5f86b0" stroke-width="2" stroke-dasharray="6 6"/>`;
    s += tx(px, 31, hrNum(t), 32, '#fff', 'font-weight="700"') + tx(px, 53, hrAp(t), 20, '#8fa8c8');
    s += `<svg x="${px - 30}" y="62" width="60" height="60" viewBox="0 0 100 100">${skyIcon(H.group[i], day)}</svg>`;
    if (H.temp[i] != null) pts.push([px, yT(H.temp[i]), H.temp[i]]);
    s += tx(px, 330, H.feels[i] == null ? '--' : whole(H.feels[i]) + '&deg;', big ? 23 : 27, '#d6e6ff');
    const c = H.chance[i];
    if (c != null) s += `<rect x="${px - 23}" y="${yR(c)}" width="46" height="${Math.max(2, 460 - yR(c))}" rx="4" fill="#4ea4ff" opacity="${c >= 40 ? 1 : .55}"/>` +
      tx(px, 489, c + '%', c >= 100 ? 21 : 26, c >= 40 ? '#fff' : '#9fc4ea', c >= 40 ? 'font-weight="700"' : '');
    s += tx(px, 551, whole(H.wind[i]), 29, '#fff') + tx(px, 579, H.dir[i], 20, '#8fa8c8');
  });
  s += `<polyline points="${pts.map(q => q[0] + ',' + q[1]).join(' ')}" fill="none" stroke="#ffb43a" stroke-width="5" stroke-linejoin="round"/>` +
    pts.map(q => `<circle cx="${q[0]}" cy="${q[1]}" r="6" fill="#ffb43a"/>` + tx(q[0], q[1] - 16, whole(q[2]) + '&deg;', big ? 25 : 31, '#fff', 'font-weight="700"')).join('');
  s += side(212, 'Temp') + side(313, 'Feels|like') + side(415, ix.some(i => H.group[i] === 'snow') ? 'Rain or|snow' : 'Chance|of rain') + side(546, 'Wind|mph') +
    `<line x1="0" x2="${WW}" y1="290" y2="290" stroke="#1f3a58" stroke-width="2"/><line x1="0" x2="${WW}" y1="346" y2="346" stroke="#1f3a58" stroke-width="2"/>` +
    `<line x1="0" x2="${WW}" y1="510" y2="510" stroke="#1f3a58" stroke-width="2"/>`;
  return `<svg class="hr-chart" viewBox="0 0 ${WW} 604">${s}</svg>`;
}
function hrList(H, ix) {   // the phone: one line per hour
  return '<div class="hr-list">' + ix.map((i, k) => {
    const t = H.time[i], c = H.chance[i], f = H.feels[i], apart = f != null && H.temp[i] != null && Math.abs(f - H.temp[i]) >= 3;
    return (k && t.endsWith('T00') ? `<div class="hr-new">${dayName(t.slice(0, 10))}</div>` : '') +
      `<div class="hr-row${H.is_day[i] === 0 ? ' night' : ''}"><b>${hrLab(t)}</b><svg viewBox="0 0 100 100">${skyIcon(H.group[i], H.is_day[i] !== 0)}</svg>` +
      `<span class="t">${whole(H.temp[i])}&deg;${apart ? `<small>feels ${whole(f)}&deg;</small>` : ''}</span>` +
      `<span class="c${c >= 40 ? ' wet' : ''}">${c == null ? '--' : c + '%'}<small>${H.group[i] === 'snow' ? 'snow' : 'rain'}</small></span>` +
      `<span class="w">${whole(H.wind[i])}<small><i>mph </i>${H.dir[i]}</small></span></div>`;
  }).join('') + '</div>';
}
const hrStat = (l, v) => v ? `<div><small>${l}</small><b>${v}</b></div>` : '';
function hrPop(W, day, narrow) {
  const H = W.hours, T = W.temp || {}, Wd = W.wind || {}, ix = hrIdx(H, day), d = day && (W.days || []).find(q => q.date === day);
  if (!ix.length || (day && !d)) return '<div class="bx-sec">The hour-by-hour forecast isn\u2019t ready yet. It loads with the next weather update.</div>';
  const deg = v => v == null ? '' : whole(v) + '&deg;', mph = (v, dir) => v == null ? '' : `${whole(v)} mph${dir ? ' ' + dir : ''}`;
  const F = W.forecast || {}, hum = ix.map(i => H.hum[i]).filter(v => v != null);
  const head = day
    ? `<svg viewBox="0 0 100 100">${skyIcon(d.group, true)}</svg><div class="hr-t"><span class="hi">${deg(d.high)}</span> <span class="lo">${deg(d.low)}</span><small>${d.text}</small></div>`
    : `<svg viewBox="0 0 100 100">${skyIcon(F.group, W.is_day)}</svg><div class="hr-t">${deg(T.now) || '--'}<small>Feels like ${deg(T.feels) || '--'}</small></div>`;
  const stats = day
    ? hrStat('Rain', `${d.rain_chance ?? '--'}%` + (d.rain && !(d.snow >= .1) ? ` &middot; ${d.rain.toFixed(2)}"` : '')) + hrStat('Snow', d.snow >= .1 ? d.snow.toFixed(1) + '"' : '') +
      hrStat('Wind', mph(d.wind, d.wind_dir)) + hrStat('Gusts', mph(d.gust)) + hrStat('Humidity', hum.length ? `${Math.min(...hum)}&ndash;${Math.max(...hum)}%` : '') +
      hrStat('UV', d.uv == null ? '' : whole(d.uv)) + hrStat('Sunrise', d.sunrise) + hrStat('Sunset', d.sunset)
    : hrStat('Low so far', deg(T.low)) + hrStat('High so far', deg(T.high)) +
      hrStat('Since yesterday', T.per_24h == null ? '' : Math.abs(T.per_24h) < .5 ? 'Same' : `${whole(Math.abs(T.per_24h))}&deg; ${T.per_24h > 0 ? 'warmer' : 'colder'}`) +
      hrStat('Humidity', T.humidity == null ? '' : T.humidity + '%') + hrStat('Dew point', deg(T.dew)) + hrStat('Wind', mph(Wd.now ?? Wd.avg, Wd.dir)) + hrStat('Gusts', mph(Wd.gust));
  return `<div class="hr-top">${head}<div class="hr-stats">${stats}</div></div><div class="bx-sec bx-exp hr-say">${hrStory(H, ix)}</div>` + (narrow ? hrList(H, ix) : hrChart(H, ix));
}
const bxPop = (kind, W, narrow) => kind === 'now' ? ['Right now and the next 24 hours', hrPop(W, null, narrow)]   // [title, contents]
  : kind.startsWith('day:') ? [dayName(kind.slice(4), {weekday: 'long', month: 'long', day: 'numeric'}), hrPop(W, kind.slice(4), narrow)]
  : [BX_POPS[kind][0], BX_POPS[kind][1](W, narrow)];
const BX_POPS = {   // kind (data-pop): [title, contents from the weather data]
  baro: ['Barometer', W => baroPop(W.baro, W.days)],
  rain: ['Rain, last 12 months', (W, narrow) => rainPop(W.rain, narrow)],
  hum: ['Humidity', W => humPop(W.temp)],
  dew: ['Dew point', W => dewPop(W.temp, W.days)]};
const UVCOLOR = {Low: '#5fd35f', Moderate: '#ffe600', High: '#ff9a1f', 'Very High': '#ff4b4b', Extreme: '#b46cff'};
function renderWeather(W) {
  if (!W) return;
  const F = W.forecast, T = W.temp, Wd = W.wind, S = W.solar, R = W.rain, B = W.baro;
  // now
  $('fc-icon').innerHTML = skyIcon(F.group, W.is_day);
  $('fc-text').textContent = F.text;
  $('t-now').innerHTML = `${whole(T.now)}<span class="deg">&deg;</span>`;
  $('t-feel').innerHTML = T.feels == null ? '' : `Feels like ${whole(T.feels)}&deg;`;
  $('t-lo').innerHTML = `${whole(T.low)}&deg;`; $('t-hi').innerHTML = `${whole(T.high)}&deg;`;
  $('t-lot').textContent = T.low_time; $('t-hit').textContent = T.high_time;
  const span = Math.max(1, (T.high ?? 0) - (T.low ?? 0));
  $('t-dot').style.left = (Math.max(0, Math.min(1, ((T.now ?? 0) - (T.low ?? 0)) / span)) * 100) + '%';
  $('t-hr').innerHTML = T.per_hour == null ? '' : `${sgn(T.per_hour)}&deg;/hr`;
  $('t-hum').textContent = T.humidity == null ? '--' : `${T.humidity}%`;
  $('t-dew').innerHTML = `${whole(T.dew)}&deg;`;
  $('s-uv').textContent = S.uv == null ? '--' : Math.round(S.uv);
  $('s-uvl').textContent = S.uv_level; $('s-uvl').style.background = UVCOLOR[S.uv_level] || '#ffe600';
  fitTemp();
  // wind
  drawWind(Wd);
  $('w-gust').textContent = fx(Wd.gust); $('w-max').textContent = fx(Wd.max_gust);
  // rain + pressure + lightning
  $('r-today').textContent = `${fx(R.today, 2)}"`;
  $('r-sub').innerHTML = `Month ${fx(R.month, 2)}" &middot; Year ${fx(R.year, 1)}"`;
  $('b-now').textContent = fx(B.now, 2); $('b-tw').textContent = B.trend_word || '';
  $('b-out').innerHTML = B.outlook ? '&middot; ' + B.outlook : '';
  if (window.BX) { BX.W = W; if (BX.kind) bxFill(); }
  const L = W.lightning;
  if (L && L.count) {
    $('r-state').innerHTML = `<span class="lightning">&#9889; ${L.count} strike${L.count === 1 ? '' : 's'} today` +
      (L.miles != null ? ` &middot; last ${L.miles} mi` : '') + '</span>';
  } else $('r-state').innerHTML = R.raining ? `<span class="blue">Raining ${fx(R.rate, 2)} in/hr</span>` : 'Currently dry';
  // sun
  const hm = t => (t || '').split(' ');
  const [rt, rm] = hm(S.sunrise), [st, sm] = hm(S.sunset);
  $('s-rise').textContent = rt || '--'; $('s-risem').textContent = rm || '';
  $('s-set').textContent = st || '--'; $('s-setm').textContent = sm || '';
  $('s-tag').textContent = S.left_to ? `${S.left_to} in ${S.left_hrs}h ${S.left_mins}m` : '';
  $('s-tag').className = 'tag' + (S.left_to === 'Sunrise' ? ' night' : '');
  $('s-len').textContent = S.noon ? `${S.day_hrs}h ${S.day_mins}m` : '';
  $('s-noon').textContent = S.noon ? `Noon ${S.noon.replace(/ [AP]M$/, '')}` : '';
  drawSun(S, W.is_day);
  // next 5 days (always Open-Meteo)
  const D = W.days || [];
  $('w-days').innerHTML = D.length ? D.map(d => `<div class="wx-day bx-tap" data-pop="day:${d.date}"><span class="bx-i">i</span><div class="d">${d.day}</div>
      <svg viewBox="0 0 100 100">${skyIcon(d.group, true)}</svg>
      <div class="t"><span class="red">${whole(d.high)}&deg;</span> <span class="blue">${whole(d.low)}&deg;</span></div>
      <div class="r"><span class="blue">&#128167;${d.rain_chance ?? '--'}%</span><span>${d.wind == null ? '' : d.wind + ' ' + d.wind_dir}</span></div></div>`).join('')
    : '<div class="wx-fcnone">Forecast not available right now</div>';
  // where the readings come from
  const st2 = W.station || {};
  const age = m => m < 90 ? `${m} min` : m < 2880 ? `${Math.round(m / 60)} hr` : `${Math.round(m / 1440)} days`;
  let txt, cls;
  const brand = st2.brand && st2.brand !== 'Station' ? st2.brand : 'Weather station';
  if (st2.fresh) { txt = brand === 'Tempest' ? 'Tempest Live - STB' : `${brand} live &middot; ${W.place}`; cls = 'ok'; }
  else if (st2.seen) { txt = `${brand} offline ${age(st2.age_min || 0)} &middot; Open-Meteo &middot; ${W.place}`; cls = 'warn'; }
  else { txt = `Open-Meteo estimates &middot; ${W.place}`; cls = 'info'; }
  $('w-place').innerHTML = `<i class="dot ${cls}"></i>${txt}`;
}
function tickClock() {
  const d = new Date();
  $('c-date').textContent = d.toLocaleDateString([], {weekday:'short', month:'short', day:'numeric'});
  $('c-time').textContent = d.toLocaleTimeString([], {hour:'numeric', minute:'2-digit'});
  if (d.getMinutes() !== tickClock.min) { tickClock.min = d.getMinutes(); renderMoon(d); }
}
// Moon phases: dates of new, first quarter, full and last quarter moons from Meeus,
// "Astronomical Algorithms" ch. 49 (main correction terms; good to a few minutes).
const MOON_NAMES = ['New Moon', 'First Quarter', 'Full Moon', 'Last Quarter'];
function moonEvent(k) {     // k = lunation number + 0, .25, .5 or .75; returns a Date
  const r = Math.PI / 180, T = k / 1236.85, E = 1 - 0.002516 * T, q = Math.round((k - Math.floor(k)) * 4) % 4;
  const M = (2.5534 + 29.1053567 * k) * r, Mp = (201.5643 + 385.81693528 * k) * r, F = (160.7108 + 390.67050284 * k) * r;
  let jde = 2451550.09766 + 29.530588861 * k + 0.00015437 * T * T, c;
  if (q === 0) c = -0.4072 * Math.sin(Mp) + 0.17241 * E * Math.sin(M) + 0.01608 * Math.sin(2 * Mp) + 0.01039 * Math.sin(2 * F)
                   + 0.00739 * E * Math.sin(Mp - M) - 0.00514 * E * Math.sin(Mp + M) + 0.00208 * E * E * Math.sin(2 * M);
  else if (q === 2) c = -0.40614 * Math.sin(Mp) + 0.17302 * E * Math.sin(M) + 0.01614 * Math.sin(2 * Mp) + 0.01043 * Math.sin(2 * F)
                   + 0.00734 * E * Math.sin(Mp - M) - 0.00515 * E * Math.sin(Mp + M) + 0.00209 * E * E * Math.sin(2 * M);
  else {
    c = -0.62801 * Math.sin(Mp) + 0.17172 * E * Math.sin(M) - 0.01183 * E * Math.sin(Mp + M) + 0.00862 * Math.sin(2 * Mp)
        + 0.00804 * Math.sin(2 * F) + 0.00454 * E * Math.sin(Mp - M) + 0.00204 * E * E * Math.sin(2 * M);
    const w = 0.00306 - 0.00038 * E * Math.cos(M) + 0.00026 * Math.cos(Mp) - 0.00002 * Math.cos(Mp - M)
              + 0.00002 * Math.cos(Mp + M) + 0.00002 * Math.cos(2 * F);
    c += q === 1 ? w : -w;
  }
  return {q, when: new Date((jde + c - 2440587.5) * 864e5)};
}
let moonN = 0;
function moonIcon(p) {   // drawn moon for cycle position p (0 new, .25 first quarter, .5 full, .75 last quarter)
  const id = 'mn' + (++moonN), k = Math.cos(2 * Math.PI * p), rx = Math.abs(k) * 48;
  const wax = p < .5, gib = k < 0;
  const lit = wax ? `M50,2 A48,48 0 0 1 50,98 A${rx},48 0 0 ${gib ? 1 : 0} 50,2Z`
                  : `M50,2 A48,48 0 0 0 50,98 A${rx},48 0 0 ${gib ? 0 : 1} 50,2Z`;
  const craters = [[34,36,16,12,-20],[60,30,11,8,15],[58,60,15,11,30],[30,66,9,7,0],[74,48,7,9,0],[46,82,8,5,10],[44,50,5,4,0]]   // dark "seas"
    .map(([x, y, a, b, r]) => `<ellipse cx="${x}" cy="${y}" rx="${a}" ry="${b}" transform="rotate(${r} ${x} ${y})" fill="#a99d78" opacity=".38"/>`).join('');
  return `<svg class="mi" viewBox="0 0 100 100"><defs>
    <radialGradient id="${id}g" cx=".4" cy=".35" r=".7"><stop offset="0" stop-color="#fbf6e2"/><stop offset=".7" stop-color="#e4dab4"/><stop offset="1" stop-color="#c7bb92"/></radialGradient>
    <clipPath id="${id}c"><path d="${lit}"/></clipPath></defs>
    <circle cx="50" cy="50" r="48" fill="#262c38"/>
    <g opacity=".35">${craters}</g>
    <g clip-path="url(#${id}c)"><circle cx="50" cy="50" r="48" fill="url(#${id}g)"/>${craters}</g>
    <circle cx="50" cy="50" r="48" fill="none" stroke="#5a6478" stroke-width="1.5"/></svg>`;
}
function moonPhase(now) {   // phase today: {age (days), pos (0-1 in cycle), lit (%), name, next (next 4 phase changes)}
  const k0 = Math.floor((now.getFullYear() + now.getMonth() / 12 - 2000) * 12.3685) - 2, ev = [];
  for (let k = k0; k < k0 + 5; k++) for (let q = 0; q < 4; q++) ev.push(moonEvent(k + q / 4));
  ev.sort((a, b) => a.when - b.when);
  const past = ev.filter(e => e.when <= now), next = ev.filter(e => e.when > now).slice(0, 4);
  const lastNew = past.filter(e => e.q === 0).pop(), prev = past[past.length - 1];
  const age = lastNew ? (now - lastNew.when) / 864e5 : 0, pos = age / 29.530588853;
  const lit = Math.round((1 - Math.cos(2 * Math.PI * pos)) / 2 * 100);
  // name: the phase itself within a day of it, otherwise waxing/waning crescent/gibbous
  const near = [prev, next[0]].find(e => e && Math.abs(e.when - now) < 864e5);
  const between = ['Waxing Crescent', 'Waxing Gibbous', 'Waning Gibbous', 'Waning Crescent'];
  return {age, pos, lit, next, name: near ? MOON_NAMES[near.q] : between[prev ? prev.q : 0]};
}
function renderMoon(now) {
  const P = moonPhase(now), fmt = d => d.toLocaleDateString([], {month:'short', day:'numeric'});
  $('w-moon').innerHTML = `<div class="cur"><span class="e">${moonIcon(P.pos)}</span> <b>${P.name}</b><small>${P.lit}% lit</small></div>` +
    P.next.map(e => `<div class="nx"><div class="e">${moonIcon(e.q / 4)}</div><div class="n">${MOON_NAMES[e.q]}</div><div class="d">${fmt(e.when)}</div></div>`).join('');
  renderMetarMoon(now, P);
}
// Moon height above the horizon at the house (low-precision lunar position, as in the suncalc library;
// good to a few minutes for rise and set times).
const MOON_LAT = __RLAT__, MOON_LON = __RLON__;
function moonAlt(t) {   // degrees above the horizon at time t (ms)
  const r = Math.PI / 180, d = t / 864e5 - 10957.5, e = r * 23.4397;
  const L = r * (218.316 + 13.176396 * d), M = r * (134.963 + 13.064993 * d), F = r * (93.272 + 13.22935 * d);
  const l = L + r * 6.289 * Math.sin(M), b = r * 5.128 * Math.sin(F);
  const ra = Math.atan2(Math.sin(l) * Math.cos(e) - Math.tan(b) * Math.sin(e), Math.cos(l));
  const dec = Math.asin(Math.sin(b) * Math.cos(e) + Math.cos(b) * Math.sin(e) * Math.sin(l));
  const H = r * (280.16 + 360.9856235 * d) + r * MOON_LON - ra, phi = r * MOON_LAT;
  return Math.asin(Math.sin(phi) * Math.sin(dec) + Math.cos(phi) * Math.cos(dec) * Math.cos(H)) / r;
}
function moonRiseSet(now) {   // {up: is it up now, rise, set: the next rise and set within 36 hours}
  const H0 = 0.133, step = 6e5, t0 = now.getTime(), out = {up: moonAlt(t0) > H0, rise: null, set: null};
  let a0 = moonAlt(t0) - H0;
  for (let t = t0 + step; t <= t0 + 36 * 36e5 && !(out.rise && out.set); t += step) {
    const a1 = moonAlt(t) - H0;
    if (a0 <= 0 && a1 > 0 && !out.rise) out.rise = new Date(t - step * a1 / (a1 - a0));
    if (a0 > 0 && a1 <= 0 && !out.set) out.set = new Date(t - step * a1 / (a1 - a0));
    a0 = a1;
  }
  return out;
}
function renderMetarMoon(now, P) {   // METAR screen: % lit, and whether the moon is up for night flying
  if (!$('m-moon')) return;
  const S = moonRiseSet(now), wax = P.pos < .5 ? 'waxing' : 'waning';
  const tm = d => d ? d.toLocaleTimeString([], {hour:'numeric', minute:'2-digit'}) : '--';
  $('m-moon').innerHTML = `${moonIcon(P.pos)}${P.lit}% <small>${P.lit >= 99 || P.lit <= 1 ? P.name.toLowerCase() : wax}</small>`;
  const first = S.up ? ['Sets', S.set] : ['Rises', S.rise], second = S.up ? ['rises', S.rise] : ['sets', S.set];
  $('m-moonup').className = S.up ? 'up' : 'down';
  $('m-moonup').textContent = S.up ? 'Moon up now' : 'Moon down';
  $('m-moonrs').innerHTML = `${first[0]} ${tm(first[1])} &middot; ${second[0]} ${tm(second[1])}`;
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
                    ` OR (STATE_NAME = 'West Virginia' AND PLACE_NAME = 'Charleston')) AND PLACE_NAME NOT IN ('Lexington-Fayette', 'Hampton', 'Chesapeake', 'Winston-Salem', 'High Point', 'Cary', 'Concord')`;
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

// ---------------------------------------------------------------- Weather pop-ups
// Tap Barometer, Rain, Humidity or Dew point (the ones with the small (i)) for a pop-up that explains it,
// or the current temperature or a forecast day for its hour-by-hour weather.
// Tap anywhere to close; it also closes by itself after a minute or when the screen changes.
var BX = {W: null, kind: null, t: null};   // var: show() can run before this line
function bxFill() {
  const W = BX.W || {};
  const [title, html] = bxPop(BX.kind, W);
  $('bx-title').textContent = title; $('bx-body').innerHTML = html;
  $('bx-pop').classList.toggle('wide', BX.kind === 'now' || BX.kind.startsWith('day:'));
}
function bxOpen(kind) { BX.kind = kind; bxFill(); $('bx-back').classList.add('show'); clearTimeout(BX.t); BX.t = setTimeout(bxClose, 60000); }
function bxClose() { if (!BX) return; BX.kind = null; clearTimeout(BX.t); $('bx-back').classList.remove('show'); }
document.querySelectorAll('.bx-tap').forEach(t => t.addEventListener('click', e => { e.stopPropagation(); bxOpen(t.dataset.pop); touched(); }));
$('w-days').addEventListener('click', e => { const c = e.target.closest('[data-pop]'); if (!c) return; e.stopPropagation(); bxOpen(c.dataset.pop); touched(); });
$('bx-back').addEventListener('click', e => { e.stopPropagation(); bxClose(); });

// ---------------------------------------------------------------- exit to desktop
// Press and hold anywhere, on any screen, for 3 seconds to close the display and show the Pi desktop.
// Nothing shows for the first half second, so normal taps never see it. Moving the finger
// (a swipe) or a second finger cancels it. The iPad has no Pi desktop to go to, so it's off there.
document.addEventListener('contextmenu', e => e.preventDefault());   // no right-click menu from a long press
(() => {
  if (ON_TABLET) return;
  const HOLD_MS = 3000, SHOW_MS = 500, el = $('exithold'), ring = $('exitring');
  let t = null, tShow = null, pid = null, sx = 0, sy = 0;
  const cancel = () => {
    clearTimeout(t); clearTimeout(tShow); t = tShow = pid = null;
    el.classList.remove('on'); ring.style.transition = 'none'; ring.style.strokeDashoffset = 132;
  };
  document.addEventListener('pointerdown', e => {
    if (pid !== null) { cancel(); return; }          // second finger: not a hold
    pid = e.pointerId; sx = e.clientX; sy = e.clientY;
    el.style.left = sx + 'px'; el.style.top = sy + 'px';
    tShow = setTimeout(() => {                       // start showing the ring after half a second
      el.classList.add('on'); ring.getBoundingClientRect();
      ring.style.transition = `stroke-dashoffset ${(HOLD_MS - SHOW_MS) / 1000}s linear`; ring.style.strokeDashoffset = 0;
    }, SHOW_MS);
    t = setTimeout(() => { cancel(); fetch('/api/exit-kiosk', {method: 'POST'}); }, HOLD_MS);
  }, true);
  document.addEventListener('pointermove', e => {
    if (e.pointerId === pid && Math.hypot(e.clientX - sx, e.clientY - sy) > window.innerHeight * 0.04) cancel();
  }, true);
  ['pointerup', 'pointercancel'].forEach(ev => document.addEventListener(ev, e => { if (e.pointerId === pid) cancel(); }, true));
  window.addEventListener('blur', cancel);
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
  const r = Math.min(innerHeight * .0117, (y - y2) / 2), a = innerHeight * 0.012;
  w.innerHTML = `<path d="M${x1} ${y} H${x2 - r} Q${x2} ${y} ${x2} ${y - r} V${y2 + innerHeight / 200}" fill="none" stroke="#7d8db0" stroke-width="${innerHeight / 400}"/>` +
    `<path d="M${x2 - a} ${y2 + a + innerHeight / 200} L${x2} ${y2 + innerHeight / 200} L${x2 + a} ${y2 + a + innerHeight / 200}" fill="none" stroke="#7d8db0" stroke-width="${innerHeight / 400}"/>`;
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
  $('fl-net').className = 'v' + (f.net_cfs > 0 ? ' fl-green' : f.net_cfs < 0 ? ' fl-red' : '');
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
// ---------------------------------------------------------------- lake map screen
// Drawn on a fixed 1920x1200 stage (the display's size) and scaled to fit, so the cards can sit at
// set spots around the lake. Base map: USGS National Map lake outlines and main roads, in our colors.
var LM = {data: {}, flow: {}, built: false, popKey: null, popT: null};
const LM_W = 1920, LM_H = 1200, LM_LAT = 37.118, LM_LON = -79.672;
const LM_RES = 156543.03392 / 2 ** 13 / 0.6;           // meters per stage pixel: the whole lake, top to bottom
const LM_DAM = [__DAMLAT__, __DAMLON__], LM_HOME = [__RLAT__, __RLON__];
function lmUpd(u) {   // "10/22/2026 4:43 PM" -> "Prices updated Oct 22" (year added if it isn't this year)
  const m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})/.exec(u || '');
  if (!m) return u ? 'Prices updated ' + u.split(' ')[0] : '';
  const d = new Date(+m[3], m[1] - 1, +m[2]), now = new Date();
  const opt = {month: 'short', day: 'numeric'};
  if (d.getFullYear() !== now.getFullYear()) opt.year = 'numeric';
  return 'Prices updated ' + d.toLocaleDateString('en-US', opt);
}
const LM_GAS = '<svg viewBox="0 0 24 24"><path fill="currentColor" d="M4 3h9a1 1 0 0 1 1 1v8h1.5A2.5 2.5 0 0 1 18 14.5V18a1 1 0 0 0 2 0V9.4l-2.7-2.7 1.4-1.4 3 3c.2.2.3.4.3.7V18a3 3 0 0 1-6 0v-3.5a.5.5 0 0 0-.5-.5H14v6h1v2H2v-2h1V4a1 1 0 0 1 1-1zm1 2v5h7V5H5z"/></svg>';
const LM_DAMICON = '<svg viewBox="0 0 24 24"><path fill="currentColor" d="M3 4h4l3 16H3V4zm6 0h12v3H9.6L9 4zm1.2 5H21v3H10.8l-.6-3zm1 5H21v3h-9.2l-.6-3z"/><path fill="currentColor" opacity=".6" d="M14 20c1.3 0 1.3-1 2.6-1s1.3 1 2.6 1 1.3-1 2.6-1v2c-1.3 0-1.3 1-2.6 1s-1.3-1-2.6-1-1.3 1-2.6 1-1.3-1-2.6-1v-2c1.3 0 1.3 1 2.6 1z"/></svg>';
// where each card or boat picture sits, as an offset from its pin (stage pixels)
const LM_CARDS = {'Indian Point Marina': [-420, -185], 'Bridgewater Marina': [95, -190]};
const LM_BOATS = {hotdog: {w: 230, dx: -260, dy: 110}, icecream: {w: 250, dx: 130, dy: -150}};
function lmXY(lat, lon) {
  const [cx, cy] = merc(LM_LAT, LM_LON), [px, py] = merc(lat, lon);
  return [LM_W / 2 + (px - cx) / LM_RES, LM_H / 2 - (py - cy) / LM_RES];
}
function lmFit() {
  const k = Math.min(innerWidth / LM_W, innerHeight / LM_H);
  $('lm-stage').style.transform = `scale(${k}) translate(-50%, -50%)`;
}
function lmBuild() {
  if (LM.built) return;
  LM.built = true;
  $('lm-water').src = '/lakemap/water.png';   // saved in lakewatch.py (LAKEMAP_BASE)
  $('lm-roads').src = '/lakemap/roads.png';
  $('lm-lg-gas').innerHTML = LM_GAS; $('lm-lg-dam').innerHTML = LM_DAMICON;
}
function lmShow() { lmFit(); lmBuild(); renderLakeMap(); }
const lmClamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const lmEsc = t => String(t == null ? '' : t).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
function lmSeen(iso) {
  if (!iso) return '--';
  const d = new Date(iso), now = new Date();
  const o = {month: 'short', day: 'numeric'};
  if (d.getFullYear() !== now.getFullYear()) o.year = 'numeric';
  return d.toLocaleDateString([], o) + ', ' + d.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
}
const lmHits = r => LM.taken.some(t => r[0] < t[0] + t[2] && t[0] < r[0] + r[2] && r[1] < t[1] + t[3] && t[1] < r[1] + r[3]);
function renderLakeMap() {
  if (!LM.built || SCREENS[idx] !== 'lakemap') return;   // cards are measured, so only while showing
  const D = LM.data || {}, F = LM.flow || {};
  let lines = '', marks = '';
  const line = (x1, y1, x2, y2) => { lines += `<line x1="${x1.toFixed(0)}" y1="${y1.toFixed(0)}" x2="${x2.toFixed(0)}" y2="${y2.toFixed(0)}"/>`; };
  // house
  const [hx, hy] = lmXY(LM_HOME[0], LM_HOME[1]);
  marks += `<div class="lm-home" style="left:${hx}px;top:${hy}px"></div><div class="lm-homel" style="left:${hx + 16}px;top:${hy - 14}px">${lmEsc(RADAR.label)}</div>`;
  // Cards size themselves to their text (the Pi's fonts are wider than a laptop's). Each one is placed
  // after it's drawn: a card to the left of its pin keeps its right edge put, one to the right its left edge.
  const cards = [];
  (D.marinas || []).forEach((m, i) => {
    if (m.lat == null) return;
    const [x, y] = lmXY(m.lat, m.lon), off = LM_CARDS[m.name] || [40, -100 - i * 40];
    const rows = (m.prices || []).map(p => `<div class="lm-pr"><span>${lmEsc(p.grade.replace(/ ?10% Ethanol/i, ' E10'))}</span><b>$${p.price.toFixed(2)}</b></div>`).join('') ||
      '<div class="lm-pr"><span>No price listed</span><b>--</b></div>';
    const upd = lmUpd(m.updated);
    cards.push({x, y, left: off[0] < 0, ex: off[0] < 0 ? x + off[0] + 300 : x + off[0], ey: y + off[1],
      html: `<div class="lm-pin" style="left:${x}px;top:${y}px"></div>
      <div class="lm-card"><div class="lm-hd"><span class="lm-ic">${LM_GAS}</span>
      <div><div class="lm-nm">${lmEsc(m.name)}</div><div class="lm-sb">${lmEsc(upd)}</div></div></div>${rows}</div>`});
  });
  // dam: net flow, green when the lakes are gaining water, red when they're losing it
  const [dx, dy] = lmXY(LM_DAM[0], LM_DAM[1]), net = F.net_cfs;
  const col = net > 0 ? '#5cd18a' : net < 0 ? '#ff6b5b' : '#9db3c7';
  const fmt = v => v == null ? '--' : Math.round(v).toLocaleString();
  cards.push({x: dx, y: dy, left: false, ex: dx + 90, ey: dy - 230,
    html: `<div class="lm-pin" style="left:${dx}px;top:${dy}px;background:${col}"></div>
    <div class="lm-card lm-dam"><div class="lm-hd"><span class="lm-ic" style="background:${col};color:#fff">${LM_DAMICON}</span>
    <div><div class="lm-nm">Smith Mtn Dam</div><div class="lm-sb">Net flow${net == null ? '' : net > 0 ? ' &middot; lake filling' : net < 0 ? ' &middot; lake dropping' : ' &middot; steady'}</div></div></div>
    <div class="v" style="color:${col}">${net == null ? '--' : (net > 0 ? '+' : net < 0 ? '&minus;' : '') + fmt(Math.abs(net))}<small>cfs</small></div>
    <div class="lm-sb" style="margin-top:6px">Inflow ${fmt(F.inflow_cfs)} &middot; Outflow ${fmt(F.lee_out_cfs)} cfs</div></div>`});
  $('lm-lg-dam').style.background = col;
  $('lm-marks').innerHTML = marks + cards.map(c => c.html).join('');
  const box = el => [el.offsetLeft, el.offsetTop, el.offsetWidth, el.offsetHeight];
  LM.taken = [box($('lm-title')), box($('lm-legend')), [700, 1130, 520, 60]];   // title, legend, page dots
  [...$('lm-marks').querySelectorAll('.lm-card')].forEach((el, i) => {
    const c = cards[i], w = el.offsetWidth, h = el.offsetHeight;
    const cx = lmClamp(c.left ? c.ex - w : c.ex, 20, LM_W - w - 20), cy = lmClamp(c.ey, 150, LM_H - h - 90);
    el.style.left = cx + 'px'; el.style.top = cy + 'px';
    line(c.x, c.y, cx + (cx + w / 2 < c.x ? w : 0), lmClamp(c.y, cy + 20, cy + h - 20));
    LM.taken.push([cx, cy, w, h]);
  });
  // food boats: Michael's pictures, with a pin at the GPS position. The picture goes at its usual spot
  // when that's clear, otherwise at the first spot around the pin that doesn't cover a card or the other boat.
  let boats = '';
  (D.boats || []).forEach(b => {
    const [x, y] = lmXY(b.lat, b.lon), c = LM_BOATS[b.key] || {w: 220, dx: 30, dy: -160}, h = c.w * 0.62 + 40;
    const tries = [[c.dx, c.dy], [40, -h - 40], [-c.w - 40, -h - 40], [40, 50], [-c.w - 40, 50], [80, -h / 2], [-c.w - 80, -h / 2]];
    let pos = null;
    for (const [ox, oy] of tries) {
      const r = [lmClamp(x + ox, 20, LM_W - c.w - 20), lmClamp(y + oy, 150, LM_H - h - 20), c.w, h];
      if (!pos) pos = r;
      if (!lmHits(r)) { pos = r; break; }
    }
    LM.taken.push(pos);
    const [bx, by] = pos;
    line(x, y, bx + c.w / 2, by + h / 2);
    boats += `<div class="lm-bpin${b.on_water ? ' on' : ''}" style="left:${x}px;top:${y}px"></div>
      <div class="lm-boat" data-k="${lmEsc(b.key || b.name)}" style="left:${bx}px;top:${by}px;width:${c.w}px">
      ${b.key ? `<img src="/lakemap/${b.key}.webp" alt="">` : ''}<div class="lm-bl">${lmEsc(b.name)}</div></div>`;
  });
  $('lm-marks').insertAdjacentHTML('beforeend', boats);
  $('lm-lines').innerHTML = lines;
  const err = D.error ? 'SML+ not answering, showing the last data' : (!D.marinas && !D.boats ? 'Waiting for SML+ data' : '');
  $('lm-err').textContent = err; $('lm-err').style.display = err ? 'block' : 'none';
  if (LM.popKey) lmPop(LM.popKey, true);
}
function lmPop(k, keep) {
  const b = (LM.data.boats || []).find(x => (x.key || x.name) === k), el = document.querySelector(`.lm-boat[data-k="${k}"]`);
  if (!b || !el) return lmHidePop();
  LM.popKey = k;
  const p = $('lm-pop');
  p.className = b.on_water ? 'on' : '';
  p.innerHTML = `<div class="lm-nm">${lmEsc(b.name)}</div><div class="st">${b.on_water ? 'On the water' : 'Off the water'}</div>
    <div class="lm-kv"><span>Position</span><b>${b.lat.toFixed(5)}, ${b.lon.toFixed(5)}</b></div>
    <div class="lm-kv"><span>Last seen</span><b>${lmSeen(b.seen)}</b></div>` +
    (b.battery ? `<div class="lm-kv"><span>Tracker battery</span><b>${lmEsc(b.battery)}</b></div>` : '');
  p.style.display = 'block';
  const bx = el.offsetLeft, by = el.offsetTop, bw = el.offsetWidth, bh = el.offsetHeight, pw = p.offsetWidth + 10, ph = p.offsetHeight + 10;
  const tries = [[bx - 20, by + bh + 50], [bx + bw + 20, by], [bx - pw, by], [bx - 20, by - ph - 10], [bx + bw + 20, by + bh - ph]];
  let pos = null;
  for (const [x, y] of tries) {
    const r = [lmClamp(x, 20, LM_W - pw), lmClamp(y, 20, LM_H - ph - 20), pw, ph];
    if (!pos) pos = r;
    if (!lmHits(r)) { pos = r; break; }
  }
  p.style.left = pos[0] + 'px'; p.style.top = pos[1] + 'px';
  if (!keep) { clearTimeout(LM.popT); LM.popT = setTimeout(lmHidePop, 30000); }
}
function lmHidePop() { LM.popKey = null; clearTimeout(LM.popT); if ($('lm-pop')) $('lm-pop').style.display = 'none'; }
$('lm-marks').addEventListener('click', e => {
  const b = e.target.closest('.lm-boat');
  if (!b) return;
  e.stopPropagation(); touched();
  if (LM.popKey === b.dataset.k) lmHidePop(); else lmPop(b.dataset.k);
});
$('lm-pop').addEventListener('click', e => { e.stopPropagation(); lmHidePop(); });
$('s-lakemap').addEventListener('click', () => lmHidePop());
window.addEventListener('resize', () => { if (SCREENS[idx] === 'lakemap') lmFit(); });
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
      $('t-lake').innerHTML = ageH > 24 * 7 ? '--' : whole(s.water_temp_f) + '&deg;';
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
    try { LM.data = s.lakemap || {}; LM.flow = s.flow || {}; renderLakeMap(); } catch (e) { console.log('lakemap', e); }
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
const ALERT = {nm: __ALERTNM__, heli: __ALERTHELI__, mil: __ALERTMIL__, quiet: __ALERTQUIET__};
var tSeen = {};                                   // hex -> time it was acknowledged (kept across page reloads)
try { tSeen = JSON.parse(localStorage.getItem('lw-seen') || '{}'); } catch (e) {}
const alerting = a => ALERT.nm > 0 && a.alt !== 'ground' && a.alt != null && a.dist <= ALERT.nm &&
                      ((ALERT.heli && isHeli(a)) || (ALERT.mil && a.kind === 'military'));
const unseen = a => !(tSeen[a.hex] && Date.now() - tSeen[a.hex] < ALERT.quiet * 60e3);
const markSeen = a => { const h = typeof a === 'string' ? a : a && a.hex; if (!h) return; tSeen[h] = Date.now();
  for (const k in tSeen) if (Date.now() - tSeen[k] > 6 * 3600e3) delete tSeen[k];
  try { localStorage.setItem('lw-seen', JSON.stringify(tSeen)); } catch (e) {} };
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
__MILICONS__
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
    svg += `<g transform="translate(${x},${y})"><circle r="${.9 * H}" fill="none" stroke="#8fe3ff" stroke-width="${H / 4}"/>` +
           `<line x1="${-1.5 * H}" x2="${1.5 * H}" stroke="#8fe3ff" stroke-width="${H / 4}" transform="rotate(-35)"/>` +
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
    svg += `<polyline points="${pts}" fill="none" stroke="${altColor(a.alt)}" stroke-width="${(on ? 4 : 2.5) * H / 12}" stroke-opacity="${on ? .95 : .5}" stroke-linejoin="round"/>`;
  });
  shown.slice().reverse().forEach(a => {
    const [lat, lon] = tNow(a), [x, y] = g.xy(lat, lon);
    if (x < -40 || y < -40 || x > g.W + 40 || y > g.H + 40) return;
    const col = a.emergency ? '#ff2a2a' : altColor(a.alt), sel = a.hex === tSel, sc = (sel ? 1.25 : 1) * H / 11;
    const heli = isHeli(a);
    svg += `<g class="ac${a.emergency ? ' emerg' : ''}" data-hex="${a.hex}" opacity="${tMatch(a) || sel || a.emergency ? 1 : .3}" transform="translate(${x.toFixed(1)},${y.toFixed(1)})">` +
      `<circle r="${4 * H}" fill="transparent"/>` +
      (sel ? `<circle class="sel-ring" r="${3.2 * H}"/>` : '') +
      (milKind(a) ? `<g transform="rotate(${a.trk || 0}) scale(${sc * 1.25})">${milSvg(milKind(a), col, a.alt !== 'ground', '#000', '#f2f6fa')}</g>`
      : isChinook(a) ? `<g transform="rotate(${a.trk || 0}) scale(${sc * 1.25 * 1.15})">${chinookSvg(col, a.alt !== 'ground', '#000', '#f2f6fa')}</g>`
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

function fitTemp() {   // shrink the outdoor number until the icon, number and words fit in the box
  const el = $('t-now'), row = el && el.parentNode;
  if (!row || !row.clientWidth) return;
  el.style.fontSize = '';
  let fs = parseFloat(getComputedStyle(el).fontSize);
  while (row.scrollWidth > row.clientWidth + 1 && fs > 30) { fs *= 0.95; el.style.fontSize = fs + 'px'; }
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
  // tap the banner to highlight that aircraft on the map and open its card
  const tapHint = a => a.hex === tSel ? '' : '<span class="tap">TAP FOR INFO ›</span>';
  if (em) { al.className = 'tbox emerg'; al.dataset.hex = em.hex; al.innerHTML = esc(`⚠ EMERGENCY ${em.squawk ? 'SQUAWK ' + em.squawk : ''} · ${nameOf(em)} · ${nmTxt(em.dist)} NM ${cmp16(em.brg)}`) + tapHint(em); }
  else if (over) { al.className = 'tbox over'; al.dataset.hex = over.hex; al.innerHTML = esc(`✈ Overhead now: ${nameOf(over)} · ${fmtAlt(over.alt)} · ${nmTxt(over.dist)} NM`) + tapHint(over); }
  else { al.className = 'tbox'; al.dataset.hex = ''; }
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
        : `<div class="droute none">${'loading' in d ? 'Looking up the route…' : r && r.unmatched ? "Today's route isn't on file" : p.squawk === '1200' ? 'VFR flight · no flight plan filed'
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
$('t-alert').addEventListener('click', e => {
  const hex = e.currentTarget.dataset.hex; if (!hex) return;
  e.stopPropagation(); touched();
  if (tData && tData.aircraft.some(p => p.hex === hex)) { tSelect(hex); const t = e.currentTarget.querySelector('.tap'); if (t) t.remove(); }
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
  if (SCREENS[idx] === 'traffic' || !list.length) { box.classList.remove('show'); box.dataset.hex = ''; box.style.top = ''; return; }
  const a = list[0], heli = isHeli(a), mil = a.kind === 'military';
  const fg = mil ? '#fff' : '#111', bg = mil ? '#4b5320' : '#ffd400';   // military olive drab, helicopters yellow
  box.classList.toggle('mil', mil); box.classList.toggle('heli', !mil);
  box.dataset.hex = a.hex;
  $('ap-icon').innerHTML = milKind(a) ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0})">${milSvg(milKind(a), fg, true, bg, fg, true)}</g></svg>`
    : isChinook(a) ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0}) scale(1.2)">${chinookSvg(fg, true, bg, fg)}</g></svg>`
    : heli
    ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0})"><path d="${HELI_BODY}" fill="${fg}" transform="scale(1.5)"/>` +
      `<g transform="translate(0,-3)"><g class="rotor"><path d="M-20,-1.6 L20,-1.6 L20,1.6 L-20,1.6 Z M-1.6,-20 L1.6,-20 L1.6,20 L-1.6,20 Z" fill="${fg}"/></g></g></g></svg>`
    : `<svg viewBox="-24 -24 48 48"><circle r="21" fill="none" stroke="${fg}" stroke-width="3"/>` +
      `<path d="M0,-17 L4,-5.5 L16.2,-5.3 L6.5,2 L10,13.8 L0,6.8 L-10,13.8 L-6.5,2 L-16.2,-5.3 L-4,-5.5 Z" fill="${fg}"/></svg>`;
  $('ap-title').textContent = (mil && heli ? 'MILITARY HELICOPTER' : heli ? 'HELICOPTER' : 'MILITARY AIRCRAFT') + ' NEARBY';
  $('ap-title').classList.toggle('long', mil && heli);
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
    $('ap-arrow').innerHTML = `<svg viewBox="-24 -24 48 48"><circle r="22" fill="rgba(0,0,0,${mil ? .25 : .08})" stroke="${fg}" stroke-width="2"/>` +
      `<text y="-14.5" text-anchor="middle" font-size="7" font-weight="700" fill="${fg}">N</text>` +
      `<path d="M0,-15 L8,8 L0,3 L-8,8 Z" fill="${fg}" transform="rotate(${a.trk})"/></svg>`;
    $('ap-hdg').textContent = `Heading ${cmp16(a.trk)}`;
    $('ap-rel').textContent = off < 45 ? `\u25B6 Toward ${TRAF.label}` : off > 135 ? `Moving away from ${TRAF.label}` : `Passing by ${TRAF.label}`;
    $('alert-pop').querySelector('.ap-dir').style.display = '';
  } else $('alert-pop').querySelector('.ap-dir').style.display = 'none';
  box.classList.add('show'); wxStack();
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
  markSeen(hex);   // tapped or closed: quiet for this aircraft, even if it just dropped off the list
  if (e.target.closest('#ap-x')) { checkAlerts(); return; }
  if (!a) return;
  show(SCREENS.indexOf('traffic'));
  if (tRange < a.dist) { tRange = T_RANGES.find(r => r >= a.dist) || 50; tLayout(); }
  tSelect(hex);
});

// ---- weather warnings (NWS + weather station): red pop-up on every screen until tapped or closed,
//      then a small red badge in the corner until the warning ends
var wxLabel = TRAF.label;
__WXJS__
var wxList = [], wxSeen = {};          // key -> time closed or tapped (kept across reloads; a warning stays closed)
try { wxSeen = JSON.parse(localStorage.getItem('lw-wxseen') || '{}'); } catch (e) {}
const wxMark = k => { wxSeen[k] = Date.now(); for (const x in wxSeen) if (Date.now() - wxSeen[x] > 4 * 86400e3 && !wxList.some(a => a.key === x)) delete wxSeen[x];
  try { localStorage.setItem('lw-wxseen', JSON.stringify(wxSeen)); } catch (e) {} };
function wxRender() {   // weather warnings in the red bar, lake water alerts in the teal bar under it
  const now = Date.now() / 1000, live = wxList.filter(a => !a.ends || a.ends > now);
  const fresh = live.filter(a => !wxSeen[a.key]);
  for (const [id, mine] of [['wx-pop', a => wxGrp(a) === 'wx'], ['wq-pop', a => wxGrp(a) !== 'wx']]) {
    const box = $(id), list = fresh.filter(mine), a = list[0];
    if (!a) { box.classList.remove('show'); box.dataset.key = ''; continue; }
    const g = wxGrp(a), soon = a.starts && a.starts > now + 300;
    box.dataset.key = a.key;
    box.classList.toggle('water', g === 'water'); box.classList.toggle('aep', g === 'aep');
    const map = g === 'water' ? wqMini(a, Math.round(innerHeight * .30), Math.round(innerHeight * .19)) : '';
    const info = g === 'aep' ? [['POSTED', wxTime(a.posted)]] :
                 g === 'water' ? (map ? [] : [['SAMPLED', wxDay(a.sampled)]]) :
                 [soon ? ['STARTS', wxTime(a.starts)] : null, a.ends ? ['UNTIL', wxTime(a.ends)] : null,
                  a.ends && !soon ? ['ENDS IN', wxLeft(a.ends)] : null].filter(Boolean);
    box.innerHTML = `<div class="row"><div class="ic">${wxIcon(a)}</div><div class="tt"><div class="t1">${wxSrc(a)}</div>` +
      `<div class="t2">${esc(a.event)}</div><div class="t3">${map ? 'Sampled ' + wxDay(a.sampled) + ' \u00B7 ' : ''}${esc(a.area)}${wxWhere(a)}</div></div>` + map +
      (info.length ? `<div class="info">${info.map(([k, v]) => `<div><small>${k}</small><b>${v}</b></div>`).join('')}</div>` : '') +
      `<div class="side"><div class="wx-x">&#10005;</div><div class="more">${list.length > 1 ? `+${list.length - 1} more` : ''}</div><div class="tap">TAP TO READ ALL</div></div></div>` +
      (a.todo || a.what ? `<div class="todo"><b>${a.todo ? 'WHAT TO DO' : 'WHAT'}</b>${esc(a.todo || a.what)}</div>` : '');
    box.classList.add('show');
  }
  const closed = live.filter(a => wxSeen[a.key]);
  for (const [id, mine] of [['wx-chip', a => wxGrp(a) === 'wx'], ['wq-chip', a => wxGrp(a) !== 'wx']]) {   // one badge each
    const chip = $(id), list = fresh.some(mine) ? [] : closed.filter(mine), a = list[0];   // the badge waits while its bar is up
    if (!a) { chip.classList.remove('show'); continue; }
    chip.dataset.key = a.key;
    chip.classList.toggle('aep', wxGrp(a) === 'aep');
    const sub = a.group === 'water' ? (a.place || '') : a.ends ? 'until ' + wxTime(a.ends).replace(/<\/?i>/g, '') : '';
    chip.innerHTML = `${wxIcon(a)}<span>${esc(a.event)}</span>${sub ? `<small>${esc(sub)}</small>` : ''}${list.length > 1 ? `<small>+${list.length - 1}</small>` : ''}`;
    chip.classList.add('show');
  }
  if ($('wx-full').classList.contains('show')) wxFull($('wx-full').dataset.key);
  wxStack();
}
function wxStack() {   // an aircraft pop-up sits under a weather pop-up
  const w = $('wx-pop'), q = $('wq-pop'), ap = $('alert-pop'), wOn = w.classList.contains('show'), qOn = q.classList.contains('show');
  q.style.top = wOn && qOn ? `calc(${w.offsetHeight}px + 3.5vh)` : '';            // the teal lake bar sits under the red weather bar
  const h = (wOn ? w.offsetHeight + innerHeight * .015 : 0) + (qOn ? q.offsetHeight + innerHeight * .015 : 0);
  ap.style.top = h && ap.classList.contains('show') ? `calc(${h}px + 2vh)` : '';   // (a hidden one stays tucked away above the screen)
}
function wxFull(key) {
  const now = Date.now() / 1000, live = wxList.filter(a => !a.ends || a.ends > now);
  const a = live.find(x => x.key === key) || live[0], f = $('wx-full');
  if (!a) { f.classList.remove('show'); return; }
  f.dataset.key = a.key;
  const g = wxGrp(a); f.classList.toggle('water', g === 'water'); f.classList.toggle('aep', g === 'aep');
  const box = f.querySelector('.box');
  const when = a.group === 'water' ? (a.sampled ? 'Sampled ' + wxDay(a.sampled) + ' \u00B7 ' : '') : a.ends ? 'Until ' + wxTime(a.ends).replace(/<\/?i>/g, '') + ' \u00B7 ' : '';
  box.querySelector('.hd').innerHTML = `<div class="ic">${wxIcon(a)}</div><div><h2>${esc(a.event)}</h2><div class="s">${when}${esc(a.area)}${wxWhere(a)}</div></div><div class="wx-x">&#10005;</div>`;
  box.querySelector('.tabs').innerHTML = live.length > 1 ? live.map(x => `<button data-k="${esc(x.key)}" class="${x.key === a.key ? 'on ' : ''}${wxGrp(x)}">${esc(x.event)}</button>`).join('') : '';
  box.querySelector('.tabs').style.display = live.length > 1 ? '' : 'none';
  box.querySelector('.bd').innerHTML = (g === 'water' ? wqMini(a, Math.round(innerHeight * .5), Math.round(innerHeight * .32)) : '') + wxParas(a);
  box.querySelector('.ft').innerHTML = `<span>${wxIssued(a)}${esc(a.sender)}</span><span>Tap \u2715 to close</span>`;
  f.classList.add('show');
}
async function wxPoll() {
  try { wxList = (await (window.getWxAlerts ? window.getWxAlerts() : (await fetch('/api/wx-alerts', {cache: 'no-store'})).json())).alerts || []; }
  catch (e) { return; }
  wxRender();
}
setInterval(wxPoll, 30000); setTimeout(wxPoll, 1500); setInterval(wxRender, 60000);
for (const id of ['wx-pop', 'wq-pop']) $(id).addEventListener('click', e => {
  e.stopPropagation(); touched();
  const k = $(id).dataset.key; if (!k) return;
  wxMark(k);                                // tapped or closed: it goes to the corner badge
  if (!e.target.closest('.wx-x')) wxFull(k);
  wxRender();
});
for (const id of ['wx-chip', 'wq-chip']) $(id).addEventListener('click', e => { e.stopPropagation(); touched(); wxFull($(id).dataset.key); });
$('wx-full').addEventListener('click', e => {
  e.stopPropagation(); touched();
  const t = e.target.closest('.tabs button');
  if (t) { wxMark(t.dataset.k); wxFull(t.dataset.k); return; }
  if (e.target.closest('.wx-x') || e.target === $('wx-full')) { $('wx-full').classList.remove('show'); wxRender(); }
});

if (!ON_TABLET) setTimeout(() => location.reload(), 24 * 3600 * 1000);  // keep the browser fresh (TABLET_PAGE does its own)
</script>
</body></html>
"""


def display_page(tablet=False):
    """The display's page with the settings filled in; tablet=True is the copy shown on an iPad."""
    return (PAGE.replace("__RESET__", str(RETURN_TO_DEFAULT_MIN))
                .replace("__CYCLE__", str(AUTO_CYCLE_SEC))
                .replace("__TABLET__", "true" if tablet else "false")
                .replace("__HIDDEN__", json.dumps([] if SHOW_LAKE_LEVEL_SCREEN else ["info"]))
                .replace("__FULLPOND__", str(FULL_POND_FT)).replace("__LEEFULL__", str(LEESVILLE_FULL_FT))
                .replace("__WLAT__", str(WEATHER_LAT)).replace("__WLON__", str(WEATHER_LON))
                .replace("__WPLACE__", WEATHER_PLACE.replace("'", ""))
                .replace("__RZOOM__", str(RADAR_ZOOM))
                .replace("__RLAT__", str(RADAR_LAT)).replace("__RLON__", str(RADAR_LON))
                .replace("__DAMLAT__", str(DAM_LAT)).replace("__DAMLON__", str(DAM_LON))
                .replace("__RLABEL__", RADAR_LABEL.replace("'", ""))
                .replace("__TRANGE__", str(TRAFFIC_RANGE_NM))
                .replace("__ALERTNM__", str(ALERT_RANGE_NM))
                .replace("__ALERTHELI__", "true" if ALERT_HELICOPTERS else "false")
                .replace("__ALERTMIL__", "true" if ALERT_MILITARY else "false")
                .replace("__ALERTQUIET__", str(ALERT_QUIET_MIN))
                .replace("__TLAT__", str(TRAFFIC_LAT)).replace("__TLON__", str(TRAFFIC_LON)))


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
            page = display_page()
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
                st["lakemap"] = dict(_lakemap)
            body = json.dumps(st).encode()
            self._send(200, "application/json", body)
        elif path == "/api/level-history":
            body = {"points": history_load(), "full_pond_ft": FULL_POND_FT, "fixed_dock_ft": FIXED_DOCK_FT,
                    "record_low_ft": RECORD_LOW_FT, "record_low_year": RECORD_LOW_YEAR, "year_seed": SEED_YEAR}
            self._send(200, "application/json", json.dumps(body, separators=(",", ":")).encode())
        elif path == "/api/traffic":
            self._send(200, "application/json", json.dumps(get_traffic()).encode())
        elif path == "/api/wx-alerts":
            self._send(200, "application/json", json.dumps(wx_alerts()).encode())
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
        elif path in ("/lakemap/water.png", "/lakemap/roads.png"):
            self._send(200, "image/png", base64.b64decode(LAKEMAP_BASE[path[9:-4]]), cache="max-age=86400")
        elif path in ("/lakemap/hotdog.webp", "/lakemap/icecream.webp"):
            self._send(200, "image/webp", base64.b64decode(BOAT_ICONS[path[9:-5]]), cache="max-age=86400")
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
<script>
// An iPad gets the display itself, not this phone layout. (iPads call themselves "Macintosh"; only they have a touch
// screen.) The phone layout stays reachable there at /?phone, and alert notifications still open it.
// Older iPads say "iPad" and may not report touch points, so either sign of touch counts.
if ((/iPad/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && (navigator.maxTouchPoints > 1 || 'ontouchend' in document)))
    && !/[?&](phone|hex|wx)\b/.test(location.search)) location.replace('/display');
</script>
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
  #todisplay { display:none; margin:0 auto 0 16px; font-size:15px; font-weight:700; color:var(--accent); text-decoration:none; }
  @media (min-width:700px) and (min-height:500px) { #todisplay { display:block; } }   /* tablets and computers, not phones */
  main { padding:4px 14px calc(var(--sab) + 92px); }
  .pane { display:none; } .pane.on { display:block; }
  .card { background:var(--card); border-radius:18px; padding:16px; margin-bottom:12px; }
  /* Barometer / Rain / Humidity / Dew point tap pop-ups (same contents as the display's) */
  .bx-tap { position:relative; cursor:pointer; }
  .bx-i { position:absolute; top:12px; right:12px; width:22px; height:22px; border-radius:50%; border:2px solid #5f86b0; color:#9cc4ec;
          font:italic 700 14px Georgia,serif; display:flex; align-items:center; justify-content:center; }
  #bx-back { position:fixed; inset:0; z-index:45; background:rgba(0,0,0,.6); display:none; align-items:flex-end; }
  #bx-back.show { display:flex; }
  #bx-pop { width:100%; max-height:90vh; overflow-y:auto; background:#0f1e30; border-radius:22px 22px 0 0; padding:18px 16px 28px;
            position:relative; color:#d6e6ff; font-size:15px; line-height:1.4; }
  #bx-pop .bx-x { position:absolute; right:12px; top:12px; width:34px; height:34px; border-radius:50%; background:#1d3450; color:#fff;
                  font-size:22px; display:flex; align-items:center; justify-content:center; }
  #bx-pop h3 { margin:2px 40px 6px 0; font-size:13px; color:#8fa8c8; letter-spacing:.12em; text-transform:uppercase; }
  .bx-top { display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; } .bx-big { font-size:38px; color:#fff; } .bx-u { font-size:15px; }
  .bx-tw { font-size:22px; font-weight:700; }
  .bx-h { font-size:12px; color:#8fa8c8; letter-spacing:.1em; text-transform:uppercase; font-weight:700; margin-bottom:2px; }
  .bx-sec { margin-top:12px; }
  .bx-exp { background:#14283e; border-left:4px solid #ffb43a; border-radius:8px; padding:10px 12px; font-size:17px; color:#fff; line-height:1.3; }
  .bx-row { display:flex; flex-direction:column; } .bx-left { align-self:center; }
  .bx-dial { width:min(260px,70vw); height:min(260px,70vw); display:block; } .bx-chart { width:100%; height:auto; display:block; margin-top:8px; }
  .bx-two { display:block; } .bx-note { margin-top:8px; color:#8fa8c8; font-size:13px; } .bx-note b { color:#fff; } .bx-c { text-align:center; }
  .bx-l { font-size:15px; }
  /* hour-by-hour pop-ups (current temperature, forecast days) */
  .days .go { color:#5f86b0; font-size:24px; line-height:1; }
  .hr-top { display:flex; flex-wrap:wrap; align-items:center; gap:4px 12px; } .hr-top > svg { width:64px; height:64px; flex:none; }
  .hr-t { font-size:40px; font-weight:700; color:#fff; line-height:1.05; } .hr-t small { display:block; font-size:15px; font-weight:400; color:#d6e6ff; margin-top:2px; }
  .hr-t .hi { color:#ff8a6a; } .hr-t .lo { color:#7fb8ff; }
  .hr-stats { flex:1 0 100%; display:grid; grid-template-columns:repeat(auto-fit, minmax(92px, 1fr)); gap:8px 12px; margin-top:8px; }
  .hr-stats small { display:block; font-size:12px; color:#8fa8c8; } .hr-stats b { font-size:16px; font-weight:650; color:#fff; white-space:nowrap; }
  .hr-say { font-size:16px; } .hr-list { margin:10px -8px 0; }
  .hr-row { display:grid; grid-template-columns:58px 34px 1fr 50px 62px; gap:8px; align-items:center; padding:5px 8px; font-size:17px; color:#fff; border-bottom:1px solid #1d3450; }
  .hr-row svg { width:34px; height:34px; } .hr-row.night { background:#0a1524; } .hr-row b { font-weight:650; white-space:nowrap; } .hr-row .t { font-weight:700; }
  .hr-row small { display:block; font-size:11px; font-weight:400; color:#8fa8c8; line-height:1.2; white-space:nowrap; }
  .hr-row .c, .hr-row .w { text-align:right; } .hr-row .c { color:#9fc4ea; } .hr-row .c.wet { color:#4ea4ff; font-weight:700; }
  .hr-row small i { font-style:normal; }
  .hr-new { font-size:13px; font-weight:700; color:#8fa8c8; padding:10px 8px 4px; }
  .lbl { font-size:11px; letter-spacing:.14em; text-transform:uppercase; color:var(--dim); font-weight:700; }
  .big { font-size:64px; font-weight:800; letter-spacing:-.03em; line-height:1; margin:6px 0 4px; }
  .big small { font-size:22px; color:var(--dim); font-weight:600; margin-left:4px; }
  .grid2 { display:grid; grid-template-columns:repeat(auto-fit, minmax(min(100%, 145px), 1fr)); gap:12px; }   /* one column when there isn't room for two */
  .grid2 .card { margin:0; } .grid2 .bx-i { top:36px; }   /* beside the number, clear of the STATION / MODEL badge */
  .grid2 .lbl { white-space:nowrap; letter-spacing:.1em; } .grid2 .lbl .src { margin-left:4px; }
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
  .days .dy { display:grid; grid-template-columns:52px 40px 1fr auto auto; align-items:center; gap:8px; padding:7px 0; cursor:pointer; border-bottom:1px solid var(--line); font-size:16px; }
  .days .dy:last-child { border-bottom:0; } .days .dy svg { width:36px; height:36px; }
  .days .dn { font-weight:700; } .days .hl { font-weight:700; white-space:nowrap; } .days .hl .lo { color:#7fb8ff; } .days .hl .hi { color:#ff8a6a; }
  .days .rw { font-size:13px; color:var(--dim); text-align:right; white-space:nowrap; } .days .rw .rc { color:#7fb8ff; }
  .sunhd { display:flex; justify-content:space-between; align-items:center; }
  .suntag { background:#3a2a10; color:#ffcf5a; border-radius:12px; padding:3px 9px; font-size:13px; font-weight:700; }
  .suntag.night { background:#1c2440; color:#b9c8ff; }
  #sun-svg { width:100%; display:block; margin:6px 0 2px; }
  .srow { display:flex; justify-content:space-between; align-items:flex-end; font-size:18px; font-weight:700; }
  .srow small { display:block; font-size:12px; color:var(--dim); font-weight:600; } .srow .mid { text-align:center; font-size:15px; }
  .mi { display:block; }
  .moonnow { display:flex; align-items:center; gap:12px; margin-top:8px; }
  .moonnow .mi { width:46px; height:46px; } .moonnow b { font-size:18px; display:block; }
  .moonnx { display:flex; margin-top:12px; border-top:1px solid var(--line); padding-top:10px; }
  .moonnx div { flex:1; text-align:center; } .moonnx .mi { width:28px; height:28px; margin:0 auto 4px; }
  .moonnx .n { font-size:11px; color:var(--dim); } .moonnx .d { font-size:14px; font-weight:700; }
  .mmoon b { display:flex; align-items:center; gap:7px; } .mmoon .mi { width:22px; height:22px; }
  .mmoon small { color:var(--dim); font-weight:600; } .mup b { color:var(--good); } .mdown b { color:var(--dim); }
  #m-moonrow span { white-space:nowrap; margin-right:10px; } #m-moonrow b { font-size:15px; text-align:right; white-space:nowrap; }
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
  #alert.heli { background:#ffd400; color:#111; border-color:#111; } #alert.heli .ax { border-color:rgba(0,0,0,.6); background:rgba(0,0,0,.08); }
  #alert.mil { background:#4b5320; border-color:#e8e2c4; }
  /* weather warnings: full banner until tapped or closed, then a slim bar until the warning ends */
  :is(#wxalert, #wqalert) { margin:4px 14px 10px; background:#c8102e; color:#fff; border:2px solid #fff; border-radius:16px; padding:10px 12px; display:none;
             box-shadow:0 8px 30px rgba(0,0,0,.5); }
  :is(#wxalert, #wqalert).on { display:block; }
  :is(#wxalert, #wqalert) .r { display:flex; align-items:center; gap:10px; }
  :is(#wxalert, #wqalert) svg { width:44px; height:44px; flex:none; }
  :is(#wxalert, #wqalert) .t { flex:1; min-width:0; } :is(#wxalert, #wqalert) .t div:first-child { font-size:11px; font-weight:800; letter-spacing:.12em; }
  :is(#wxalert, #wqalert) .t div:nth-child(2) { font-size:20px; font-weight:800; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  :is(#wxalert, #wqalert) .t div:nth-child(3) { font-size:13px; font-weight:600; }
  :is(#wxalert, #wqalert) .todo { margin-top:8px; background:rgba(0,0,0,.25); border-radius:10px; padding:7px 10px; font-size:14px; font-weight:600; line-height:1.3; }
  :is(#wxalert, #wqalert) .todo b { font-size:10.5px; letter-spacing:.1em; margin-right:6px; }
  :is(#wxalert, #wqalert) .ax { width:32px; height:32px; border-radius:50%; background:rgba(0,0,0,.3); border:1px solid rgba(255,255,255,.7); text-align:center; line-height:30px; flex:none; }
  :is(#wxalert, #wqalert).slim { padding:6px 12px; border-radius:22px; border-width:1.5px; }
  :is(#wxalert, #wqalert).slim svg { width:26px; height:26px; } :is(#wxalert, #wqalert).slim .s { flex:1; font-size:15px; font-weight:700; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  :is(#wxalert, #wqalert).slim .s small { font-weight:600; opacity:.9; font-size:13px; margin-left:6px; }
  .wxt h4 { margin:12px 0 2px; font-size:12px; letter-spacing:.12em; color:#ff8a9a; } .wxt p { margin:0 0 10px; }
  /* lake water alerts: algae advisories teal, unusual AEP notices dark with a teal edge */
  :is(#wxalert, #wqalert).water { background:#00808a; } :is(#wxalert, #wqalert).aep { background:#0b2a30; border-color:#00a3ad; } :is(#wxalert, #wqalert).aep .t div:first-child { color:#5fe0e8; }
  .wxhd.water { background:#00808a; } .wxhd.aep { background:#0b2a30; } .wxt.water h4 { color:#5fe0e8; }
  .wxtabs button.on.water, .wxtabs button.on.aep { background:#00808a; }
  .wqmini { border-radius:10px; border:1px solid rgba(255,255,255,.6); background-color:#0b1622; background-repeat:no-repeat; position:relative; overflow:hidden; margin:0 auto 10px; }
  .wqmini b { position:absolute; left:50%; top:50%; width:30px; height:30px; margin:-15px 0 0 -15px; border-radius:50%; background:rgba(0,229,255,.35); border:3px solid #fff; }
  .wqmini span { position:absolute; left:8px; bottom:4px; font-size:11px; font-weight:700; letter-spacing:.08em; color:#fff; text-shadow:0 0 3px #000; }
  .wxhd { background:#c8102e; color:#fff; margin:-18px -16px 10px; padding:16px 56px 12px 16px; border-radius:22px 22px 0 0; text-transform:none; letter-spacing:0; line-height:1.3; }
  .wxhd b { display:block; font-size:22px; } .wxhd span { font-size:13px; font-weight:600; }
  .wxtabs { display:flex; gap:6px; flex-wrap:wrap; margin-bottom:6px; } .wxtabs button { font:inherit; font-size:12px; font-weight:700; color:#ffb3bd;
    background:#1a2433; border:1px solid #3a4656; border-radius:8px; padding:4px 8px; } .wxtabs button.on { background:#c8102e; color:#fff; border-color:#fff; }
  /* tab bar */
  nav { position:fixed; left:0; right:0; bottom:0; z-index:30; display:flex; background:#0b1724;
        border-top:1px solid var(--line); padding:6px 4px calc(var(--sab) + 6px); }
  nav button { flex:1; border:0; background:transparent; color:#7f93a8; font:inherit; font-size:10.5px; font-weight:600; display:flex;
               flex-direction:column; align-items:center; gap:3px; padding:4px 0; position:relative; }
  nav button svg { width:26px; height:26px; }
  nav button.on { color:var(--accent); }
  nav button .dot { position:absolute; top:2px; right:calc(50% - 18px); width:10px; height:10px; border-radius:50%; background:#ff3b30; display:none; }
  nav button.alert .dot { display:block; }
  /* lake sub-pages: Level / Flow / Map */
  .lakeseg { margin:8px 0 12px; display:none; } .lakeseg.on { display:flex; }
  /* level chart */
  .pc-chart { position:relative; width:100%; height:230px; margin-top:4px; }
  .pc-chart svg { display:block; width:100%; height:100%; }
  .pc-chart .chart { margin-top:4px; }
  .pc-gifnote { font-size:12px; color:var(--dim); margin-top:8px; text-align:center; }
  .pc-tiles { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:12px; }
  .pc-tiles div { background:var(--card2); border-radius:12px; padding:9px 12px; }
  .pc-tiles small { display:block; font-size:11px; letter-spacing:.12em; color:var(--dim); font-weight:700; text-transform:uppercase; }
  .pc-tiles b { display:block; font-size:24px; font-weight:750; margin-top:2px; font-variant-numeric:tabular-nums; }
  .pc-tiles b small { display:inline; font-size:13px; letter-spacing:0; margin-left:3px; }
  .pc-tiles span { font-size:12px; color:var(--dim); }
  .up { color:var(--good); } .down { color:#ff8a65; } .flat { color:var(--dim); }
  .crow { display:flex; justify-content:space-between; align-items:baseline; padding:9px 0; border-bottom:1px solid var(--line); }
  .crow:last-child { border-bottom:0; padding-bottom:2px; }
  .crow div small { display:block; font-size:12px; color:var(--dim); margin-top:1px; }
  .crow b { font-size:19px; font-variant-numeric:tabular-nums; }
  .cbar { position:relative; height:12px; border-radius:6px; margin:14px 0 4px; background:linear-gradient(90deg,#5a3216,#2a3c52 45%,#1d3650); }
  .cbar i { position:absolute; top:-4px; width:4px; height:20px; border-radius:2px; margin-left:-2px; }
  .cbarl { display:flex; justify-content:space-between; font-size:11px; color:var(--dim); margin-bottom:6px; }
  /* project flow */
  .fsec { font-size:11px; letter-spacing:.14em; text-transform:uppercase; font-weight:800; margin:4px 2px 6px; }
  .fbox { border-radius:16px; padding:6px 14px; margin-bottom:4px; border:2px solid; background:var(--card2); }
  .frow { display:flex; justify-content:space-between; align-items:baseline; padding:7px 0; border-bottom:1px solid rgba(255,255,255,.07); }
  .frow:last-child { border-bottom:0; }
  .frow span { font-size:16px; } .frow b { font-size:22px; font-variant-numeric:tabular-nums; } .frow b small { font-size:13px; color:var(--dim); font-weight:500; margin-left:3px; }
  .frow.old { opacity:.45; }
  .ftot { font-size:13px; color:var(--dim); margin:4px 2px 0; }
  .farrow { display:flex; align-items:center; gap:10px; height:34px; padding-left:24px; color:#7d8db0; font-size:20px; }
  .farrow .chip { font-size:13px; color:#c9b6ff; border:1.5px solid #8b6cf0; border-radius:999px; padding:3px 10px; background:#1b1838; }
  .flake { border-radius:18px; padding:14px 16px; border:2px solid; }
  .flake .big { font-size:58px; }
  .fgrid { display:grid; grid-template-columns:1fr 1fr; gap:10px 12px; margin-top:12px; }
  .fgrid span { display:block; font-size:13px; color:var(--dim); } .fgrid b { font-size:23px; font-variant-numeric:tabular-nums; }
  .ffill { height:8px; border-radius:4px; background:#1d4a3a; margin:10px 0 2px; overflow:hidden; }
  .ffill i { display:block; height:100%; background:#1fa36a; border-radius:4px; }
  .f-green { color:#5cd18a; } .f-orange { color:#ffb347; } .f-red { color:#ff6b5b; } .f-blue { color:#58b0ff; }
  .stale { color:var(--warn); }
  /* lake map */
  .pmap { position:relative; width:100%; border-radius:16px; overflow:hidden; background:#0d1b2a; }
  .pmap img.pm-layer { position:absolute; left:0; top:0; transform-origin:0 0; pointer-events:none; max-width:none; }
  .pmap .pm-roads { opacity:.35; filter:grayscale(1) brightness(2); }
  .pm-pin { position:absolute; width:14px; height:14px; margin:-7px 0 0 -7px; border-radius:50%; border:2.5px solid #fff; box-shadow:0 0 0 1.5px rgba(0,0,0,.45); }
  .pm-tag { position:absolute; transform:translate(-50%, -100%); margin-top:-11px; background:rgba(15,35,56,.95); border-radius:8px; padding:2px 7px;
            font-size:12px; font-weight:750; white-space:nowrap; box-shadow:0 2px 8px rgba(0,0,0,.5); }
  .pm-tag.r { transform:translate(0, -50%); margin:0 0 0 11px; }
  .pm-home { font-size:12px; font-weight:800; position:absolute; transform:translateY(-50%); margin-left:10px; text-shadow:0 0 3px #000,0 0 6px #000; }
  .pm-boat { position:absolute; width:58px; transform:translate(-50%, 0); margin-top:7px; filter:drop-shadow(0 2px 4px rgba(0,0,0,.7)); }
  .pm-boat img { width:100%; display:block; }
  .gas { display:flex; gap:12px; align-items:center; }
  .gas .ic, .damic { width:40px; height:40px; border-radius:10px; display:flex; align-items:center; justify-content:center; flex:none; background:#ffb020; color:#1a1200; }
  .gas .ic svg, .damic svg { width:24px; height:24px; }
  .gasrow { display:flex; justify-content:space-between; align-items:baseline; padding:5px 0 5px 52px; font-size:15px; color:var(--dim); }
  .gasrow b { font-size:22px; color:var(--text); font-variant-numeric:tabular-nums; }
  .mname { font-size:18px; font-weight:750; } .msub { font-size:12px; color:var(--dim); }
  .mgap { height:1px; background:var(--line); margin:10px 0; }
  .boat { display:grid; grid-template-columns:110px 1fr; gap:12px; align-items:center; padding:6px 0; }
  .boat img { width:110px; display:block; }
  .boat .st { font-size:13px; font-weight:700; margin:2px 0 4px; }
  .boat .kv { font-size:13px; color:var(--dim); line-height:1.5; } .boat .kv b { color:var(--text); font-weight:600; }
  .boat.hl { animation:hl 1.6s ease-out; } @keyframes hl { 0% { background:#2b5583; } 100% { background:transparent; } }
  .offline { background:#5a1f1f; color:#ffd0d0; border-radius:12px; padding:10px 14px; font-size:14px; margin-bottom:12px; display:none; }
  /* narrow screens: an iPhone with Larger Text display or a zoomed-in page is only 230-340px wide to the app */
  @media (max-width:350px) {
    .wx-hero svg { width:64px; height:64px; } .wx-hero > div { min-width:0; } .wx-now { font-size:50px; }
    .days .dy { grid-template-columns:44px 36px 1fr auto; row-gap:2px; } .days .dy .go { grid-area:1 / 4; }
    .hr-row { font-size:14px; grid-template-columns:46px 26px 1fr 34px 28px; gap:5px; } .hr-row small { font-size:10px; } .hr-row svg { width:26px; height:26px; } .hr-row .w small i { display:none; }
    .hr-top > svg { width:48px; height:48px; } .hr-t { font-size:34px; }
    .days .rw { grid-column:2 / -1; text-align:left; } .days .rw br { display:none; } .days .rw .rc:not(:last-child)::after { content:' \00b7  '; }
    .mhead { gap:6px; } .mtile { min-width:0; padding:10px 2px; } .mtile b { font-size:20px; } .mtile small { font-size:9px; letter-spacing:.04em; }
    #m-moonrow span, #m-moonrow b { white-space:normal; }
    header #upd { text-align:right; }
  }
  @media (max-width:290px) {
    header h1 { font-size:24px; } .days .rw { grid-column:1 / -1; white-space:normal; }
    .big { font-size:46px; } .big small { font-size:17px; } .gas { flex-wrap:wrap; }
    .seg button { font-size:11.5px; } .arow { gap:8px; } .arow b { font-size:15px; }
    .pc-tiles { grid-template-columns:1fr; } .mmoon b { flex-wrap:wrap; justify-content:flex-end; }
  }
</style>
</head><body>
<header><h1 id="title">Lake</h1><a id="todisplay" href="/display">Show the full display</a><div id="upd"></div></header>
<div id="wxalert"></div><div id="wqalert"></div>
<div id="alert"></div>
<main>
  <div class="offline" id="offline">Can't reach the lake display right now. Showing the last data received.</div>

  <div class="seg lakeseg" id="lakeseg"><button data-p="lake">Level</button><button data-p="flow">Flow</button><button data-p="map">Map</button></div>

  <section class="pane" id="p-lake">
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
      <div class="lbl">Water level</div>
      <div class="seg" id="chartseg"><button data-r="1D">1D</button><button data-r="7D" class="on">7D</button><button data-r="30D">30D</button><button data-r="1Y">1Y</button></div>
      <div class="pc-chart" id="pc-chart"></div>
      <div class="pc-tiles">
        <div><small>Low</small><b id="pc-lo" class="down">--</b><span id="pc-los"></span></div>
        <div><small>High</small><b id="pc-hi">--</b><span id="pc-his"></span></div>
        <div><small>Average</small><b id="pc-avg">--</b><span id="pc-avgs"></span></div>
        <div><small>Change</small><b id="pc-chg">--</b><span id="pc-chgs"></span></div>
      </div>
    </div>
    <div class="card">
      <div class="crow"><div>Past 24 hours<small id="pc-d1s"></small></div><b id="pc-d1">--</b></div>
      <div class="crow"><div>Past 7 days<small id="pc-d7s"></small></div><b id="pc-d7">--</b></div>
      <div class="crow"><div>Past 30 days<small id="pc-d30s"></small></div><b id="pc-d30">--</b></div>
    </div>
    <div class="card">
      <div class="lbl">Level in context</div>
      <div class="cbar" id="pc-bar"></div>
      <div class="cbarl"><span id="pc-barlo"></span><span id="pc-barhi"></span></div>
      <div class="crow"><div>Now</div><b id="pc-cnow" style="color:var(--accent)">--</b></div>
      <div class="crow"><div>Full pond</div><b id="pc-cfp">--</b></div>
      <div class="crow"><div id="pc-ylol">This year's low</div><b id="pc-ylo" style="color:#ff8a65">--</b></div>
      <div class="crow"><div id="pc-yhil">This year's high</div><b id="pc-yhi">--</b></div>
      <div class="crow"><div id="pc-recl">Record low</div><b id="pc-rec" style="color:#ffd166">--</b></div>
    </div>
    <div class="note">Levels: smithmountainlakelevel.com, hourly readings saved by the Pi</div>
  </section>

  <section class="pane" id="p-flow">
    <div class="fsec f-green">Into Smith Mtn Lake</div>
    <div class="fbox" style="border-color:#2f9e6a" id="fl-g-in"></div>
    <div class="ftot" id="fl-tot"></div>
    <div class="farrow">&#8595;</div>
    <div class="flake" style="border-color:#2f9e6a;background:#10302a">
      <div class="lbl f-green">Smith Mountain Lake</div>
      <div class="big" id="fl-sml">---</div>
      <div class="f-orange" style="font-size:15px" id="fl-smld"></div>
      <div class="ffill"><i id="fl-fill" style="width:0"></i></div>
      <div class="fgrid">
        <div><span>Estimated inflow</span><b class="f-blue" id="fl-in">--</b></div>
        <div><span>Leaving Leesville</span><b class="f-red" id="fl-out">--</b></div>
        <div><span>Net flow</span><b id="fl-net">--</b></div>
        <div><span id="fl-chl">30-day change</span><b id="fl-ch">--</b></div>
      </div>
    </div>
    <div class="farrow">&#8595;<span class="chip" id="fl-pigg"></span></div>
    <div class="flake" style="border-color:#8b6cf0;background:#1a1a3a">
      <div class="lbl" style="color:#b9a4ff">Leesville Lake</div>
      <div class="big" style="font-size:46px" id="fl-lee">---</div>
      <div class="sub" id="fl-leed"></div>
      <div class="mgap" style="background:#3a3470"></div>
      <div class="sub" style="font-size:14px">Outflow &middot; Leesville Dam</div>
      <div style="font-size:34px;font-weight:800" class="f-red"><span id="fl-lout">--</span><small style="font-size:15px;color:var(--dim);font-weight:500;margin-left:4px">cfs</small></div>
      <div class="sub" id="fl-lday"></div>
    </div>
    <div class="farrow">&#8595;</div>
    <div class="fsec f-blue">Roanoke River below</div>
    <div class="fbox" style="border-color:#3b82d6" id="fl-g-dn"></div>
    <div class="note" id="fl-time"></div>
    <div class="note" style="margin-top:2px">Flows in cfs &middot; levels in ft above sea level &middot; USGS stream gauges &amp; AEP</div>
  </section>

  <section class="pane" id="p-map">
    <div class="pmap" id="pm-box"><img class="pm-layer" id="pm-water" alt=""><img class="pm-layer pm-roads" id="pm-roads" alt=""><div id="pm-marks"></div></div>
    <div class="offline" id="pm-err" style="margin-top:12px"></div>
    <div class="card" style="margin-top:12px" id="pm-gas"></div>
    <div class="card" id="pm-dam"></div>
    <div class="card" id="pm-boats"></div>
    <div class="note">Gas &amp; boats: SML+ &middot; Flow: USGS &amp; AEP &middot; Map: USGS The National Map</div>
  </section>

  <section class="pane on" id="p-weather">
    <div class="card bx-tap" data-pop="now"><span class="bx-i">i</span>
      <div class="wx-hero"><svg viewBox="0 0 100 100" id="w-icon"></svg>
        <div><div class="wx-now" id="w-now">--</div><div class="sub" id="w-feel"></div></div></div>
      <div style="margin-top:10px;font-size:17px;font-weight:650" id="w-text"></div>
      <div class="sub" id="w-hl"></div>
    </div>
    <div class="card days"><div class="lbl">Next 5 days &middot; tap for hourly</div><div id="w-days"></div></div>
    <div class="grid2">
      <div class="card"><div class="lbl">Wind <span class="src" data-src="wind"></span></div><svg class="compass" id="w-comp" viewBox="-30 -30 60 60"></svg>
        <div class="val" id="w-wind">--</div><div class="sub" id="w-gust"></div></div>
      <div class="card bx-tap" data-pop="rain"><span class="bx-i">i</span><div class="lbl">Rain <span class="src" data-src="rain"></span></div><div class="val" id="w-rain">--</div><div class="sub" id="w-rain2"></div></div>
      <div class="card bx-tap" data-pop="hum"><span class="bx-i">i</span><div class="lbl">Humidity <span class="src" data-src="temp"></span></div><div class="val" id="w-hum">--</div><div class="sub" id="w-hum2"></div></div>
      <div class="card bx-tap" data-pop="dew"><span class="bx-i">i</span><div class="lbl">Dew point <span class="src" data-src="temp"></span></div><div class="val" id="w-dew">--</div><div class="sub" id="w-dew2"></div></div>
      <div class="card bx-tap" data-pop="baro"><span class="bx-i">i</span><div class="lbl">Barometer <span class="src" data-src="baro"></span></div><div class="val" id="w-baro">--</div><div class="sub" id="w-baro2"></div></div>
      <div class="card"><div class="lbl">UV index</div><div class="val" id="w-uv">--</div></div>
      <div class="card" style="grid-column:1/-1"><div class="lbl">Today's range</div><div class="val" id="w-range">--</div><div class="sub" id="w-range2"></div></div>
    </div>
    <div class="card" style="margin-top:12px"><div class="sunhd"><div class="lbl">Sun</div><span class="suntag" id="s-tag"></span></div>
      <svg id="sun-svg" viewBox="0 0 400 150"></svg>
      <div class="srow"><div><span id="s-rise">--</span><small><span style="color:#ffb43a">&#9650;</span> Sunrise</small></div>
        <div class="mid"><span id="s-len"></span><small id="s-noon"></small></div>
        <div style="text-align:right"><span id="s-set">--</span><small>Sunset <span style="color:#ff7a5a">&#9660;</span></small></div></div></div>
    <div class="card"><div class="lbl">Moon</div><div id="w-moon"></div></div>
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
      <div class="mrow mmoon"><span>Moon illumination</span><b id="m-moon">--</b></div>
      <div class="mrow" id="m-moonrow"><span id="m-moonup">Moon</span><b id="m-moonrs">--</b></div>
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
<div id="bx-back"><div id="bx-pop"><div class="bx-x">&times;</div><h3 id="bx-title"></h3><div id="bx-body"></div></div></div>

<nav id="tabs">
  <button data-p="weather" class="on"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="9" cy="8" r="3.2"/><path d="M9 1.8v1.4M3.2 8H1.8M4.8 3.8l1 1M13.2 3.8l-1 1"/><path d="M8 20h9a4 4 0 0 0 0-8 5.5 5.5 0 0 0-10.4 2A3 3 0 0 0 8 20z"/></svg>Weather</button>
  <button data-p="radar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><path d="M12 12l6-6"/></svg>Radar</button>
  <button data-p="lake"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M2 15c2 0 2-1.5 4-1.5S8 15 10 15s2-1.5 4-1.5 2 1.5 4 1.5 2-1.5 4-1.5M2 19.5c2 0 2-1.5 4-1.5s2 1.5 4 1.5 2-1.5 4-1.5 2 1.5 4 1.5 2-1.5 4-1.5"/><path d="M12 3v8M9 8l3 3 3-3"/></svg>Lake</button>
  <button data-p="avn"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21V4M4 4h11l-2 4 2 4H4"/></svg>METAR</button>
  <button data-p="traffic"><span class="dot"></span><svg viewBox="-20 -20 40 40" fill="currentColor"><path d="M0,-17 L2.6,-11 L2.6,-4 L16,4 L16,7.5 L2.6,3.5 L2,12 L6,15.5 L6,18 L0,16 L-6,18 L-6,15.5 L-2,12 L-2.6,3.5 L-16,7.5 L-16,4 L-2.6,-4 L-2.6,-11 Z" transform="rotate(45)"/></svg>Traffic</button>
</nav>

<script>
const $ = id => document.getElementById(id);
const CFG = {lat: __TLAT__, lon: __TLON__, label: '__RLABEL__', rzoom: __RZOOM__, alertNm: __ALERTNM__, alertHeli: __ALERTHELI__, alertMil: __ALERTMIL__, alertQuiet: __ALERTQUIET__};
const TITLES = {lake: 'Lake', flow: 'Project Flow', map: 'Lake Map', weather: 'Weather', radar: 'Radar', avn: 'Aviation', traffic: 'Air Traffic'};
const LAKE_PANES = ['lake', 'flow', 'map'];          // the Lake tab's three pages (Level / Flow / Map)
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const fx = (x, n = 1) => x == null ? '--' : Number(x).toFixed(n);
const whole = x => x == null ? '--' : String(Math.round(x) || 0);   // whole degrees, never "-0"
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
let pane = 'weather', lakePane = 'lake';
function go(p) {
  pane = p;
  const lk = LAKE_PANES.includes(p);
  if (lk) lakePane = p;
  document.querySelectorAll('.pane').forEach(el => el.classList.toggle('on', el.id === 'p-' + p));
  document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.p === p || (lk && b.dataset.p === 'lake')));
  $('lakeseg').classList.toggle('on', lk);
  [...$('lakeseg').children].forEach(b => b.classList.toggle('on', b.dataset.p === p));
  $('title').textContent = TITLES[p];
  if (S) { if (p === 'lake') drawChart(); if (p === 'map') renderMap(); }
  scrollTo(0, 0);
  if (p === 'radar') startRadar(); else stopRadar();
  if (p === 'traffic') startTraffic(); else stopTraffic();
  checkAlerts();
  try { sessionStorage.setItem('lw-pane', p); } catch (e) {}   // only kept across an app-update reload
}
$('tabs').addEventListener('click', e => {   // the Lake tab opens whichever of its pages was showing last
  const b = e.target.closest('button'); if (!b) return;
  go(b.dataset.p === 'lake' && !LAKE_PANES.includes(pane) ? lakePane : b.dataset.p);
});
$('lakeseg').addEventListener('click', e => { const b = e.target.closest('button'); if (b) go(b.dataset.p); });

// ------------------------------------------------------------------ lake, weather, aviation
let S = null;
async function refresh() {
  try {
    S = await api('/api/status');
    $('offline').style.display = 'none';
    $('upd').textContent = 'Updated ' + tm(new Date());
    renderLake(); renderFlow(); renderMap(); renderWeather(); renderAvn();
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
  // the Pi saves each hourly reading: fetch that history when it changes (new reading) or every 10 minutes
  const hv = (s.reading_time || '') + (s.chart_version || '');
  if (hv !== LC.ver || Date.now() - LC.at > 600e3) { LC.ver = hv; LC.at = Date.now(); loadHist(); } else drawChart();
}

// ------------------------------------------------------------------ level chart (same numbers as the display's Lake charts screen)
var LC = {pts: [], info: null, range: '7D', ver: null, at: 0};
const LC_MS = {'1D': 864e5, '7D': 7 * 864e5, '30D': 30 * 864e5, '1Y': 365 * 864e5};
async function loadHist() {
  try { const h = await api('/api/level-history'); LC.info = h; LC.pts = (h.points || []).map(p => [p[0] * 1000, p[1]]); } catch (e) {}
  drawChart();
}
const lcF = v => v.toFixed(2);
const lcSign = v => (v > 0.004 ? '+' : v < -0.004 ? '−' : '±') + Math.abs(v).toFixed(2);
const lcCls = v => v > 0.004 ? 'up' : v < -0.004 ? 'down' : 'flat';
const lcDay = t => new Date(t).toLocaleDateString('en-US', {month: 'short', day: 'numeric'});
const lcDayY = t => new Date(t).getFullYear() === new Date().getFullYear() ? lcDay(t) :   // add the year when it isn't this year
  new Date(t).toLocaleDateString('en-US', {month: 'short', day: 'numeric', year: 'numeric'});
const lcSameDay = (a, b) => new Date(a).toDateString() === new Date(b).toDateString();
function lcAt(ms) {   // reading closest to "ms ago" (null if the history doesn't reach back that far)
  const want = LC.pts.length ? LC.pts[LC.pts.length - 1][0] - ms : 0;
  if (!LC.pts.length || LC.pts[0][0] > want + 3 * 3.6e6) return null;
  let best = LC.pts[0];
  for (const p of LC.pts) { if (Math.abs(p[0] - want) < Math.abs(best[0] - want)) best = p; if (p[0] > want) break; }
  return Math.abs(best[0] - want) <= 2 * 864e5 ? best : null;
}
function drawChart() {
  if (pane !== 'lake' || !LC.info) return;
  const I = LC.info, full = I.full_pond_ft || 795, dock = I.fixed_dock_ft || 797, pts = LC.pts, last = pts[pts.length - 1];
  const now = S && S.level_ft != null ? S.level_ft : last ? last[1] : null;
  // past 24 hours / 7 days / 30 days
  [['pc-d1', 864e5, 'yesterday'], ['pc-d7', 7 * 864e5], ['pc-d30', 30 * 864e5]].forEach(([id, ms, word]) => {
    const p = last && lcAt(ms);
    if (!p) { $(id).textContent = '--'; $(id).className = ''; $(id + 's').textContent = 'Building history'; return; }
    const d = last[1] - p[1];
    $(id).textContent = lcSign(d) + ' ft'; $(id).className = lcCls(d);
    $(id + 's').textContent = `${lcF(p[1])} ${word ? word : 'on ' + lcDay(p[0])}`;
  });
  // level in context
  const yr = new Date().getFullYear(), ys = pts.filter(p => new Date(p[0]).getFullYear() === yr), rl = I.record_low_ft || 787.6;
  const yseed = I.year_seed && I.year_seed.year === yr ? I.year_seed : null;
  let ylo = null, yhi = null;
  for (const p of ys.concat(yseed ? ['low', 'high'].filter(k => yseed[k]).map(k => [yseed[k][0] * 1000, yseed[k][1]]) : [])) {
    if (!ylo || p[1] < ylo[1]) ylo = p; if (!yhi || p[1] > yhi[1]) yhi = p; }
  const part = !yseed && ys.length && new Date(ys[0][0]) > new Date(yr, 0, 8);
  const ylab = (w, p) => !p ? `This year's ${w}` : part ? `${w === 'low' ? 'Low' : 'High'} since ${lcDay(ys[0][0])}` : `This year's ${w} · ${lcDay(p[0])}`;
  $('pc-cnow').textContent = now != null ? lcF(now) : '--'; $('pc-cfp').textContent = lcF(full);
  $('pc-ylo').textContent = ylo ? lcF(ylo[1]) : '--'; $('pc-ylol').textContent = ylab('low', ylo);
  $('pc-yhi').textContent = yhi ? lcF(yhi[1]) : '--'; $('pc-yhil').textContent = ylab('high', yhi);
  $('pc-rec').textContent = lcF(rl); $('pc-recl').textContent = `Record low · ${I.record_low_year || ''}`;
  const bl = Math.min(rl, now || rl) - 1.5, bh = Math.max(dock + .5, (now || 0) + .5), bp = v => ((v - bl) / (bh - bl) * 100).toFixed(1) + '%';
  $('pc-bar').innerHTML = `<i style="left:${bp(rl)};background:#ffd166"></i>` + (ylo ? `<i style="left:${bp(ylo[1])};background:#ff8a65"></i>` : '') +
    `<i style="left:${bp(full)};background:#f2f6fa"></i>` + (now != null ? `<i style="left:${bp(now)};background:#4ea4ff;width:6px;margin-left:-3px"></i>` : '');
  $('pc-barlo').textContent = `${lcF(rl)} record low`; $('pc-barhi').textContent = `${lcF(full)} full`;
  // range tiles + chart
  const el = $('pc-chart'), span = LC_MS[LC.range], t1 = last ? last[0] : Date.now(), t0 = t1 - span, sel = pts.filter(p => p[0] >= t0);
  let prev = null;   // last reading before the range starts (the Pi may have been off across the start, e.g. while it was moved)
  for (const p of pts) { if (p[0] >= t0) break; prev = p; }
  [...$('chartseg').children].forEach(b => b.classList.toggle('on', b.dataset.r === LC.range));
  // the Pi's own chart once its readings reach back to the start of the range (gaps are bridged with a dashed line)
  const slack = Math.max(0.1 * span, 3 * 3.6e6), enough = sel.length >= 2 && (sel[0][0] - t0 <= slack || !!prev);
  const gif = () => {   // not enough of the Pi's own readings yet: show smithmountainlakelevel.com's chart
    const g = {'1D': 'week', '7D': 'week', '30D': 'month', '1Y': 'year'}[LC.range], left = Math.max(1, Math.ceil(((sel.length ? sel[0][0] - t0 : span) - slack) / 864e5));
    el.style.height = 'auto';
    el.innerHTML = `<img class="chart" src="/chart/${g}.gif?v=${(S && S.chart_version) || ''}" alt="Lake level chart">` +
      `<div class="pc-gifnote">Chart from smithmountainlakelevel.com. The Pi draws its own in about ${left} day${left === 1 ? '' : 's'}.</div>`;
  };
  const tile = (id, v, sub, cls) => { $(id).innerHTML = v; if (cls !== undefined) $(id).className = cls; $(id + 's').textContent = sub; };
  if (sel.length < 2) { ['pc-lo', 'pc-hi', 'pc-avg', 'pc-chg'].forEach(id => tile(id, '--', '')); return gif(); }
  let lo = sel[0], hi = sel[0], wsum = 0, wt = 0;
  for (const p of sel) { if (p[1] < lo[1]) lo = p; if (p[1] > hi[1]) hi = p; }
  for (let i = 1; i < sel.length; i++) { const g = Math.min(sel[i][0] - sel[i - 1][0], 6 * 3.6e6); wsum += g * (sel[i][1] + sel[i - 1][1]) / 2; wt += g; }
  const avg = wt ? wsum / wt : sel[0][1], chg = sel[sel.length - 1][1] - sel[0][1];
  if (yseed && yseed.low && yseed.low[0] * 1000 >= t0 && yseed.low[1] < lo[1]) lo = [yseed.low[0] * 1000, yseed.low[1]];
  const when = t => LC.range === '1D' ? tm(new Date(t)) + (lcSameDay(t, t1) ? '' : ' yesterday') : lcDayY(t);
  tile('pc-lo', lcF(lo[1]), when(lo[0])); tile('pc-hi', lcF(hi[1]), when(hi[0]));
  tile('pc-avg', enough ? lcF(avg) : '--', enough ? `${sel.length.toLocaleString()} readings` : 'Needs more readings');
  tile('pc-chg', lcSign(chg) + '<small>ft</small>', (sel[0][0] - t0 > slack && LC.range !== '1D' ? 'since first reading, ' : 'since ') + when(sel[0][0]), lcCls(chg));
  if (!enough) return gif();
  el.style.height = '';
  const W = el.clientWidth || 330, H = el.clientHeight || 230, padL = 40, padR = 6, padT = 8, padB = 22;
  const ymin = Math.floor(lo[1] - 0.4), ymax = Math.max(dock + 0.5, Math.ceil(hi[1] + 0.4));
  const step = ymax - ymin > 8 ? 2 : ymax - ymin > 3 ? 1 : 0.5;
  const x = t => padL + (t - t0) / span * (W - padL - padR), y = v => padT + (ymax - v) / (ymax - ymin) * (H - padT - padB);
  let g = '';
  for (let v = Math.ceil(ymin / step) * step; v <= ymax + 1e-9; v += step)
    g += `<line x1="${padL}" x2="${W - padR}" y1="${y(v)}" y2="${y(v)}" stroke="#1f4466"/>` +
         `<text x="${padL - 6}" y="${y(v) + 4}" fill="#9fb3c8" font-size="11" text-anchor="end">${step < 1 ? v.toFixed(1) : v}</text>`;
  const n = {'1D': 4, '7D': 4, '30D': 4, '1Y': 6}[LC.range];
  for (let i = 1; i <= n; i++) {
    const t = t0 + i * span / n, d = new Date(t);
    const lab = LC.range === '1D' ? d.toLocaleTimeString('en-US', {hour: 'numeric'}) : LC.range === '1Y' ? d.toLocaleDateString('en-US', {month: 'short'}) : lcDay(t);
    g += `<text x="${x(t)}" y="${H - 5}" fill="#9fb3c8" font-size="11" text-anchor="${i === n ? 'end' : 'middle'}">${lab}</text>`;
  }
  const every = Math.max(1, Math.floor(sel.length / W)), draw = sel.filter((p, i) => i % every === 0 || i === sel.length - 1);
  // readings start late in the range but there's an older one: start the line at the left edge, level estimated between the two
  const lead = prev && sel[0][0] > t0 ? [t0, prev[1] + (sel[0][1] - prev[1]) * (t0 - prev[0]) / (sel[0][0] - prev[0])] : null;
  if (lead) draw.unshift(lead);
  const segs = [[]];   // gaps of more than 6 hours (Pi off, site down) are drawn dashed
  draw.forEach((p, i) => { if (i && (p[0] - draw[i - 1][0] > 6 * 3.6e6 * every || (i === 1 && lead && sel[0][0] - prev[0] > 6 * 3.6e6))) segs.push([]); segs[segs.length - 1].push(p); });
  const xy = p => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`;
  let body = `<polygon points="${x(draw[0][0]).toFixed(1)},${y(ymin)} ${draw.map(xy).join(' ')} ${x(last[0]).toFixed(1)},${y(ymin)}" fill="url(#pcfill)"/>`;
  segs.forEach((sg, i) => {
    if (i) { const a = segs[i - 1][segs[i - 1].length - 1], b = sg[0];
      body += `<line x1="${x(a[0])}" y1="${y(a[1])}" x2="${x(b[0])}" y2="${y(b[1])}" stroke="#8cc4ff" stroke-width="2" stroke-dasharray="5 4" opacity=".85"/>`; }
    if (sg.length > 1) body += `<polyline points="${sg.map(xy).join(' ')}" fill="none" stroke="#8cc4ff" stroke-width="2" stroke-linejoin="round"/>`;
  });
  const lab = (v, c, text, dash) => v > ymin && v < ymax ?
    `<line x1="${padL}" x2="${W - padR}" y1="${y(v)}" y2="${y(v)}" stroke="${c}" stroke-width="2" ${dash ? 'stroke-dasharray="6 5"' : ''}/>` +
    `<rect x="${padL + 6}" y="${y(v) - 9}" width="${text.length * 6.6 + 12}" height="18" rx="5" fill="${c}"/>` +
    `<text x="${padL + 12}" y="${y(v) + 4}" fill="#fff" font-size="11" font-weight="700">${text}</text>` : '';
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}"><defs><linearGradient id="pcfill" x1="0" x2="0" y1="0" y2="1">` +
    `<stop offset="0" stop-color="#3d8bd9" stop-opacity=".75"/><stop offset="1" stop-color="#3d8bd9" stop-opacity=".18"/></linearGradient></defs>` +
    g + body + lab(dock, '#c23b38', `FIXED DOCK ${dock}`) + lab(full, '#2f7fd8', `FULL POND ${full}`) + lab(avg, '#5f6f3a', 'AVG ' + avg.toFixed(2), true) +
    `<circle cx="${x(last[0])}" cy="${y(last[1])}" r="4.5" fill="#fff"/></svg>`;
}
$('chartseg').addEventListener('click', e => {   // 1D / 7D / 30D / 1Y
  const b = e.target.closest('button'); if (!b) return;
  LC.range = b.dataset.r; drawChart();
});
addEventListener('resize', () => { if (pane === 'lake') drawChart(); if (pane === 'map') renderMap(); });

// ------------------------------------------------------------------ project flow
const fmtN = v => v == null ? '--' : Math.round(v).toLocaleString('en-US');
const fmtS = v => v == null ? '--' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(Math.round(v)).toLocaleString('en-US');
const LEE_FULL = __LEEFULL__;
function flowRow(g) {
  if (!g) return '';
  const old = g.time && (Date.now() - new Date(g.time).getTime()) > 6 * 3.6e6;
  return `<div class="frow${old ? ' old' : ''}"><span>${esc(g.name)}</span><b>${fmtN(g.cfs)}<small>cfs</small></b></div>`;
}
function renderFlow() {
  const f = S.flow; if (!f) return;
  const g = f.gauges || {}, full = S.full_pond_ft || 795;
  $('fl-g-in').innerHTML = ['roanoke', 'blackwater', 'backcreek'].map(k => flowRow(g[k])).join('') || '<div class="frow"><span>No gauge readings yet</span></div>';
  $('fl-g-dn').innerHTML = ['altavista', 'brookneal'].map(k => flowRow(g[k])).join('') || '<div class="frow"><span>No gauge readings yet</span></div>';
  $('fl-pigg').innerHTML = g.pigg ? `+ ${esc(g.pigg.name)} ${fmtN(g.pigg.cfs)} cfs into Leesville` : '';
  $('fl-pigg').style.display = g.pigg ? '' : 'none';
  const tr = f.gauged_trend;
  $('fl-tot').innerHTML = f.gauged_total == null ? '' : `Gauged total <b style="color:var(--text)">${fmtN(f.gauged_total)}</b> cfs` +
    (tr == null ? '' : ` &middot; <b class="${tr > 0 ? 'f-green' : tr < 0 ? 'f-orange' : ''}">` +
      `${Math.abs(tr) < 1 ? 'steady' : (tr > 0 ? 'rising ' : 'falling ') + Math.abs(tr).toFixed(0) + ' cfs/hr'}</b>`);
  if (f.sml_ft != null) {
    const d = f.sml_ft - full;
    $('fl-sml').textContent = f.sml_ft.toFixed(2);
    $('fl-smld').textContent = Math.abs(d) < 0.005 ? `At full pond (${full.toFixed(2)})` : `${Math.abs(d).toFixed(2)} ft ${d < 0 ? 'below' : 'above'} full pond (${full.toFixed(2)})`;
    $('fl-fill').style.width = Math.max(0, Math.min(100, (f.sml_ft - 785) / (full - 785) * 100)) + '%';
  }
  if (f.lee_ft != null) {
    const d = f.lee_ft - LEE_FULL;
    $('fl-lee').textContent = f.lee_ft.toFixed(2);
    $('fl-leed').textContent = Math.abs(d) < 0.005 ? `At full pond (${LEE_FULL.toFixed(2)})` : `${Math.abs(d).toFixed(2)} ft ${d < 0 ? 'below' : 'above'} full (${LEE_FULL.toFixed(0)})`;
  }
  $('fl-lout').textContent = fmtN(f.lee_out_cfs);
  $('fl-out').textContent = f.lee_out_cfs == null ? '--' : fmtN(f.lee_out_cfs) + ' cfs';
  $('fl-lday').textContent = f.lee_out_day_cfs == null ? 'last hour average' : `24-hr average ${fmtN(f.lee_out_day_cfs)} cfs`;
  $('fl-in').textContent = f.inflow_cfs == null ? '--' : fmtN(f.inflow_cfs) + ' cfs';
  $('fl-net').textContent = f.net_cfs == null ? '--' : fmtS(f.net_cfs) + ' cfs';
  $('fl-net').className = f.net_cfs > 0 ? 'f-green' : f.net_cfs < 0 ? 'f-red' : '';
  const cd = f.change_days || 0;
  $('fl-chl').textContent = (cd >= 29 || !cd ? '30' : cd) + '-day change';
  $('fl-ch').textContent = f.change_ft == null ? (f.sml_ft == null ? '--' : 'building') : (f.change_ft > 0 ? '+' : f.change_ft < 0 ? '−' : '') + Math.abs(f.change_ft).toFixed(2) + ' ft';
  $('fl-ch').className = f.change_ft == null ? '' : f.change_ft >= 0 ? 'f-blue' : 'f-orange';
  const t = v => v ? tm(new Date(v)) : '--';
  const stale = f.aep_time && (Date.now() - new Date(f.aep_time).getTime()) > 3 * 3.6e6;
  $('fl-time').innerHTML = `USGS ${t(f.usgs_time)} &middot; <span class="${stale ? 'stale' : ''}">AEP ${t(f.aep_time)}</span>` +
    (!f.gauges && f.sml_ft == null ? ' &middot; <span class="stale">waiting for first reading</span>' : '');
}

// ------------------------------------------------------------------ lake map
// The display's lake map is a 1920x1200 picture of the whole lake; the phone shows the part with the water,
// scaled to the screen width, with pins on it and the details in cards underneath.
const PM_W = 1920, PM_H = 1200, PM_LAT = 37.118, PM_LON = -79.672, PM_RES = 156543.03392 / 2 ** 13 / 0.6;
const PM_CROP = [470, 110, 1440, 1060];               // x, y, width, height of the part shown
const PM_DAM = [__DAMLAT__, __DAMLON__], PM_HOME = [CFG.lat, CFG.lon];
function lmUpd(u) {   // "10/22/2026 4:43 PM" -> "Prices updated Oct 22" (year added if it isn't this year)
  const m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})/.exec(u || '');
  if (!m) return u ? 'Prices updated ' + u.split(' ')[0] : '';
  const d = new Date(+m[3], m[1] - 1, +m[2]), now = new Date();
  const opt = {month: 'short', day: 'numeric'};
  if (d.getFullYear() !== now.getFullYear()) opt.year = 'numeric';
  return 'Prices updated ' + d.toLocaleDateString('en-US', opt);
}
const PM_GAS = '<svg viewBox="0 0 24 24"><path fill="currentColor" d="M4 3h9a1 1 0 0 1 1 1v8h1.5A2.5 2.5 0 0 1 18 14.5V18a1 1 0 0 0 2 0V9.4l-2.7-2.7 1.4-1.4 3 3c.2.2.3.4.3.7V18a3 3 0 0 1-6 0v-3.5a.5.5 0 0 0-.5-.5H14v6h1v2H2v-2h1V4a1 1 0 0 1 1-1zm1 2v5h7V5H5z"/></svg>';
const PM_DAMIC = '<svg viewBox="0 0 24 24"><path fill="currentColor" d="M3 4h4l3 16H3V4zm6 0h12v3H9.6L9 4zm1.2 5H21v3H10.8l-.6-3zm1 5H21v3h-9.2l-.6-3z"/></svg>';
const pmMerc = (lat, lon) => [lon * 20037508.34 / 180, Math.log(Math.tan((90 + lat) * Math.PI / 360)) * 6378137];
function pmXY(lat, lon, k) {   // phone pixels inside the map box
  const [cx, cy] = pmMerc(PM_LAT, PM_LON), [px, py] = pmMerc(lat, lon);
  return [(PM_W / 2 + (px - cx) / PM_RES - PM_CROP[0]) * k, (PM_H / 2 - (py - cy) / PM_RES - PM_CROP[1]) * k];
}
function pmSeen(iso) {
  if (!iso) return '--';
  const d = new Date(iso), o = {month: 'short', day: 'numeric'};
  if (d.getFullYear() !== new Date().getFullYear()) o.year = 'numeric';
  return d.toLocaleDateString([], o) + ', ' + tm(d);
}
function renderMap() {
  if (pane !== 'map' || !S) return;
  const D = S.lakemap || {}, F = S.flow || {}, box = $('pm-box'), k = box.clientWidth / PM_CROP[2];
  if (!k) return;
  box.style.height = Math.round(PM_CROP[3] * k) + 'px';
  for (const [id, src] of [['pm-water', '/lakemap/water.png'], ['pm-roads', '/lakemap/roads.png']]) {
    const im = $(id);
    if (!im.getAttribute('src')) im.src = src;
    im.style.width = PM_W * k + 'px'; im.style.left = -PM_CROP[0] * k + 'px'; im.style.top = -PM_CROP[1] * k + 'px';
  }
  const net = F.net_cfs, col = net > 0 ? '#5cd18a' : net < 0 ? '#ff6b5b' : '#9fb3c8', fmt = v => v == null ? '--' : Math.round(v).toLocaleString('en-US');
  let m = '';
  const [hx, hy] = pmXY(PM_HOME[0], PM_HOME[1], k);
  m += `<div class="pm-pin" style="left:${hx}px;top:${hy}px;background:#e23b3b"></div><div class="pm-home" style="left:${hx}px;top:${hy}px">${esc(CFG.label)}</div>`;
  (D.marinas || []).forEach(g => {
    if (g.lat == null) return;
    const [x, y] = pmXY(g.lat, g.lon, k), lo = (g.prices || []).reduce((a, p) => a == null || p.price < a ? p.price : a, null);
    m += `<div class="pm-pin" style="left:${x}px;top:${y}px;background:#ffb020"></div>` +
         `<div class="pm-tag${/Bridgewater/.test(g.name) ? ' r' : ''}" style="left:${x}px;top:${y}px">${esc(g.name.replace(/ Marina$/, ''))}${lo != null ? ' $' + lo.toFixed(2) : ''}</div>`;
  });
  const [dx, dy] = pmXY(PM_DAM[0], PM_DAM[1], k);
  m += `<div class="pm-pin" style="left:${dx}px;top:${dy}px;background:${col}"></div>` +
       `<div class="pm-tag r" style="left:${dx}px;top:${dy}px;color:${col}">Dam ${net == null ? '' : (net > 0 ? '+' : net < 0 ? '−' : '') + fmt(Math.abs(net)) + ' cfs'}</div>`;
  (D.boats || []).forEach(b => {
    const [x, y] = pmXY(b.lat, b.lon, k);
    m += `<div class="pm-pin" style="left:${x}px;top:${y}px;width:11px;height:11px;margin:-5.5px 0 0 -5.5px;background:${b.on_water ? '#5cd18a' : '#fff'};border-color:#e2455a"></div>` +
         (b.key ? `<div class="pm-boat" data-k="${esc(b.key)}" style="left:${x}px;top:${y}px"><img src="/lakemap/${esc(b.key)}.webp" alt=""></div>` : '');
  });
  $('pm-marks').innerHTML = m;
  // gas
  $('pm-gas').innerHTML = (D.marinas || []).map(g => {
    const upd = lmUpd(g.updated);
    return `<div class="gas"><span class="ic">${PM_GAS}</span><div><div class="mname">${esc(g.name)}</div><div class="msub">${esc(upd)}</div></div></div>` +
      ((g.prices || []).map(p => `<div class="gasrow"><span>${esc(p.grade.replace(/ ?10% Ethanol/i, ' E10'))}</span><b>$${p.price.toFixed(2)}</b></div>`).join('') ||
       '<div class="gasrow"><span>No price listed</span><b>--</b></div>');
  }).join('<div class="mgap"></div>') || '<div class="sub">Waiting for marina gas prices</div>';
  // dam
  $('pm-dam').innerHTML = `<div class="gas"><span class="damic" style="background:${col};color:#fff">${PM_DAMIC}</span><div><div class="mname">Smith Mtn Dam</div>` +
    `<div class="msub">Net flow${net == null ? '' : net > 0 ? ' &middot; lake filling' : net < 0 ? ' &middot; lake dropping' : ' &middot; steady'}</div></div>` +
    `<div style="margin-left:auto;font-size:30px;font-weight:800;color:${col}">${net == null ? '--' : (net > 0 ? '+' : net < 0 ? '&minus;' : '') + fmt(Math.abs(net))}` +
    `<small style="font-size:14px;margin-left:3px">cfs</small></div></div>` +
    `<div class="msub" style="margin:8px 0 0 52px;font-size:13px">Inflow ${fmt(F.inflow_cfs)} &middot; Outflow ${fmt(F.lee_out_cfs)} cfs</div>`;
  // food boats
  $('pm-boats').innerHTML = '<div class="lbl">Food boats</div>' + ((D.boats || []).map(b =>
    `<div class="boat" id="pm-b-${esc(b.key || '')}">${b.key ? `<img src="/lakemap/${esc(b.key)}.webp" alt="">` : '<div></div>'}<div>` +
    `<div class="mname" style="font-size:16px">${esc(b.name)}</div><div class="st" style="color:${b.on_water ? '#5cd18a' : '#ff8a65'}">${b.on_water ? 'On the water' : 'Off the water'}</div>` +
    `<div class="kv">Last seen <b>${pmSeen(b.seen)}</b><br>Position <b>${b.lat.toFixed(4)}, ${b.lon.toFixed(4)}</b>` +
    (b.battery ? `<br>Tracker battery <b>${esc(b.battery)}</b>` : '') + `</div></div></div>`).join('') || '<div class="sub" style="margin-top:6px">No boat positions yet</div>');
  const err = D.error ? 'SML+ is not answering. Showing the last data.' : (!D.marinas && !D.boats ? 'Waiting for SML+ data' : '');
  $('pm-err').textContent = err; $('pm-err').style.display = err ? 'block' : 'none';
}
$('pm-marks').addEventListener('click', e => {   // tap a boat on the map: jump to its card
  const b = e.target.closest('.pm-boat'), c = b && $('pm-b-' + b.dataset.k);
  if (!c) return;
  c.scrollIntoView({behavior: 'smooth', block: 'center'});
  c.classList.remove('hl'); void c.offsetWidth; c.classList.add('hl');
});
// Weather pop-ups: tap a card with an (i), tap anywhere to close
let bxKind = null;
function bxFill() {
  if (bxKind && bxKind.startsWith('wx:')) return wxFill(bxKind.slice(3));
  const W = (S && S.weather) || {};
  const [title, html] = bxPop(bxKind, W, true);
  $('bx-title').textContent = title; $('bx-body').innerHTML = html;
}
const bxOpen = kind => { bxKind = kind; bxFill(); $('bx-back').classList.add('show'); $('bx-pop').scrollTop = 0; };
document.querySelectorAll('.bx-tap').forEach(t => t.addEventListener('click', () => bxOpen(t.dataset.pop)));
$('w-days').addEventListener('click', e => { const c = e.target.closest('[data-pop]'); if (c) bxOpen(c.dataset.pop); });   // a forecast day: its hours
$('bx-back').addEventListener('click', e => {
  const t = e.target.closest('.wxtabs button');
  if (t) { wxMark(t.dataset.k); bxKind = 'wx:' + t.dataset.k; bxFill(); wxRender(); return; }
  bxKind = null; $('bx-back').classList.remove('show'); });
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
  $('w-hum').textContent = T.humidity == null ? '--' : `${T.humidity}%`; $('w-hum2').textContent = T.humidity == null ? '' : zoneOf(HUM_ZONES, T.humidity)[3];
  $('w-dew').innerHTML = `${fx(T.dew, 0)}&deg;`; $('w-dew2').textContent = T.dew == null ? '' : dewWord(Math.round(T.dew));
  $('w-rain').textContent = `${fx(R.today, 2)}"`;
  $('w-rain2').textContent = `${R.raining ? 'Raining now · ' : ''}Month ${fx(R.month, 2)}" · Year ${fx(R.year, 1)}"`;
  $('w-baro').textContent = fx(B.now, 2);
  $('w-baro2').textContent = `${B.trend_word} · ${B.outlook || ''}`;
  if (bxKind) bxFill();
  $('w-uv').innerHTML = `${fx(So.uv)} <span style="font-size:15px;color:${UVCOLOR[So.uv_level] || 'inherit'}">${So.uv_level}</span>`;
  // sun: same path picture as the display
  $('s-rise').textContent = So.sunrise || '--'; $('s-set').textContent = So.sunset || '--';
  $('s-tag').textContent = So.left_to ? `${So.left_to} in ${So.left_hrs}h ${So.left_mins}m` : '';
  $('s-tag').className = 'suntag' + (So.left_to === 'Sunrise' ? ' night' : '');
  $('s-len').textContent = So.noon ? `${So.day_hrs}h ${So.day_mins}m daylight` : '';
  $('s-noon').textContent = So.noon ? `Solar noon ${So.noon}` : '';
  drawSun(So, W.is_day);
  // next 5 days (Open-Meteo)
  const D = W.days || [];
  $('w-days').innerHTML = D.length ? D.map(d => `<div class="dy" data-pop="day:${esc(d.date)}"><span class="dn">${esc(d.day)}</span><svg viewBox="0 0 100 100">${skyIcon(d.group, true)}</svg>
      <span class="hl"><span class="hi">${fx(d.high, 0)}&deg;</span> <span class="lo">${fx(d.low, 0)}&deg;</span></span>
      <span class="rw"><span class="rc">${d.rain_chance ?? '--'}% rain</span>${d.wind == null ? '' : '<br>' + d.wind + ' mph ' + esc(d.wind_dir || '')}</span><span class="go">&rsaquo;</span></div>`).join('')
    : '<div class="sub">Forecast not available right now</div>';
  renderPhoneMoon();
  $('w-range').innerHTML = `${fx(T.low, 0)}&deg; / ${fx(T.high, 0)}&deg;`;
  $('w-range2').textContent = `Low ${T.low_time} · High ${T.high_time}`;
  const srcs = W.sources || {};
  document.querySelectorAll('.src[data-src]').forEach(el => {
    const v = srcs[el.dataset.src] === 'station' ? 'station' : 'model';
    el.className = 'src ' + v; el.textContent = v === 'station' ? 'STATION' : 'MODEL';
  });
  const st = W.station || {};
  $('w-srcline').textContent = st.fresh && st.brand === 'Tempest' ? 'Tempest Live - STB'
    : (st.fresh ? `${st.brand || 'Weather'} station live` : 'Open-Meteo estimates') + ' · ' + W.place;
}
function renderPhoneMoon() {   // Weather page moon card + the two moon rows on the METAR page (same math as the display)
  const now = new Date(), P = moonPhase(now), fmt = d => d.toLocaleDateString([], {month: 'short', day: 'numeric'});
  $('w-moon').innerHTML = `<div class="moonnow">${moonIcon(P.pos)}<div><b>${P.name}</b><span class="sub">${P.lit}% lit</span></div></div>` +
    `<div class="moonnx">${P.next.map(e => `<div>${moonIcon(e.q / 4)}<div class="n">${MOON_NAMES[e.q]}</div><div class="d">${fmt(e.when)}</div></div>`).join('')}</div>`;
  const R = moonRiseSet(now), wax = P.pos < .5 ? 'waxing' : 'waning';
  $('m-moon').innerHTML = `${moonIcon(P.pos)}${P.lit}% <small>${P.lit >= 99 || P.lit <= 1 ? P.name.toLowerCase() : wax}</small>`;
  const first = R.up ? ['Sets', R.set] : ['Rises', R.rise], second = R.up ? ['rises', R.rise] : ['sets', R.set];
  $('m-moonrow').className = 'mrow ' + (R.up ? 'mup' : 'mdown');
  $('m-moonup').textContent = R.up ? 'Moon up now' : 'Moon down';
  $('m-moonrs').innerHTML = `${first[0]} ${first[1] ? tm(first[1]) : '--'} &middot; ${second[0]} ${second[1] ? tm(second[1]) : '--'}`;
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
                    ` OR (STATE_NAME = 'West Virginia' AND PLACE_NAME = 'Charleston')) AND PLACE_NAME NOT IN ('Lexington-Fayette', 'Hampton', 'Chesapeake', 'Winston-Salem', 'High Point', 'Cary', 'Concord')`;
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
__MILICONS__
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
const unseen = a => !(seen[a.hex] && Date.now() - seen[a.hex] < CFG.alertQuiet * 60e3);
const markSeen = a => { const h = typeof a === 'string' ? a : a && a.hex; if (!h) return; seen[h] = Date.now();
  for (const k in seen) if (Date.now() - seen[k] > 6 * 3600e3) delete seen[k]; saveSeen(); };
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
      (milKind(a) ? `<g transform="rotate(${a.trk || 0}) scale(${sc})">${milSvg(milKind(a), col, a.alt !== 'ground', '#000', '#f2f6fa')}</g>`
      : isChinook(a) ? `<g transform="rotate(${a.trk || 0}) scale(${sc * 1.15})">${chinookSvg(col, a.alt !== 'ground', '#000', '#f2f6fa')}</g>`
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
    (await reg.getNotifications()).forEach(n => { if (n.tag && !n.tag.startsWith('wx-') && !active.has(n.tag)) n.close(); });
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
        : `<div class="route none">${'loading' in d ? 'Looking up the route…' : r && r.unmatched ? "Today's route isn't on file" : p.squawk === '1200' ? 'VFR flight · no flight plan filed' : p.kind === 'private' ? 'Private flight · route not public' : 'Route not published'}</div>`}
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
  const fg = mil ? '#fff' : '#111', bg = mil ? '#4b5320' : '#ffd400';   // military olive drab, helicopters yellow
  box.classList.toggle('mil', mil); box.classList.toggle('heli', !mil);
  box.dataset.hex = a.hex;
  box.innerHTML = (milKind(a) ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0})">${milSvg(milKind(a), fg, true, bg, fg, true)}</g></svg>`
    : isChinook(a) ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0}) scale(1.2)">${chinookSvg(fg, true, bg, fg)}</g></svg>`
    : heli ? `<svg viewBox="-24 -24 48 48"><g transform="rotate(${a.trk || 0})"><path d="${HELI_BODY}" fill="${fg}" transform="scale(1.5)"/><g transform="translate(0,-3)"><g class="rotor"><path d="M-20,-1.6 L20,-1.6 L20,1.6 L-20,1.6 Z M-1.6,-20 L1.6,-20 L1.6,20 L-1.6,20 Z" fill="${fg}"/></g></g></g></svg>`
      : `<svg viewBox="-24 -24 48 48"><circle r="21" fill="none" stroke="${fg}" stroke-width="3"/><path d="M0,-17 L4,-5.5 L16.2,-5.3 L6.5,2 L10,13.8 L0,6.8 L-10,13.8 L-6.5,2 L-16.2,-5.3 L-4,-5.5 Z" fill="${fg}"/></svg>`) +
    `<div class="t"><div>${mil && heli ? 'MILITARY HELICOPTER' : heli ? 'HELICOPTER' : 'MILITARY AIRCRAFT'} NEARBY${list.length > 1 ? ` · +${list.length - 1}` : ''}</div>` +
    `<div>${esc(nameOf(a))} · ${esc((a.typeName || a.type || '').replace(/ helicopter$/i, ''))}</div>` +
    `<div>${nm(a.dist)} NM ${cmp16(a.brg)} · ${altLong(a.alt)}${a.trk != null ? ' · heading ' + cmp16(a.trk) : ''}${rel}</div></div><div class="ax" id="ax">✕</div>`;
  box.classList.add('on');
}
$('alert').addEventListener('click', e => {
  const hex = $('alert').dataset.hex, a = tData && tData.aircraft.find(p => p.hex === hex);
  markSeen(hex);   // tapped or closed: quiet for this aircraft
  if (e.target.closest('#ax')) { checkAlerts(); return; }
  if (!a) return;
  if (tr < a.dist) tr = RANGES.find(r => r >= a.dist) || 50;
  go('traffic'); openSheet(hex);
});

// ------------------------------------------------------------------ weather warnings
var wxLabel = CFG.label;
__WXJS__
var wxList = [], wxSeen = {};
try { wxSeen = JSON.parse(localStorage.getItem('lw-wxseen') || '{}'); } catch (e) {}
const wxMark = k => { wxSeen[k] = Date.now(); for (const x in wxSeen) if (Date.now() - wxSeen[x] > 4 * 86400e3 && !wxList.some(a => a.key === x)) delete wxSeen[x];
  try { localStorage.setItem('lw-wxseen', JSON.stringify(wxSeen)); } catch (e) {} };
const wxT = t => wxTime(t).replace(/<\/?i>/g, '');
const wxLive = () => wxList.filter(a => !a.ends || a.ends > Date.now() / 1000);
function wxRender() {   // weather warnings in the red banner, lake water alerts in the teal one under it
  for (const [id, mine] of [['wxalert', a => wxGrp(a) === 'wx'], ['wqalert', a => wxGrp(a) !== 'wx']]) {
    const live = wxLive().filter(mine), fresh = live.filter(a => !wxSeen[a.key]), box = $(id);
    const a = fresh[0] || live[0];
    if (!a) { box.className = ''; box.dataset.key = ''; continue; }
    box.dataset.key = a.key;
    const g = wxGrp(a), cls = g === 'wx' ? '' : ' ' + g;
    if (fresh.length) {
      const soon = a.starts && a.starts > Date.now() / 1000 + 300;
      const when = g === 'aep' ? 'Posted ' + wxT(a.posted) + ' \u00B7 ' : g === 'water' ? 'Sampled ' + wxDay(a.sampled) + ' \u00B7 ' :
        (soon ? 'Starts ' + wxT(a.starts) + ' \u00B7 ' : '') + (a.ends ? 'Until ' + wxT(a.ends) + ' \u00B7 ' : '');
      box.className = 'on' + cls;
      box.innerHTML = `<div class="r">${wxIcon(a)}<div class="t"><div>${wxSrc(a, true)}${fresh.length > 1 ? ` \u00B7 +${fresh.length - 1}` : ''}</div>` +
        `<div>${esc(a.event)}</div><div>${when}${esc(a.area)}${wxWhere(a)}</div></div><div class="ax">\u2715</div></div>` +
        (a.todo || a.what ? `<div class="todo"><b>${a.todo ? 'WHAT TO DO' : 'WHAT'}</b>${esc(a.todo || a.what)}</div>` : '');
    } else {
      box.className = 'on slim' + cls;
      box.innerHTML = `<div class="r">${wxIcon(a)}<div class="s">${esc(a.event)}${a.group === 'water' ? (a.place ? `<small>${esc(a.place)}</small>` : '') : a.ends ? `<small>until ${wxT(a.ends)}</small>` : ''}${live.length > 1 ? `<small>+${live.length - 1}</small>` : ''}</div><div>\u203A</div></div>`;
    }
  }
  if (bxKind && bxKind.startsWith('wx:') && $('bx-back').classList.contains('show')) bxFill();
}
function wxFill(key) {
  const live = wxLive(), a = live.find(x => x.key === key) || live[0];
  if (!a) { $('bx-back').classList.remove('show'); bxKind = null; return; }
  const g = wxGrp(a), when = a.group === 'water' ? (a.sampled ? 'Sampled ' + wxDay(a.sampled) + ' \u00B7 ' : '') : a.ends ? 'Until ' + wxT(a.ends) + ' \u00B7 ' : '';
  $('bx-title').innerHTML = `<div class="wxhd ${g}"><b>${esc(a.event)}</b><span>${when}${esc(a.area)}${wxWhere(a)}</span></div>`;
  $('bx-body').innerHTML = (live.length > 1 ? `<div class="wxtabs">${live.map(x => `<button data-k="${esc(x.key)}" class="${x.key === a.key ? 'on ' : ''}${wxGrp(x)}">${esc(x.event)}</button>`).join('')}</div>` : '') +
    (g === 'water' ? wqMini(a, Math.min(innerWidth - 40, 360), 200) : '') +
    `<div class="wxt ${g}">${wxParas(a)}<p style="color:#8aa0b8;font-size:13px">${wxIssued(a)}${esc(a.sender)}</p></div>`;
}
function wxOpen(key) { wxMark(key); bxKind = 'wx:' + key; bxFill(); $('bx-back').classList.add('show'); wxRender(); }
for (const id of ['wxalert', 'wqalert']) $(id).addEventListener('click', e => {
  const k = $(id).dataset.key; if (!k) return;
  if (e.target.closest('.ax')) { wxMark(k); wxRender(); return; }
  wxOpen(k);
});
async function wxPoll() { try { wxList = (await api('/api/wx-alerts')).alerts || []; } catch (e) { return; } wxRender(); }

// ------------------------------------------------------------------ push notifications
const pushOK = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone;
async function pushSub() { if (!pushOK) return null; const r = await navigator.serviceWorker.getRegistration('/'); return r && r.pushManager.getSubscription(); }
async function pushUI() {
  const sub = await pushSub().catch(() => null);
  $('pushon').style.display = sub ? 'none' : ''; $('pushtest').style.display = sub ? '' : 'none'; $('pushoff').style.display = sub ? '' : 'none';
  if (!pushOK) $('pushmsg').textContent = standalone ? 'This phone does not support notifications (iOS 16.4 or newer is needed).'
    : 'To get alerts, add Lakewatch to your Home Screen first (Share \u2192 Add to Home Screen), then open it from there.';
  else if (sub) $('pushmsg').textContent = `Alerts are on for this phone: weather warnings, lake water alerts, and helicopters and military aircraft within ${CFG.alertNm} NM.`;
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
wxPoll(); setInterval(wxPoll, 30000);
setInterval(() => { if (!tOn) tRefresh(); }, 20000); tRefresh();
document.addEventListener('visibilitychange', () => { if (!document.hidden) { refresh(); tRefresh(); wxPoll(); } });
let startPane = 'weather';             // the app opens on Weather, like the display; an update reload keeps the page you were on
try { if (location.search.startsWith('?v=')) startPane = sessionStorage.getItem('lw-pane') || 'weather'; } catch (e) {}
if (location.search.startsWith('?v=')) history.replaceState(null, '', '/');
const linkHex = new URLSearchParams(location.search).get('hex');      // opened from an alert notification
const linkWx = new URLSearchParams(location.search).get('wx');        // opened from a weather warning notification
if (linkWx) {
  history.replaceState(null, '', '/'); go('weather');
  (async function wait(n) { if (wxList.length) wxOpen(linkWx); else if (n < 20) setTimeout(() => wait(n + 1), 500); })(0);
} else if (linkHex) {
  history.replaceState(null, '', '/');
  go('traffic');
  (async function wait(n) {
    const a = tData && tData.aircraft.find(p => p.hex === linkHex);
    if (a) { if (tr < a.dist) { tr = RANGES.find(r => r >= a.dist) || 50; tLayout(); } openSheet(linkHex); }
    else if (n < 20) setTimeout(() => wait(n + 1), 500);
  })(0);
} else go(TITLES[startPane] ? startPane : 'weather');
</script>
</body></html>
"""

PAGE = PAGE.replace("__MILICONS__", MIL_JS).replace("__WXJS__", WX_JS)
PHONE_PAGE = PHONE_PAGE.replace("__MILICONS__", MIL_JS).replace("__WXJS__", WX_JS)
SKY_JS = PAGE[PAGE.index("const ICONS = {"):PAGE.index("function moonPhase")]
# The phone's Weather and METAR pages draw the sun path and moon phases with the display's own code.
SKY_JS += (PAGE[PAGE.index("function drawSun("):PAGE.index("function renderWeather(")] +
           PAGE[PAGE.index("const MOON_NAMES"):PAGE.index("function renderMoon(")] +
           PAGE[PAGE.index("const MOON_LAT"):PAGE.index("function renderMetarMoon(")]
           ).replace("__RLAT__", "CFG.lat").replace("__RLON__", "CFG.lon")
PHONE_VERSION = hashlib.sha1((PHONE_PAGE + SKY_JS + repr((ALERT_RANGE_NM, ALERT_HELICOPTERS, ALERT_MILITARY, ALERT_QUIET_MIN,
    TRAFFIC_LAT, TRAFFIC_LON, RADAR_ZOOM, RADAR_LABEL, LEESVILLE_FULL_FT, DAM_LAT, DAM_LON))).encode()).hexdigest()[:10]   # settings changes reload phones too
ICON_180 = base64.b64decode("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")
ICON_512 = base64.b64decode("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")
MANIFEST = json.dumps({"name": "Lakewatch", "short_name": "Lakewatch", "start_url": "/", "display": "standalone",
                       "background_color": "#0b1724", "theme_color": "#0b1724",
                       "icons": [{"src": "/icon-180.png", "sizes": "180x180", "type": "image/png"},
                                 {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]}).encode()

# The iPad version: the display's own page in a frame with the Pi screen's shape (16:10), as big as the iPad allows.
# The page sizes itself by its window, so everything sits where it does on the Pi; black fills the strips left over.
# (Don't shrink a 1920x1200 frame with a CSS transform instead: Safari's engine leaves part of it unpainted.)
TABLET_PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Lakewatch">
<meta name="theme-color" content="#000000">
<link rel="apple-touch-icon" href="/icon-180.png">
<link rel="manifest" href="/display.json">
<title>Lakewatch</title>
<style>
  html, body { margin:0; height:100%; background:#000; overflow:hidden; overscroll-behavior:none; touch-action:none; }
  #screen { position:fixed; left:0; top:0; border:0; }
  #sat { position:fixed; visibility:hidden; height:env(safe-area-inset-top); }
</style></head><body>
<iframe id="screen" src="/display/screen" title="Lakewatch display"></iframe><div id="sat"></div>
<script>
const VERSION = '__VERSION__', screenEl = document.getElementById('screen');
function fit() {
  const w = innerWidth, h = innerHeight, k = Math.min(w / 16, h / 10), sw = Math.round(k * 16), sh = Math.round(k * 10);
  // centered, but clear of the iPad's clock and battery line when there's room
  const top = Math.max((h - sh) / 2, Math.min(h - sh, document.getElementById('sat').offsetHeight));
  Object.assign(screenEl.style, {width: sw + 'px', height: sh + 'px', left: Math.round((w - sw) / 2) + 'px', top: Math.round(top) + 'px'});
}
fit(); addEventListener('resize', fit); addEventListener('orientationchange', () => setTimeout(fit, 300));

// Keep the iPad awake while this is on screen (needs https; the iPad drops the lock when the app is hidden).
let lock = null, asking = false;
async function stayAwake() {
  if (!navigator.wakeLock || document.hidden || asking || (lock && !lock.released)) return;
  asking = true;
  try { lock = await navigator.wakeLock.request('screen'); } catch (e) {}
  asking = false;
}
stayAwake();
screenEl.addEventListener('load', () => {          // some versions only allow it after a touch
  try { screenEl.contentDocument.addEventListener('pointerup', stayAwake, true); } catch (e) {}
});

// Pick up a new version after the Pi updates, and start fresh once a day. Only ever reload when the Pi has just
// answered, so a restart or a Wi-Fi drop leaves the last screen up instead of an error page.
const born = Date.now(); let hiddenAt = 0;
async function check(fresh) {
  try {
    const r = await fetch('/api/display-version', {cache: 'no-store'});
    if (r.status === 401) { location.replace('/login?next=display'); return; }
    if (!r.ok) return;
    if ((await r.json()).version !== VERSION || fresh || Date.now() - born > 24 * 3600 * 1000) location.reload();
  } catch (e) {}
}
setInterval(() => { check(false); stayAwake(); }, 60000);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { hiddenAt = Date.now(); return; }
  stayAwake(); check(hiddenAt && Date.now() - hiddenAt > 5 * 60000);   // back after a while: reload for current numbers
});
</script></body></html>
"""
TABLET_MANIFEST = json.dumps({"name": "Lakewatch", "short_name": "Lakewatch", "id": "/display", "start_url": "/display", "scope": "/",
                              "display": "standalone", "background_color": "#000000", "theme_color": "#000000",
                              "icons": json.loads(MANIFEST)["icons"]}).encode()


def tablet_version():
    return hashlib.sha1((TABLET_PAGE + display_page(tablet=True)).encode()).hexdigest()[:10]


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


# ------------------------------------------------------- weather warnings ---
# NWS warnings for the counties above, plus lightning and freeze alerts from the
# weather station. The display and phone show them as red pop-ups; phones that
# turned on alerts also get a lock-screen notice.

NWS_ALERTS_URL = "https://api.weather.gov/alerts/active?area=VA&status=actual"
WX_KIND = [("Tornado", "tornado"), ("Thunderstorm", "storm"), ("Flood", "flood"), ("Ice", "ice"),
           ("Winter", "snow"), ("Blizzard", "snow"), ("Wind", "wind")]
_wxalerts = {"alerts": [], "checked": 0, "error": None}
_wx_pushed = {}      # alert key -> time a push went out
_lightning_ep = None # [first, last] strike time of the current nearby storm


def _inside(lat, lon, geom):
    """Is the point inside a GeoJSON Polygon / MultiPolygon (outer rings only)?"""
    if not geom:
        return None
    polys = [geom["coordinates"]] if geom.get("type") == "Polygon" else geom.get("coordinates") or []
    for poly in polys:
        ring, inside = poly[0], False
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
        if inside:
            return True
    return False


def _nws_section(text, *names):
    """'HAZARD...60 mph wind gusts.' or '* WHAT...Heavy snow.' from an NWS description."""
    for n in names:
        m = re.search(r"(?:^|\n)\s*\*?\s*" + n + r"\.\.\.(.+?)(?=\n\s*\n|\n\s*\*|\n[A-Z ]{4,}\.\.\.|$)", text or "", re.S)
        if m:
            return " ".join(m.group(1).split())
    return ""


def _first_sentences(text, limit=170):
    t = " ".join((text or "").split())
    out = ""
    for sent in re.split(r"(?<=[.!])\s+", t):
        if out and len(out) + len(sent) > limit:
            break
        out = (out + " " + sent).strip()
    if len(out) > limit + 60:
        out = out[:limit].rsplit(" ", 1)[0] + "\u2026"
    return out[:1].upper() + out[1:].lower() if out.isupper() else out


def _ts(iso):
    try:
        return datetime.fromisoformat(iso).timestamp() if iso else None
    except ValueError:
        return None


def nws_alerts():
    req = urllib.request.Request(NWS_ALERTS_URL, headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        feats = json.loads(r.read()).get("features", [])
    out, now = [], time.time()
    for f in feats:
        p = f.get("properties") or {}
        ev = p.get("event", "")
        if ev not in WX_ALERT_EVENTS or p.get("messageType") == "Cancel":
            continue
        same = [c for c in (p.get("geocode") or {}).get("SAME", []) if c in WX_ALERT_COUNTIES]
        if not same:
            continue
        vtec = ((p.get("parameters") or {}).get("VTEC") or [""])[0]
        m = re.match(r"/\w\.(\w+)\.(\w+)\.(\w+)\.(\w)\.(\d+)\.", vtec)
        if m and m.group(1) in ("CAN", "EXP"):
            continue
        ends = _ts(p.get("ends")) or _ts(p.get("expires"))
        if ends and ends < now:
            continue
        names = [WX_ALERT_COUNTIES[c] for c in WX_ALERT_COUNTIES if c in same]
        here = _inside(RADAR_LAT, RADAR_LON, f.get("geometry"))
        desc, instr = p.get("description") or "", p.get("instruction") or ""
        what = _nws_section(desc, "HAZARD", "WHAT")
        out.append({
            "key": ".".join(m.group(2, 3, 4, 5)) if m else p.get("id", ""), "event": ev, "source": "nws",
            "kind": next((k for w, k in WX_KIND if w in ev), "storm"),
            "area": " and ".join(names) + (" counties" if len(names) > 1 else " County"),
            "here": here, "starts": _ts(p.get("onset")) or _ts(p.get("effective")), "ends": ends,
            "sent": _ts(p.get("sent")), "what": _first_sentences(what, 140),
            "todo": _first_sentences(instr), "headline": p.get("headline") or ev,
            "text": desc.strip(), "instruction": instr.strip(), "sender": p.get("senderName") or "NWS"})
    merged = {}
    for a in out:                     # one warning can come in several pieces (one per county); join them
        b = merged.get(a["key"])
        if not b:
            merged[a["key"]] = a
            continue
        names = [n for n in WX_ALERT_COUNTIES.values() if n in b["area"] or n in a["area"]]
        b["area"] = " and ".join(names) + (" counties" if len(names) > 1 else " County")
        b["here"] = True if True in (a["here"], b["here"]) else b["here"] if b["here"] is not None else a["here"]
        b["ends"] = max(filter(None, [a["ends"], b["ends"]]), default=None)
    return sorted(merged.values(), key=lambda a: WX_ALERT_EVENTS.index(a["event"]))


def station_alerts():
    """Lightning close by and freezing temperatures, from a live weather station (Tempest)."""
    out, now = [], time.time()
    with _st_lock:
        hist = list(_station["history"][-90:])
        strike = dict(_station["last_strike"]) if _station.get("last_strike") else None
        brand = _station.get("brand") or "Station"
    if not hist:
        return out
    last = hist[-1]
    try:
        if (datetime.now() - datetime.fromisoformat(last["t"])).total_seconds() > STATION_STALE_MIN * 60:
            return out
    except (KeyError, ValueError):
        return out
    st = (strike or {}).get("ts") or last.get("lightning_time")
    km = (strike or {}).get("km") if strike and strike.get("ts") == st else last.get("lightning_km")
    global _lightning_ep
    if LIGHTNING_ALERT_MI and st and km and now - st < 30 * 60 and km * 0.621371 <= LIGHTNING_ALERT_MI:
        mi = max(1, round(km * 0.621371))
        if not _lightning_ep or st - _lightning_ep[1] > 30 * 60:     # a new storm: a new pop-up, even if the last one was closed
            _lightning_ep = [st, st]
        _lightning_ep[1] = max(_lightning_ep[1], st)
        out.append({"key": f"lightning-{int(_lightning_ep[0])}", "event": "Lightning Nearby", "source": "station",
                    "kind": "lightning", "area": f"About {mi} mile{'s' if mi != 1 else ''} from {RADAR_LABEL}",
                    "here": True, "starts": st, "ends": st + 30 * 60, "sent": st,
                    "what": f"Last strike {datetime.fromtimestamp(st).strftime('%-I:%M %p')}, about {mi} miles away.",
                    "todo": "Get off the lake and go indoors. Stay in for 30 minutes after the last thunder.",
                    "headline": "Lightning nearby", "text": f"The {brand} weather station picked up a lightning strike about {mi} miles from {RADAR_LABEL} "
                    f"at {datetime.fromtimestamp(st).strftime('%-I:%M %p')}. It counts strikes it can hear; the distance is an estimate.",
                    "instruction": "If you can hear thunder, you are close enough to be struck. Get off the water and away from docks, "
                    "and wait 30 minutes after the last strike before going back out.", "sender": f"{brand} weather station"})
    temps = [(datetime.fromisoformat(r["t"]).timestamp(), r["tempf"]) for r in hist if r.get("tempf") is not None]
    if FREEZE_ALERT_F is not None and temps:
        t_now = temps[-1][1]
        old = [t for ts, t in temps if now - ts > 50 * 60]
        rate = (t_now - old[-1]) if old else 0          # degrees in the last hour or so
        if t_now <= FREEZE_ALERT_F or (t_now <= FREEZE_ALERT_F + 3 and rate < -0.5):
            day = (datetime.now() - timedelta(hours=12)).strftime("%Y%m%d")   # one per night, noon to noon
            out.append({"key": "freeze-" + day, "event": "Freeze Alert", "source": "station", "kind": "freeze",
                        "area": f"{round(t_now)}\u00b0F at {RADAR_LABEL}" + (" and falling" if rate < -0.5 else ""),
                        "here": True, "starts": now, "ends": None, "sent": now,
                        "what": f"{round(t_now)}\u00b0F now" + (f", down {abs(round(rate))}\u00b0 in the last hour" if rate <= -1 else ""),
                        "todo": "Protect outdoor pipes and plants, and check the boat and lift.",
                        "headline": "Freezing temperatures", "text": f"The weather station reads {round(t_now)}\u00b0F at {RADAR_LABEL}.",
                        "instruction": "Drip faucets on outside walls, cover outdoor spigots and plants, and drain or heat any water "
                        "lines on the dock or boat.", "sender": f"{brand} weather station"})
    return out


# ------------------------------------------------------------ lake water alerts ---
# VDH harmful algae advisories (sampled May to October) and AEP notices that aren't the routine daily report.
# They ride along with the weather warnings (same pop-up, badge and phone push) but show in teal.
HAB_STATUS = {"Advisory": ("Harmful Algae Advisory", "Algae toxins at unsafe levels",
                           "Don\u2019t swim or wade in this part of the lake. Keep dogs out of the water. Rinse off if you touch it."),
              "Mat": ("Algal Mat Alert", "Algal mats found",
                      "Keep children and dogs away from the mats and the shoreline near them. Don\u2019t touch or handle them.")}
HAB_ADVICE = ("VDH advises people and pets to avoid contact with the water in the advisory area until algae and toxin levels "
              "return to acceptable levels. See a doctor if you or your pet have symptoms after contact, and call the VDH HAB "
              "hotline at (888) 238-6154. Fish from the area should be cleaned well, with the guts discarded.")
AEP_ROUTINE = re.compile(r"^\s*As of \d{1,2}:\d{2} this morning", re.I)
_hab_url = [HAB_POINTS_URL, 0]   # layer address, when it was last looked up


def hab_layer():
    if time.time() - _hab_url[1] > 86400:
        try:
            wm = json.loads(http(HAB_WEBMAP_URL))
            lyrs = list(wm.get("operationalLayers") or [])
            for l in list(lyrs):
                lyrs += l.get("layers") or []
            for l in lyrs:
                u, t = l.get("url") or "", l.get("title") or ""
                if "HAB" in u and "Point" in t and re.search(r"/FeatureServer/\d+$", u):
                    _hab_url[0] = u
                    break
        except Exception as e:
            print(f"HAB map lookup: {e}", flush=True)
        _hab_url[1] = time.time()
    return _hab_url[0]


def hab_alerts():
    w, s, e, n = HAB_BOX
    q = urllib.parse.urlencode({"where": "1=1", "geometry": f"{w},{s},{e},{n}", "geometryType": "esriGeometryEnvelope",
                                "inSR": 4326, "spatialRel": "esriSpatialRelIntersects", "outFields": "*", "outSR": 4326, "f": "json"})
    data = json.loads(http(hab_layer() + "/query?" + q))
    if "error" in data:
        raise RuntimeError(data["error"].get("message", "query failed"))
    latest = {}
    for f in data.get("features", []):
        a, g = f.get("attributes") or {}, f.get("geometry") or {}
        site = a.get("DEQID") or a.get("WaterbodyName") or ""
        if a.get("SampleDate") and (site not in latest or a["SampleDate"] > latest[site][0]["SampleDate"]):
            latest[site] = (a, g)
    out, now = [], time.time()
    for site, (a, g) in latest.items():
        st = HAB_STATUS.get(a.get("AdvisoryStatus"))
        t = a["SampleDate"] / 1000
        if not st or now - t > 150 * 86400:        # an advisory left on the map long after sampling stopped is old news
            continue
        name = re.sub(r"^#[\d/ ]+", "", a.get("WaterbodyName") or "").strip()
        name = re.sub(r"\bSmith Mtn\b", "Smith Mountain", name)
        m = re.match(r"(.*?)\s*\((.+)\)$", name)
        place = m.group(2) if m else name
        area = f"{m.group(1)}, {m.group(2)}" if m else name
        day = datetime.fromtimestamp(t).strftime("%b %-d")
        out.append({"key": f"hab-{site}-{a.get('AdvisoryStatus')}", "group": "water", "source": "vdh", "kind": "algae",
                    "event": st[0], "area": area, "place": place, "here": None, "starts": t, "ends": None, "sent": t,
                    "lat": g.get("y"), "lon": g.get("x"), "sampled": t,
                    "what": f"{st[1]} (sampled {day}).", "todo": st[2], "headline": st[0],
                    "text": f"Virginia Department of Health water sampling at {area}, {day}:\n\n"
                            f"RESULT...{a.get('SampleResult') or st[1]}.\n\nSTATUS...{st[1]}.",
                    "instruction": HAB_ADVICE, "sender": "Virginia Dept. of Health"})
    return out


def aep_notices():
    out, now = [], time.time()
    for r in json.loads(http(SMLPLUS_ALERTS_URL)) or []:
        text = (r.get("alert_text") or "").strip()
        if "AEP" not in (r.get("post_source") or "") or not text or AEP_ROUTINE.match(text):
            continue
        try:
            t = datetime.strptime(r.get("Last_Updated") or "", "%Y-%m-%d %H:%M:%S").replace(tzinfo=LAKE_TZ).timestamp()
        except ValueError:
            continue
        if now - t > 48 * 3600:
            continue
        low = text.lower()
        event = ("High Water Notice" if re.search(r"high water|flood|spill", low) else
                 "Drawdown Notice" if re.search(r"drawdown|draw down|lower(ing|ed)? the lake", low) else "AEP Lake Notice")
        first = re.split(r"(?<=[.!?])\s+", text)[0]
        out.append({"key": "aep-" + re.sub(r"\D", "", r["Last_Updated"]), "group": "water", "source": "aep", "kind": "aep",
                    "event": event, "area": first if len(first) <= 110 else first[:107].rstrip() + "\u2026",
                    "here": None, "starts": t, "ends": t + 48 * 3600, "sent": t, "posted": t,
                    "what": "", "todo": "", "headline": event, "text": text, "instruction": "",
                    "sender": r.get("post_source") or "AEP"})
    return out


def wx_alerts():
    with _lock:
        return dict(_wxalerts)


WX_PUSHED_FILE = DATA_DIR / "wx_pushed.json"


def wx_alert_loop():
    global _wxalerts
    nws, nws_at, err = [], 0, None
    hab, hab_at, aep, aep_at = [], 0, [], 0
    try:                                # warnings already sent to phones (so a restart doesn't send them again)
        _wx_pushed.update(json.loads(WX_PUSHED_FILE.read_text()))
    except Exception:
        pass
    while True:
        now = time.time()
        if WX_ALERTS and now - nws_at >= 60:
            try:
                nws, err = nws_alerts(), None
            except Exception as e:
                err = str(e)
                print(f"NWS alerts: {e}", flush=True)
                nws = [a for a in nws if not a["ends"] or a["ends"] > now]   # keep the last list while offline
            nws_at = now
        try:
            local = station_alerts()
        except Exception as e:
            print(f"station alerts: {e}", flush=True)
            local = []
        if WATER_ALERTS and now - hab_at >= 3 * 3600:      # VDH posts sample results a few times a week in season
            try:
                hab = hab_alerts()
            except Exception as e:
                print(f"algae advisories: {e}", flush=True)
            hab_at = now
        if WATER_ALERTS and now - aep_at >= 30 * 60:
            try:
                aep = aep_notices()
            except Exception as e:
                print(f"AEP notices: {e}", flush=True)
            aep_at = now
        aep = [a for a in aep if a["ends"] > now]
        alerts = nws + local + (hab + aep if WATER_ALERTS else [])
        with _lock:
            _wxalerts = {"alerts": alerts, "checked": nws_at, "error": err}
        if PHONE_PORT and alerts and push_subs():
            for a in alerts:
                if a["key"] in _wx_pushed:
                    continue
                _wx_pushed[a["key"]] = now
                until = f"Until {datetime.fromtimestamp(a['ends']).strftime('%-I:%M %p')}" if a.get("ends") else ""
                if a.get("ends") and datetime.fromtimestamp(a["ends"]).date() != datetime.now().date():
                    until = f"Until {datetime.fromtimestamp(a['ends']).strftime('%a %-I:%M %p')}"
                try:
                    DATA_DIR.mkdir(exist_ok=True)
                    WX_PUSHED_FILE.write_text(json.dumps(_wx_pushed))
                    push_all({"title": a["event"], "body": " \u00b7 ".join(x for x in (a["area"], until) if x) +
                              (f". {a['todo']}" if a.get("todo") else ""), "tag": "wx-" + a["key"], "url": "/?wx=" + a["key"]})
                except Exception as e:
                    print(f"weather push: {e}", flush=True)
        live = {a["key"] for a in alerts}             # an algae advisory can last weeks: one push, not one every 3 days
        for k in [k for k, t in _wx_pushed.items() if now - t > 3 * 86400 and k not in live]:
            del _wx_pushed[k]
        time.sleep(20)


SW_JS = b"""self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data.json(); } catch (x) { d = {title: 'Lakewatch', body: e.data ? e.data.text() : ''}; }
  e.waitUntil(self.registration.showNotification(d.title || 'Lakewatch',
    {body: d.body || '', icon: '/icon-180.png', badge: '/icon-180.png', tag: d.tag, data: {url: d.url || '/'}})
    .then(() => d.active ? self.registration.getNotifications() : [])
    .then(list => list.forEach(n => { if (n.tag && !n.tag.startsWith('wx-') && n.tag !== d.tag && !d.active.includes(n.tag)) n.close(); }))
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

    def _login(self, code=200, msg=""):
        page = LOGIN_PAGE.replace("__MSG__", msg)
        if self._to_display():
            page = page.replace('action="/login"', 'action="/login?next=display"')
        self._send(code, "text/html; charset=utf-8", page.encode())

    def _to_display(self):
        return self.path.partition("?")[2] == "next=display"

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
        if path == "/display.json":
            return self._send(200, "application/manifest+json", TABLET_MANIFEST, cache="max-age=86400")
        if path in ("/icon-180.png", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"):
            return self._send(200, "image/png", ICON_180, cache="max-age=86400")
        if path == "/icon-512.png":
            return self._send(200, "image/png", ICON_512, cache="max-age=86400")
        if path == "/login":
            return self._login()
        if path == "/sw.js":
            return self._send(200, "text/javascript", SW_JS)
        if not self._authed():
            if path.startswith("/api/"):
                return self._send(401, "application/json", b'{"error":"login"}')
            self.send_response(303)
            self.send_header("Location", "/login?next=display" if path.startswith("/display") else "/login")
            self.end_headers()
            return
        if path == "/":
            page = (PHONE_PAGE.replace("__TLAT__", str(TRAFFIC_LAT)).replace("__TLON__", str(TRAFFIC_LON))
                    .replace("__RLABEL__", RADAR_LABEL.replace("'", "")).replace("__RZOOM__", str(RADAR_ZOOM))
                    .replace("__ALERTNM__", str(ALERT_RANGE_NM))
                    .replace("__ALERTHELI__", "true" if ALERT_HELICOPTERS else "false")
                    .replace("__ALERTMIL__", "true" if ALERT_MILITARY else "false")
                    .replace("__ALERTQUIET__", str(ALERT_QUIET_MIN))
                    .replace("__LEEFULL__", str(LEESVILLE_FULL_FT))
                    .replace("__DAMLAT__", str(DAM_LAT)).replace("__DAMLON__", str(DAM_LON))
                    .replace("__SKYICONS__", SKY_JS).replace("__APPVER__", PHONE_VERSION))
            return self._send(200, "text/html; charset=utf-8", page.encode())
        if path == "/display":           # iPad: the display itself
            return self._send(200, "text/html; charset=utf-8", TABLET_PAGE.replace("__VERSION__", tablet_version()).encode())
        if path == "/display/screen":
            return self._send(200, "text/html; charset=utf-8", display_page(tablet=True).encode())
        if path == "/api/display-version":
            return self._send(200, "application/json", json.dumps({"version": tablet_version()}).encode())
        if path == "/api/push-key":
            return self._send(200, "application/json", json.dumps({"key": push_public_key()}).encode())
        if path.startswith(("/api/status", "/api/level-history", "/api/traffic", "/api/wx-alerts", "/api/aircraft", "/chart/", "/stock/", "/lakemap/")):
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
                        "body": f"You'll get a notice for weather warnings, and when a helicopter or military aircraft is within {ALERT_RANGE_NM} NM of {RADAR_LABEL}.",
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
            return self._login(429, "Too many tries. Wait 15 minutes.")
        if PHONE_PIN and hmac.compare_digest(pin, PHONE_PIN):
            self.send_response(303)
            self.send_header("Set-Cookie", f"lw={phone_token()}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Lax")
            self.send_header("Location", "/display" if self._to_display() else "/")
            self.end_headers()
        else:
            _pin_fails.append(now)
            time.sleep(1.5)            # slow down guessing
            self._login(msg="Wrong PIN")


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
    threading.Thread(target=lakemap_loop, daemon=True).start()
    threading.Thread(target=stock_prefetch_loop, daemon=True).start()
    threading.Thread(target=vrs_prewarm_loop, daemon=True).start()
    threading.Thread(target=wx_alert_loop, daemon=True).start()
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
                                                           " AND PLACE_NAME NOT IN ('Lexington-Fayette', 'Hampton', 'Chesapeake', 'Winston-Salem', 'High Point', 'Cary', 'Concord')", "drawingInfo": {"renderer": {"type": "simple",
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
