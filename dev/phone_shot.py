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
import metar_fake
L._status = {"level_ft":793.36,"direction":"rising","rate_ft_per_hr":0.03,"reading_time":time.strftime("%Y-%m-%dT%H:%M:00"),
  "full_pond_ft":795.0,"chart_version":"1","water_temp_f":51.3,"water_temp_delta":-0.2,
  "weather": L.summarize_weather(F.build()), "aviation": metar_fake.aviation(L)}
L.updater_loop = lambda: None; L.STATUS_FILE = L.DATA_DIR/"none.json"; L.station_load = lambda: None
L.TEMPEST_UDP_PORT = 0; L.STATION_PORT = 0; L.PHONE_PIN = "4321"; L.stock_prefetch_loop = lambda: None
L.get_traffic = lambda: data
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
    for t in tabs:
        if t == "sheet":
            pg.evaluate("go('traffic')"); pg.wait_for_timeout(1500); pg.evaluate("openSheet('a4d221')"); pg.wait_for_timeout(1200)
        else:
            pg.evaluate(f"go('{t}')"); pg.wait_for_timeout(1500)
        pg.screenshot(path=f"{OUT}/ph_{t}.png", full_page=(t != "sheet"))
    print("errors:", errs)
    b.close()
