# Test renders (for working on lakewatch, not needed on the Pi)

These scripts start lakewatch.py with made-up data (aircraft, weather, METAR,
lake level) and take screenshots with Playwright, so a change can be checked
without the Pi. Pictures go to `dev/out/`.

Setup, once: `pip install playwright pillow && python3 -m playwright install chromium`

Run from the repo folder:

| Script | Shows |
|---|---|
| `SCREEN=0 WAIT=2500 python3 dev/traffic_shot.py dev/out/wx.png "" 25` | any display screen by number: 0 weather, 1 lake level, 2 charts, 3 project flow, 4 radar, 5 METAR/TAF, 6 air traffic. The last argument is the traffic range. |
| `INJECT=some.js SCREEN=0 python3 dev/traffic_shot.py ...` | same, after running a bit of JavaScript in the page (for mockups) |
| `CLICKPOP=1 SCREEN=5 python3 dev/traffic_shot.py ...` | air traffic with an aircraft card open |
| `python3 dev/phone_shot.py traffic` | the phone app (login, then the named tab) |
| `python3 dev/metar_shot.py`, `dev/radar_shot.py`, `dev/chart_shot.py` | single screens |

The fake data lives in `traffic_data.py`, `fake_weather.py`, `metar_fake.py` and `flow_fake.py`. `aep_sample.html` is a cut-down copy of AEP's hydro page for testing `parse_aep()`.
Running these creates a `data/` folder next to lakewatch.py; delete it afterwards.
The Pi's real fonts are wider than the ones Chromium uses here, so leave some room in tight layouts.
