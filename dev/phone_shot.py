import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # the repo folder with lakewatch.py
OUT = os.path.join(HERE, "out"); os.makedirs(OUT, exist_ok=True)
import sys, threading, time, json, os, io, math
sys.path.insert(0, HERE); sys.path.insert(0, ROOT)
import lakewatch as L, fake_weather as F
exec(open(os.path.join(HERE, "traffic_data.py")).read())   # defines data, det, PHOTO, tile
L.http_json = lambda url, params: []
L.year_rain_before = lambda y, c: 27.4
L.rain_by_month = F.fake_rain_months; L.rain_normals = lambda: F.FAKE_NORMALS
import metar_fake, flow_fake, lakemap_fake, random
random.seed(4); _now = time.time() // 3600 * 3600; _pts = []
for h in range(366 * 24, -1, -1):     # a made-up year of hourly levels (summer drought, autumn refill)
    d = h / 24
    v = 794.2 - (366 - d) * 0.004 if d > 300 else 794.0 - (300 - d) / 140 * 5.3 if d > 160 else 788.7 + (160 - d) / 40 * 1.2 if d > 120 else 789.9 + (120 - d) / 120 * 3.75
    _pts.append([_now - h * 3600, round(v + 0.05 * random.random(), 2)])
if os.environ.get("SEED"): _pts = _pts[-30:]     # SEED=1: a fresh Pi with only a day of its own readings
L.history_load = lambda: _pts
L.flow_loop = lambda: None; L._flow = flow_fake.build()
if os.environ.get("NET"): L._flow["net_cfs"] = int(os.environ["NET"])
L.lakemap_loop = lambda: None; L._lakemap = lakemap_fake.build("water" in os.environ.get("BOATS", ""))
L._status = {"level_ft":_pts[-1][1],"direction":"rising","rate_ft_per_hr":0.03,"reading_time":time.strftime("%Y-%m-%dT%H:%M:00"),
  "full_pond_ft":795.0,"chart_version":"1","water_temp_f":51.3,"water_temp_delta":-0.2,
  "weather": L.summarize_weather(F.build()), "aviation": metar_fake.aviation(L)}
L.updater_loop = lambda: None; L.STATUS_FILE = L.DATA_DIR/"none.json"; L.station_load = lambda: None
L.TEMPEST_UDP_PORT = 0; L.STATION_PORT = 0; L.PHONE_PIN = "4321"; L.stock_prefetch_loop = lambda: None
L.get_traffic = lambda: data
import gas_fake; gas_fake.install(L)
import wx_alerts_fake; L.wx_alert_loop = lambda: None
L._wxalerts = wx_alerts_fake.build(os.environ["WXALERTS"]) if os.environ.get("WXALERTS") else {"alerts": []}
if os.environ.get("WATER"): L._wxalerts["alerts"] += wx_alerts_fake.water(os.environ["WATER"])
L.get_aircraft_details = lambda *a, **k: det
threading.Thread(target=L.main, daemon=True).start(); time.sleep(1)
from playwright.sync_api import sync_playwright
tabs = sys.argv[1:] or ["lake"]
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
    pg = b.new_page(viewport={"width":390,"height":844}, device_scale_factor=2); errs=[]; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    pg.route("**/basemap.nationalmap.gov/**", lambda r: r.fulfill(body=tile(0,*[int(v) for v in r.request.url.split("/")[-2:]]), content_type="image/jpeg"))
    pg.route("**planespotters.net/**", lambda r: r.fulfill(body=PHOTO, content_type="image/jpeg"))
    pg.route("**mesonet.agron.iastate.edu/**", lambda r: r.abort())
    pg.goto(f"http://localhost:{L.PHONE_PORT}/"); pg.wait_for_timeout(600)
    pg.screenshot(path=OUT + "/ph_login.png")
    pg.fill("input[name=pin]", "4321"); pg.click("button"); pg.wait_for_timeout(1500)
    if os.environ.get("INJECT"): pg.evaluate(open(os.environ["INJECT"]).read())
    for t in tabs:
        if t == "sheet":
            pg.evaluate("go('traffic')"); pg.wait_for_timeout(1500); pg.evaluate("openSheet('a4d221')"); pg.wait_for_timeout(1200)
        elif t.startswith("boat:"):
            pg.evaluate("go('map')"); pg.wait_for_timeout(1500); pg.click(f".pm-boat[data-k='{t[5:]}']"); pg.wait_for_timeout(500); t = "map_" + t[5:]
        elif t.startswith("pop:"):     # pop:baro / pop:rain opens the Weather card's pop-up
            pg.evaluate("go('weather')"); pg.wait_for_timeout(1200); pg.evaluate(f"document.querySelector(\".bx-tap[data-pop='{t[4:]}']\").click()"); pg.wait_for_timeout(500); t = "pop_" + t[4:]
        elif t in ("wx:open", "wx:slim"):   # weather warning: open its full text, or close it to the slim bar
            pg.evaluate("go('weather')"); pg.wait_for_timeout(1200)
            pg.evaluate("document.querySelector('#wxalert .ax').click()" if t == "wx:slim" else "document.querySelector('#wxalert').click()")
            pg.wait_for_timeout(500); t = t.replace(":", "_")
        elif t.startswith("lake:"):
            pg.evaluate("go('lake')"); pg.wait_for_timeout(800); pg.click(f"#chartseg button[data-r='{t[5:]}']"); pg.wait_for_timeout(500); t = "lake_" + t[5:]
        else:
            pg.evaluate(f"go('{t}')"); pg.wait_for_timeout(1500)
        if os.environ.get("VIEW"): pg.screenshot(path=f"{OUT}/ph_{t}_view.png")
        if t != "sheet": pg.add_style_tag(content="nav{display:none}")   # the fixed tab bar would land mid-picture
        pg.screenshot(path=f"{OUT}/ph_{t}.png", full_page=(t not in ("sheet", "wx_open") and not t.startswith("pop_")))
        if t != "sheet": pg.add_style_tag(content="nav{display:flex}")
    print("errors:", errs)
    b.close()
