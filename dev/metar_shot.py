import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # the repo folder with lakewatch.py
OUT = os.path.join(HERE, "out"); os.makedirs(OUT, exist_ok=True)
import sys, threading, time, json
sys.path.insert(0, HERE); sys.path.insert(0, ROOT)
import lakewatch as L, fake_weather as F
mode = sys.argv[1]; out = sys.argv[2]
real_metar = [{"icaoId":"KROA","obsTime":int(time.time())-1500,"temp":11.7,"dewp":-0.6,"wdir":300,"wspd":14,"visib":"10+","altim":1017.7,
  "rawOb":"METAR KROA 072154Z 30014KT 10SM FEW250 12/M01 A3005 RMK AO2 SLP174 T01171006 $","elev":349,"name":"Roanoke Rgnl, VA, US",
  "clouds":[{"cover":"FEW","base":25000}],"fltCat":"VFR"}]
now = int(time.time()); h = now - now % 3600
taf = [{"icaoId":"KROA","fcsts":[
  {"timeFrom": h-7200, "timeTo": h+3*3600, "fcstChange": None, "wdir":300,"wspd":15,"wgst":30,"visib":"6+","clouds":[{"cover":"FEW","base":5000}]},
  {"timeFrom": h+3*3600, "timeTo": h+22*3600, "fcstChange":"FM","wdir":320,"wspd":5,"visib":"6+","clouds":[{"cover":"SKC","base":None}]},
  {"timeFrom": h+8*3600, "timeTo": h+12*3600, "fcstChange":"TEMPO","visib":2,"wxString":"-RA BR","clouds":[{"cover":"BKN","base":800}]},
  {"timeFrom": h+12*3600, "timeTo": h+16*3600, "fcstChange":"PROB","probability":30,"wxString":"+TSRA","visib":"1 1/2","clouds":[{"cover":"OVC","base":400,"type":"CB"}]},
  {"timeFrom": h+22*3600, "timeTo": h+30*3600, "fcstChange":"FM","wdir":200,"wspd":8,"visib":4,"wxString":"-SHRA","clouds":[{"cover":"SCT","base":2500},{"cover":"BKN","base":4000}]},
]}]
if mode == "ifr":
    real_metar[0].update({"wdir":"VRB","wspd":4,"visib":2,"wxString":"-RA BR","clouds":[{"cover":"BKN","base":700},{"cover":"OVC","base":1500}],
                          "fltCat":"IFR","temp":4.4,"dewp":3.9,"rawOb":"METAR KROA 080354Z VRB04KT 2SM -RA BR BKN007 OVC015 04/04 A2987 RMK AO2"})
L.http_json = lambda url, params: real_metar if url.endswith("metar") else taf
L.year_rain_before = lambda y, c: 27.4
L._status = {"level_ft":793.36,"direction":"rising","rate_ft_per_hr":0.03,"reading_time":time.strftime("%Y-%m-%dT%H:%M:00"),
  "full_pond_ft":795.0,"chart_version":"1","weather": L.summarize_weather(F.build()), "aviation": L.get_aviation()}
L.updater_loop = lambda: None; L.STATUS_FILE = L.DATA_DIR/"none.json"; L.station_load = lambda: None
L.TEMPEST_UDP_PORT = 0; L.STATION_PORT = 0
threading.Thread(target=L.main, daemon=True).start(); time.sleep(1)
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
    pg = b.new_page(viewport={"width":1920,"height":1200}); errs=[]; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    pg.goto(f"http://localhost:{L.PORT}/"); pg.wait_for_timeout(1500); pg.evaluate("show(SCREENS.indexOf('metar'))"); pg.wait_for_timeout(1300)
    pg.screenshot(path=out); print("errors:", errs, "| screens:", pg.evaluate("SCREENS.length"))
    b.close()
