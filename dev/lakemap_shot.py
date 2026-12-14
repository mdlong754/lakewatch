"""Lake map screen test render: python3 dev/lakemap_shot.py dev/out/lakemap.png [hotdog|icecream] [water]
The USGS map pictures need internet this preview may not have: set WATER=path/to/water.png (and ROADS=...)
to use saved copies, otherwise the lake is left out. NET=-640 sets the dam's net flow."""
import os, sys, threading, time, json
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
OUT = os.path.join(HERE, "out"); os.makedirs(OUT, exist_ok=True)
sys.path.insert(0, HERE); sys.path.insert(0, ROOT)
import lakewatch as L, fake_weather as F, flow_fake, lakemap_fake
out = sys.argv[1]; pop = sys.argv[2] if len(sys.argv) > 2 else ""; water = "water" in sys.argv[3:]
L.http_json = lambda url, params: []
L.year_rain_before = lambda y, c: 27.4
L._status = {"level_ft": 793.36, "direction": "rising", "rate_ft_per_hr": 0.03, "reading_time": time.strftime("%Y-%m-%dT%H:%M:00"),
             "full_pond_ft": 795.0, "chart_version": "1", "weather": L.summarize_weather(F.build())}
L.ALERT_RANGE_NM = 0; L.updater_loop = lambda: None; L.STATUS_FILE = L.DATA_DIR / "none.json"; L.station_load = lambda: None
L.TEMPEST_UDP_PORT = 0; L.STATION_PORT = 0
L.flow_loop = lambda: None; L._flow = flow_fake.build()
if os.environ.get("NET"): L._flow["net_cfs"] = int(os.environ["NET"])
L.lakemap_loop = lambda: None; L._lakemap = lakemap_fake.build(water)
_saved = {"water": os.environ.get("WATER"), "roads": os.environ.get("ROADS")}
L.lakemap_base = lambda name: open(_saved[name], "rb").read() if _saved.get(name) and os.path.exists(_saved[name]) else None
threading.Thread(target=L.main, daemon=True).start(); time.sleep(1)
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
    pg = b.new_page(viewport={"width": 1920, "height": 1200}); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(f"http://localhost:{L.PORT}/"); pg.wait_for_timeout(1200)
    pg.evaluate("show(SCREENS.indexOf('lakemap'))"); pg.wait_for_timeout(1500)
    if os.environ.get("WIDEFONT"):   # roughly how much wider the Pi's fonts are
        pg.add_style_tag(content="#lm-stage, #lm-stage * { font-family: 'DejaVu Sans', Verdana, sans-serif !important; }")
        pg.evaluate("renderLakeMap()"); pg.wait_for_timeout(300)
    if pop: pg.click(f".lm-boat[data-k='{pop}']"); pg.wait_for_timeout(300)
    pg.screenshot(path=out); print("errors:", errs)
    b.close()
