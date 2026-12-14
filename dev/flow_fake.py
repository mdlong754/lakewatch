"""Made-up Project Flow numbers (Dec 14, 2026 values) for the test renders."""
import time
from datetime import datetime

def build():
    now = datetime.now().replace(second=0, microsecond=0).isoformat()
    g = lambda name, site, cfs: {"name": name, "site": site, "cfs": cfs, "time": now}
    return {"checked": now, "usgs_time": now, "aep_time": now, "error": None,
            "gauges": {"roanoke": g("Roanoke River", "02056000", 2150), "blackwater": g("Blackwater River", "02056900", 236),
                       "backcreek": g("Back Creek", "02056650", 684), "pigg": g("Pigg River", "02058400", 196),
                       "altavista": g("Altavista", "02060500", 569), "brookneal": g("Brookneal", "02062500", 790)},
            "gauged_total": 3266, "gauged_trend": 458.4, "sml_ft": 793.65, "lee_ft": 604.50,
            "lee_out_cfs": 416, "lee_out_day_cfs": 414, "aep_inflow_cfs": 827,
            "inflow_cfs": 4246, "net_cfs": 3830, "inflow_src": "levels", "change_days": 30, "change_ft": 3.22}
