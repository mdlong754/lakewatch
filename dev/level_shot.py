"""Lake charts screen with a made-up year of hourly readings.
Usage: python3 dev/level_shot.py dev/out/level.png [1D|7D|30D|1Y] [days of history | seed]
"seed" uses only the starter history built into lakewatch.py (what a fresh Pi shows), with stand-in site charts."""
import os, sys, threading, time, json, random
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE); sys.path.insert(0, ROOT)
import lakewatch as L, fake_weather as F
out = sys.argv[1]; rng = sys.argv[2] if len(sys.argv) > 2 else "7D"; arg = sys.argv[3] if len(sys.argv) > 3 else "366"
days = 0 if arg == "seed" else float(arg)
random.seed(4); now = time.time() // 3600 * 3600; pts = []
for h in range(int(days * 24), -1, -1):     # summer drought low, autumn refill (shaped like 2026)
    d = h / 24
    if d > 300: v = 794.2 - (366 - d) * 0.004
    elif d > 160: v = 794.0 - (300 - d) / 140 * 5.3
    elif d > 120: v = 788.7 + (160 - d) / 40 * 1.2
    else: v = 789.9 + (120 - d) / 120 * 3.75
    pts.append([now - h * 3600, round(v + 0.05 * random.random(), 2)])
if arg == "seed":
    from PIL import Image, ImageDraw
    L.LEVEL_HISTORY_FILE = L.DATA_DIR / "dev_level_history.json"; L.LEVEL_HISTORY_FILE.unlink(missing_ok=True); L.history_seed()
    for r in L.RANGES:   # stand-in for the site's chart pictures
        im = Image.new("RGB", (640, 400), "white"); d = ImageDraw.Draw(im)
        d.rectangle([40, 20, 620, 360], outline="black"); d.line([(40, 300), (300, 340), (620, 120)], fill="blue", width=3)
        d.text((260, 370), f"site chart: {r}", fill="black"); im.save(L.chart_file(r), "GIF")
    pts = L.history_load()
else:
    L.history_load = lambda: pts
L.http_json = lambda url, params: []
L._status = {"level_ft": pts[-1][1] if pts else 793.7, "direction": "rising", "rate_ft_per_hr": 0.021, "full_pond_ft": 795.0, "chart_version": "1",
             "reading_time": time.strftime("%Y-%m-%dT%H:00:00", time.localtime(now)), "weather": L.summarize_weather(F.build())}
L.ALERT_RANGE_NM = 0; L.updater_loop = lambda: None; L.STATUS_FILE = L.DATA_DIR / "none.json"; L.station_load = lambda: None
L.TEMPEST_UDP_PORT = 0; L.STATION_PORT = 0; L.PHONE_PORT = 0
if hasattr(L, "flow_loop"): L.flow_loop = lambda: None
threading.Thread(target=L.main, daemon=True).start(); time.sleep(1)
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
    pg = b.new_page(viewport={"width": 1920, "height": 1200}); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    pg.goto(f"http://localhost:{L.PORT}/"); pg.wait_for_timeout(1200)
    pg.evaluate("show(SCREENS.indexOf('charts'))"); pg.wait_for_timeout(600)
    if rng != "7D": pg.click(f"#lc-seg button[data-r='{rng}']"); pg.wait_for_timeout(300)
    pg.screenshot(path=out); print("errors:", errs)
    b.close()
