import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # the repo folder with lakewatch.py
OUT = os.path.join(HERE, "out"); os.makedirs(OUT, exist_ok=True)
import sys, threading, time, json, math, io, random
sys.path.insert(0, HERE); sys.path.insert(0, ROOT)
import lakewatch as L, fake_weather as F, flow_fake
from PIL import Image, ImageDraw, ImageFilter
out = sys.argv[1]; sel = sys.argv[2] if len(sys.argv) > 2 else ""; rng = sys.argv[3] if len(sys.argv) > 3 else "10"; flt = sys.argv[4] if len(sys.argv) > 4 else ""
L.http_json = lambda url, params: []
L.year_rain_before = lambda y, c: 27.4
L.rain_by_month = F.fake_rain_months; L.rain_normals = lambda: F.FAKE_NORMALS
L._status = {"level_ft":793.36,"direction":"rising","rate_ft_per_hr":0.03,"reading_time":time.strftime("%Y-%m-%dT%H:%M:00"),
  "full_pond_ft":795.0,"water_temp_f":48.2,"water_temp_delta":-0.1,"water_temp_time":time.strftime("%Y-%m-%dT%H:%M:00", time.localtime(time.time()-31*3600)),"chart_version":"1","weather": L.summarize_weather(F.build())}
L.ALERT_RANGE_NM = 0; L.updater_loop = lambda: None; L.STATUS_FILE = L.DATA_DIR/"none.json"; L.station_load = lambda: None
L.TEMPEST_UDP_PORT = 0; L.STATION_PORT = 0
L.wx_alert_loop = lambda: None; import wx_alerts_fake; L._wxalerts = wx_alerts_fake.build(os.environ["WXALERTS"]) if os.environ.get("WXALERTS") else {"alerts": []}
if os.environ.get("WATER"): L._wxalerts["alerts"] += wx_alerts_fake.water(os.environ["WATER"])
L.flow_loop = lambda: None; L._flow = {} if os.environ.get("NOFLOW") else flow_fake.build()
import gas_fake; gas_fake.install(L)
threading.Thread(target=L.main, daemon=True).start(); time.sleep(1)
H0 = (37.19986, -79.77435)
def at(dist, brg):
    t = math.radians(brg); d = dist/60
    return H0[0] + d*math.cos(t), H0[1] + d*math.sin(t)/math.cos(math.radians(H0[0]))
planes = [  # hex, flight, reg, type, alt, gs, trk, vr, dist, brg, sq
 ("a1b2ee","JBU1381","N2086J","A21N",34000,450,237,0,8.3,300,"2556"),
 ("a2b134","UAL226","N27267","B38M",32000,470,236,0,14.1,330,"3521"),
 ("a3c001","N734GW","N734GW","C172",3500,105,95,-400,1.6,250,"1200"),
 ("a4d221","PDT5321","N607NN","E145",9800,280,250,-1800,6.4,40,"4617"),
 ("a5e310","DAL2214","N384DN","A321",37000,480,45,0,22.0,200,"6640"),
 ("a6f412","EJA512","N512QS","C68A",17500,320,190,2200,9.1,120,"2253"),
 ("a7a513","N22SR","N22SR","SR22",6500,165,150,500,4.2,170,"1200"),
 ("a8b614","FDX1243","N921FD","B763",24000,410,60,-1500,18.5,250,"5512"),
 ("a9c715","N407LH","N407LH","B407",1500,110,10,0,3.0,80,"1200"),
 ("ae1f22","RCH871","05-5140","C17",21000,390,70,0,16.0,280,"1234"),
 ("ae0412","PAT412","96-26674","H60",2200,120,200,0,11.5,150,"4521"),
 ("ae1147","BIGRR47","12-08410","H47",1800,130,330,0,7.0,215,"4522"),
 ("aad816","AAL1890","N101NN","A321",38000,465,245,0,31.0,10,"3317"),
]
ac = []
for hx, fl, reg, typ, alt, gs, trk, vr, dist, brg, sq in planes:
    lat, lon = at(dist, brg)
    trail = []
    for k in range(12, 0, -1):   # positions over the last ~4 minutes
        back = gs*k*20/3600
        t = math.radians(trk+180); trail.append([lat+back/60*math.cos(t), lon+back/60*math.sin(t)/math.cos(math.radians(lat))])
    d, b = L.nm_between(H0[0], H0[1], lat, lon)
    ac.append({"hex":hx,"flight":fl,"reg":reg,"type":typ,"typeName":L.AIRCRAFT_TYPES.get(typ,""),
      "airline":L.airline_name(fl,reg),"kind":L.aircraft_kind(fl,hx,{}),"size":L.size_class("",typ,L.aircraft_kind(fl,hx,{})),"cat":"","alt":alt,"gs":gs,"trk":trk,"vr":vr,"squawk":sq,"emergency":None,
      "lat":lat,"lon":lon,"dist":round(d,2),"brg":round(b),"trail":trail})
ac.sort(key=lambda a: a["dist"])
data = {"time": time.time(), "source": "adsb.lol", "error": None, "home": list(H0), "maxNm": 50, "aircraft": ac}
det = {"hex": sel, "route": {"from":{"icao":"KCLT","iata":"CLT","name":"Charlotte Douglas Intl","city":"Charlotte"},
                             "to":{"icao":"KROA","iata":"ROA","name":"Roanoke Regional","city":"Roanoke"}} if sel=="a4d221" else
        {"from":{"icao":"KBOS","iata":"BOS","name":"Logan Intl","city":"Boston"},"to":{"icao":"KMSY","iata":"MSY","name":"Louis Armstrong","city":"New Orleans"}},
       "photo": {"src":"https://cdn.planespotters.net/photo/demo.jpg","by":"Example Photographer","link":""}}
# placeholder "photo" and map tiles (the real ones need internet access this preview doesn't have)
ph = Image.new("RGB",(640,400)); dr = ImageDraw.Draw(ph)
for y in range(400): dr.line([(0,y),(640,y)], fill=(90+y//6,140+y//8,200+y//12))
dr.polygon([(120,230),(470,190),(560,200),(470,215),(120,240)], fill=(235,235,240))
dr.polygon([(300,205),(380,120),(410,120),(360,205)], fill=(210,210,220)); dr.polygon([(300,222),(360,300),(390,300),(350,220)], fill=(210,210,220))
dr.polygon([(130,232),(100,170),(120,170),(160,228)], fill=(40,80,160))
buf = io.BytesIO(); ph.save(buf,"JPEG"); PHOTO = buf.getvalue()
random.seed(3)
def tile(z,x,y):
    im = Image.new("RGB",(256,256),(52,74,48)); d = ImageDraw.Draw(im)
    rnd = random.Random(x*7919+y*104729+z)
    for _ in range(90):
        cx, cy, r = rnd.randint(0,256), rnd.randint(0,256), rnd.randint(8,40)
        g = rnd.randint(-18,18); d.ellipse([cx-r,cy-r,cx+r,cy+r], fill=(52+g,74+g+rnd.randint(0,12),44+g))
    im = im.filter(ImageFilter.GaussianBlur(6)); b = io.BytesIO(); im.save(b,"JPEG"); return b.getvalue()
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
    pg = b.new_page(viewport={"width":1920,"height":1200}); errs=[]; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    pg.route("**/basemap.nationalmap.gov/**", lambda r: r.fulfill(body=tile(0,*[int(v) for v in r.request.url.split("/")[-2:]]), content_type="image/jpeg"))
    pg.route("**planespotters.net/**", lambda r: r.fulfill(body=PHOTO, content_type="image/jpeg"))
    pg.add_init_script(f"window.getTraffic = async () => ({json.dumps(data)}); window.getDetails = async () => ({json.dumps(det)});")
    pg.goto(f"http://localhost:{L.PORT}/"); pg.wait_for_timeout(1200); import os; pg.evaluate(f"(s => show(SCREENS.indexOf(isNaN(s) ? s : ALL_SCREENS[s])))('{os.environ.get('SCREEN','traffic')}')"); pg.wait_for_timeout(int(os.environ.get('WAIT','800')))
    if os.environ.get('CLICKPOP'): pg.click('#ap-name'); pg.wait_for_timeout(1500)
    if rng != "10": pg.click(f"#t-range button[data-r='{rng}']"); pg.wait_for_timeout(500)
    if flt: pg.click(f"#t-seg button[data-f='{flt}']"); pg.wait_for_timeout(400)
    if sel: pg.evaluate(f"tSelect('{sel}')"); pg.wait_for_timeout(900)
    if os.environ.get('INJECT'): pg.evaluate(open(os.environ['INJECT']).read()); pg.wait_for_timeout(300)
    pg.screenshot(path=out); print("errors:", errs)
    b.close()
