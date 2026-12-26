# Test renders (for working on lakewatch, not needed on the Pi)

These scripts start lakewatch.py with made-up data (aircraft, weather, METAR,
lake level) and take screenshots with Playwright, so a change can be checked
without the Pi. Pictures go to `dev/out/`.

Setup, once: `pip install playwright pillow && python3 -m playwright install chromium`

Run from the repo folder:

| Script | Shows |
|---|---|
| `SCREEN=0 WAIT=2500 python3 dev/traffic_shot.py dev/out/wx.png "" 25` | any display screen by name (`SCREEN=flow`) or number: 0 weather, 1 lake level (off unless SHOW_LAKE_LEVEL_SCREEN = True), 2 charts, 3 project flow, 4 lake map, 5 radar, 6 METAR/TAF, 7 air traffic. The last argument is the traffic range. |
| `INJECT=some.js SCREEN=0 python3 dev/traffic_shot.py ...` | same, after running a bit of JavaScript in the page (for mockups) |
| `INJECT=x.js` with `document.querySelector('[data-pop="baro"]').click()` | the Weather screen with the Barometer (or `rain`, `hum`, `dew`, `now`, `day:2026-12-27`) pop-up open. Set `NOW=$(date +%Y-%m-%dT%H:%M)` and `TZ=America/New_York` for the hour-by-hour ones, so the made-up forecast starts at the current hour |
| `CLICKPOP=1 SCREEN=5 python3 dev/traffic_shot.py ...` | air traffic with an aircraft card open |
| `NET=-640 WIDEFONT=1 python3 dev/lakemap_shot.py dev/out/map.png hotdog` | the lake map, with the hot dog boat's popup open (`icecream` for the other; add `water` to put both boats out on the lake). WIDEFONT=1 uses a wider font, closer to the Pi's |
| `python3 dev/phone_shot.py traffic` | the phone app (login, then the named tab: lake, flow, map, weather, radar, avn, traffic, sheet; `lake:1Y` picks a chart range, `boat:hotdog` taps a boat, `pop:baro` / `rain` / `hum` / `dew` / `now` / `day` opens the Weather pop-ups). `VIEW=1` also saves the screen as the phone shows it, `BOATS=water` puts the boats on the lake, `W=240` renders a phone with larger text (default 390 wide), `SEED=1` gives only a day of saved readings |
| `WXALERTS=tornado,winter ...` | with either script: made-up weather warnings (`tornado`, `winter`, `lightning`) from `wx_alerts_fake.py`. Phone: `python3 dev/phone_shot.py wx:open` (full text) or `wx:slim` (closed, slim bar) |
| `WATER=algae,aep ...` | with either script: made-up lake water alerts (teal): an algae advisory with its lake map spot, an unusual AEP notice (`wx_alerts_fake.water`) |
| `python3 dev/tablet_shot.py traffic` | the iPad page (login, then the named display screens, or all of them). `SIZE=1133x744` for an iPad mini (default 1180x820) |
| `python3 dev/mouse_check.py` | no picture: checks that the display works with a mouse at /display, and that no arrow shows for taps on the Pi |
| `python3 dev/metar_shot.py`, `dev/radar_shot.py`, `dev/chart_shot.py` | single screens |

The fake data lives in `traffic_data.py`, `fake_weather.py`, `metar_fake.py`, `flow_fake.py` and `lakemap_fake.py`. `aep_sample.html` is a cut-down copy of AEP's hydro page for testing `parse_aep()`.
Running these creates a `data/` folder next to lakewatch.py; delete it afterwards.
The Pi's real fonts are wider than the ones Chromium uses here, so leave some room in tight layouts.
