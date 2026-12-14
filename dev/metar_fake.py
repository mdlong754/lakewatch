import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # the repo folder with lakewatch.py
OUT = os.path.join(HERE, "out"); os.makedirs(OUT, exist_ok=True)
import time
def aviation(L):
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
    L.http_json = lambda url, params: real_metar if url.endswith('metar') else taf
    return L.get_aviation()
