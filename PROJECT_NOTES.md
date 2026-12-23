# Lakewatch: project notes

Notes for picking up work on Lakewatch in a new chat. Last updated December 14, 2026.

## What it is

Lakewatch is a gift from Michael to his dad, who lives on Smith Mountain Lake in Hardy, VA. It is a Raspberry Pi 5 with the 10.1" Raspberry Pi Touch Display 2, running full screen (kiosk mode) and showing the lake level, weather, radar, aviation weather and live air traffic. His dad is a former Army helicopter pilot, which is why helicopters and military aircraft get alerts.

- Pi hostname: `STBWeatherStation`. "STB" is the name for the house on the maps.
- The Pi is set up at Michael's house in Terrace Park, OH for now. He plans to take it to his dad's in late December 2026 and finish the install there (Wi-Fi change, possibly a Tempest weather station).
- Michael reaches the Pi remotely through the Raspberry Pi Connect remote shell (connect.raspberrypi.com). His Pi user is `michaeldlong`. `sudo` asks for his password, so he types that himself.
- Code: https://github.com/mdlong754/lakewatch (branch `main`).

## Files in the repo

| File | What it is |
|---|---|
| `lakewatch.py` | The whole program (about 4,500 lines, Python standard library plus `cryptography` for push alerts). It holds the Python servers and both web pages as big strings: `PAGE` (the Pi display) and `PHONE_PAGE` (the phone app). |
| `update.sh` | Run on the Pi to update. Fetches the newest commit by SHA (GitHub's plain "main" link can serve a copy up to 5 minutes old), checks the Python parses, keeps `lakewatch.py.bak`, then reboots. `update.sh undo` restores the previous version. |
| `install.sh` | One-time setup: makes `lakewatch.service` (systemd) and `kiosk.sh` (Chromium in kiosk mode, started from the desktop autostart). |
| `funnel-watch.sh` | Installs a watchdog (systemd timer, every 5 minutes) that checks the phone app answers from the internet and re-runs Tailscale Funnel, then restarts Tailscale, if it doesn't. |
| `README.md` | The setup and owner's guide (screens, phone app, weather station, options, troubleshooting). |
| `dev/` | Test-render scripts: start lakewatch.py with made-up data and screenshot it with Playwright. See `dev/README.md`. |
| `PROJECT_NOTES.md` | This file. |

On the Pi everything lives in `~/lakewatch/`. The program writes its working files to `~/lakewatch/data/` (status, weather station readings, stock photos, route lists, push subscriptions, the VAPID key, the phone app secret). Private settings go in `~/lakewatch/local_settings.py`, which `update.sh` never touches and which must never go on GitHub.

## How a change gets to the Pi

1. Edit `lakewatch.py` (and the README if the change affects how things work).
2. Check it: `python3 -m py_compile lakewatch.py`, then render the affected screen with the `dev/` scripts and look at it.
3. Commit and push to `main` on GitHub. If the chat can't push, Michael uploads the file on GitHub (Add file, then Upload files, same file name).
4. Michael runs `~/lakewatch/update.sh` on the Pi and types his password when asked. If he skips the password, the reboot doesn't happen and the old code keeps running; `uptime -p` shows whether it restarted.
5. To check what the program is doing: `journalctl -u lakewatch -n 40 --no-pager`.

The phone app reloads itself after an update (the server sends a version header, and the version includes the alert settings).

## The eight display screens (in order)

1. Weather (shown first; the display returns here 10 minutes after the last touch). Weather-station style dashboard: forecast, outdoor temperature with the lake water temperature beside it, wind, sun and UV, rain, barometer, date and time.
2. Lake level: level, rising or falling and how fast, reading time, full pond (795.00 ft), water temperature.
3. Lake charts: big current level, rate and 24h/7d/30d change on the left, a level chart with 1D / 7D / 30D / 1Y buttons drawn in the page from `data/level_history.json` (the Pi adds each hourly reading; `/api/level-history` serves it), and a Level in context panel. Until the Pi's own readings cover a range (80%), that range shows smithmountainlakelevel.com's chart picture instead; starter history traced from lakelevels.org's 1D/7D/30D/1Y charts (Dec 14, 2026) plus the 2026 low are built in (`SEED_LEVELS`, `SEED_YEAR`). Holding the small round button in the top-right corner for 3 seconds closes the display to the desktop. Test render: `dev/level_shot.py`.
4. Smith Mountain Project Flow: copy of the lakelevels.org "Project Flow" chart. USGS gauges into SML (Roanoke at Niagara 02056000, Blackwater 02056900, Back Creek 02056650) and Leesville (Pigg 02058400), SML level and fill bar, estimated inflow, Leesville Dam outflow, net flow, 30-day change, Leesville level vs 613.00, downstream Altavista 02060500 and Brookneal 02062500. Pigg's card has a line drawn to Leesville (`flowWire()` in the display JS).
5. Lake map (added Dec 14, 2026; Michael picked style B, the dark lake chart): fixed 1920x1200 stage scaled to fit (`#lm-stage`), USGS NHD lake outline + main roads saved inside lakewatch.py as two PNGs (`LAKEMAP_BASE`, served at /lakemap/water.png and roads.png; USGS's export server timed out from the Pi, so nothing is fetched live; labels were cleaned out of the water picture), gas cards for `LAKEMAP_MARINAS` (Indian Point, Bridgewater), dam net flow card (`_flow.net_cfs`, green/red), food boats with Michael's cut-out pictures (`BOAT_ICONS`, WebP, served at `/lakemap/*.webp`). Tap a boat for position, Last seen, tracker battery. Boat pictures go at a set spot per boat, or the first clear spot around the pin. Data: `lakemap_loop()` -> `/api/status` `lakemap`, saved in `data/lakemap.json`. Test render: `dev/lakemap_shot.py`.
6. Radar: MRMS radar (NEXRAD as a fallback) looping on a flat dark map with roads, states, major lakes and rivers, and cities about Roanoke's size and up.
7. METAR/TAF for Roanoke (KROA), in a modern card layout.
8. Air traffic: live aircraft on a satellite map (2.5 to 50 NM; starts at 25). Tap a plane or a list row for its photo, route and stats. Filter tabs: Nearby, Commercial, Private, Military, Helo. The count box and the scrolling aircraft list sit in the right-hand panel.

Navigation: swipe, or tap the hidden edge zones (faint arrows show for a few seconds after a touch). The screen order is the `SCREENS` list in the display JavaScript.

## Air traffic details

- Aircraft feeds: adsb.lol first, then airplanes.live, then adsb.fi. A feed that answers 403 or 429 gets a 5-minute rest. The log names each feed's error.
- Routes: the Virtual Radar Server standing data on GitHub (all legs a flight number flies, such as DAL2699 = MSP-RDU-MSP), with adsbdb and adsb.lol as backups. A route is shown only if the plane is near the line between the airports and pointed at the destination (`route_fit`). The Pi downloads the route lists for about 45 common airlines and all US airport files in the background and refreshes them every 6 hours. Lookups run in parallel and stop as soon as a route fits (6-second limit).
- Photos: Planespotters (needs a contact URL in the User-Agent; it's the repo link), then airport-data.com, then a stock photo bank the Pi builds from Wikimedia Commons (marked "Typical ... not this plane").
- Map icons by size class: light, small (business jet or turboprop), airliner, heavy, fighter, glider, helicopter, and a tandem-rotor Chinook icon for the CH-47 family, Boeing 234 and CH-46 / Vertol 107. The class comes from the ADS-B category, or from the type code when the category is missing (`size_class`).
- Alerts: a helicopter or military aircraft airborne within 25 NM (`ALERT_RANGE_NM`) shows a red popup on the other screens with its direction of travel, and makes the Military or Helo tab flash. Phone push notifications follow the same rule and clear when the aircraft leaves. Each aircraft alerts once every 3 hours.

## Phone app

- Served by the Pi on port 8090 behind a PIN (`PHONE_PIN` in local_settings.py). The login sets a cookie signed with `data/phone_secret`.
- Reached from anywhere at https://stbweatherstation.tailfd964a.ts.net through Tailscale Funnel (`sudo tailscale funnel --bg 8090`). The watchdog keeps Funnel up. If the Pi is off, Safari says it "couldn't establish a secure connection".
- Tabs: Lake, Weather, Radar, METAR, Traffic. The Lake tab has a Level / Flow / Map / Gas switch at the top (Dec 14, 2026): the phone versions of the display's Lake charts, Project Flow and Lake map screens, using the same `/api/status`, `/api/level-history` and `/lakemap/*` data. When a display screen is added, add it to the phone app too (`PHONE_PAGE`, and the paths `PhoneHandler` lets through). Test render: `python3 dev/phone_shot.py lake flow map` (`lake:1Y`, `boat:hotdog`, `BOATS=water`, `VIEW=1`).
- Saved to the iPhone Home Screen as a web app. Push alerts use Web Push (VAPID key in `data/vapid_private.pem`).
- iPhone quirks already handled: extra top padding in standalone mode to clear the iOS blur band, `position:absolute` on map images, and the app's self-reload by version.

## iPad (added Dec 23, 2026)

- Michael wanted an iPad to look exactly like the display. `/display` on the phone server (`TABLET_PAGE`) shows the display's own `PAGE` (`/display/screen`, from `display_page(tablet=True)`) in a 16:10 frame, so a change to a display screen reaches the iPad with no extra work. The phone page sends iPads there by itself; `/?phone` keeps the phone layout.
- Size things on the display in vh/vw (or multiples of `innerHeight`), never plain px, or they come out too big on the iPad. Fixed-size stages (lake map, radar map) are scaled inside the page.
- `ON_TABLET` turns off the hold-to-exit ring. `/api/exit-kiosk` isn't served to phones or iPads anyway.
- Test render: `python3 dev/tablet_shot.py` (all screens) or `SIZE=1133x744 python3 dev/tablet_shot.py weather`.

## Data sources

| What | Where from |
|---|---|
| Lake level and charts | smithmountainlakelevel.com (AEP data, updated hourly; the Pi checks every 10 minutes) |
| Water temperature | SML+ marina sensors (`app.sml.plus/sml/data/currenttemps.php`, the data behind sml.plus and lakelevels.org): average of the ~3 ft surface sensors that reported in the last 3 hours; trend from `water_temp_data.php?days=1`. Fallback: sml.today `data.js` (`tempw`), whose sensor stopped on Dec 9, 2026. If nothing is fresh, the screens show the last reading dimmed with its age, and dashes after a week. lakelevels.org itself has a broken certificate, so use sml.plus. |
| Weather | Open-Meteo, until a home weather station is connected (Tempest over UDP port 50222, or Ecowitt on port 8081; both are always listening) |
| METAR/TAF | aviationweather.gov |
| Project Flow | USGS Water Data API `continuous` collection, last 3 hours for all six gauges in one request every 15 min (the old waterservices.usgs.gov shuts down in early 2027). AEP's https://www.aep.com/recreation/hydro/ page for SML/Leesville forebay levels and Leesville tail water cfs (the Roanoke River table) plus the daily 5 AM notice. Estimated inflow = storage change of both lakes over ~6 h (SML 20,600 acres, Leesville 3,400) + Leesville outflow; the Pi keeps its own level history in `data/flow_history.json` (40 days) for this and the 30-day change. `USGS_API_KEY` optional. |
| Lake map | SML+ `app.sml.plus/sml/data/sml_locations.php` (marina list with gas prices, ~1 MB, every 30 min) and `food_boat_tracks.php` (boat GPS, every 2 min; times are Eastern; `on_water` false in the off season). Net flow from the Project Flow data. Base map: USGS NHD (hydro.nationalmap.gov) and transportation (carto.nationalmap.gov) exports. |
| Gas prices | Google Places API (New) `places:searchNearby` with `places.fuelOptions` (Enterprise + Atmosphere tier, 1,000 free a month). Six circles per refresh, only when the screen is opened. `GOOGLE_MAPS_KEY` in local_settings.py; without it the screen and the phone's Gas page are hidden. Google's terms: don't save prices or names (memory only), show the "Google Maps" credit, don't put them on the lake map. GasBuddy blocks automated reading. |
| Radar | Iowa Environmental Mesonet tiles (MRMS, NEXRAD fallback) on a USGS National Map base |
| Aircraft, routes, photos | See "Air traffic details" |

## Settings

All settings are at the top of `lakewatch.py`; `local_settings.py` on the Pi overrides them. Ones that come up: `RETURN_TO_DEFAULT_MIN` (10), `TRAFFIC_RANGE_NM` (25), `TRAFFIC_MAX_NM` (50), `ALERT_RANGE_NM` (25), `ALERT_HELICOPTERS`, `ALERT_MILITARY`, `METAR_STATION` (KROA), `RADAR_ZOOM` (8), `PHONE_PORT` (8090), `PHONE_PIN`, `TEMPEST_TOKEN`, `TEMPEST_STATION_ID`, `LOCAL_ADSB_URL`. The house is at 37.19986, -79.77435.

Command-line checks on the Pi: `python3 ~/lakewatch/lakewatch.py --stock` builds and reports the stock photo bank; `--mapcheck` tests the USGS map layers.

## Things to know before changing code

- Keep everything in the one `lakewatch.py` file; `update.sh` only downloads that file and itself.
- Never put the phone app PIN, the Tempest token, or Wi-Fi passwords in the repo. They belong in `local_settings.py` on the Pi.
- The Pi's fonts are wider than Chromium's fonts in the test renders. Leave room, or measure and shrink in JavaScript (the outdoor temperature uses `fitTemp()` for this).
- Display JavaScript: use `var` for state that other functions read before it's set (a `let` used too early once crashed the page).
- When the screen order changes, check anything that assumed a screen number (the lake warning footer once stayed tied to screen 1).
- Michael likes to see options as mockups on the real screen before a bigger visual change, and he tests on the Pi and sends photos or `journalctl` output.

## Still to do

- Move the Pi to his dad's in late December 2026 and switch it to his Wi-Fi (README, Troubleshooting).
- Connect the Tempest weather station once it's set up there (README, "Adding a home weather station"), then check that the weather panels switch to the green STATION tag.
- After the move, reinstall the phone app on his dad's iPhone and turn on alerts.
