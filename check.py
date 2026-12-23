#!/usr/bin/env python3
"""
Lakewatch checkup: tests the whole system on the Pi and prints a plain list of what works.
It only looks; it changes nothing. Takes about a minute. Run on the Pi:

  curl -fsSL https://raw.githubusercontent.com/mdlong754/lakewatch/main/check.py | python3 -

To also send a test alert to every phone that has alerts turned on:

  curl -fsSL https://raw.githubusercontent.com/mdlong754/lakewatch/main/check.py | python3 - --alert

No PINs, tokens or keys are printed, so the results are safe to paste into a chat.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

DIR = Path(os.environ.get("LAKEWATCH_DIR") or Path.home() / "lakewatch")
RAW = "https://raw.githubusercontent.com/mdlong754/lakewatch/"
UA = {"User-Agent": "Lakewatch/1.2 (+https://github.com/mdlong754/lakewatch)"}
counts = {"OK": 0, "LOOK": 0, "INFO": 0}


def say(state, name, detail=""):
    counts[state] += 1
    print(f"{ {'OK': '[ OK ]', 'LOOK': '[LOOK]', 'INFO': '[info]'}[state] } {name}" + (f": {detail}" if detail else ""), flush=True)


def head(title):
    print(f"\n-- {title} --", flush=True)


def run(*cmd, timeout=15):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:
        return ""


def get(url, timeout=20):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def why(e):
    return str(e) or type(e).__name__


def mins(iso):
    """Minutes since a local ISO time, or None."""
    try:
        return (datetime.now() - datetime.fromisoformat(iso)).total_seconds() / 60
    except (TypeError, ValueError):
        return None


def ago(m):
    return "no time given" if m is None else f"{m:.0f} min ago" if m < 120 else f"{m / 60:.0f} hours ago"


def fresh(name, value, iso, limit_min):
    m = mins(iso)
    ok = value is not None and m is not None and m <= limit_min
    say("OK" if ok else "LOOK", name, f"{value if value is not None else 'no reading'}, {ago(m)}")


def section(fn):
    try:
        fn()
    except Exception as e:
        say("LOOK", fn.__doc__, f"this check stopped: {why(e)}")


# ------------------------------------------------------------------ checks ---
def check_pi():
    """Pi"""
    head("The Pi")
    try:
        ref = json.loads(get("https://api.github.com/repos/mdlong754/lakewatch/commits/main"))["sha"]
    except Exception:
        ref = "main"
    try:
        same = hashlib.sha256(get(RAW + ref + "/lakewatch.py")).digest() == hashlib.sha256((DIR / "lakewatch.py").read_bytes()).digest()
        say("OK" if same else "LOOK", "Lakewatch version", "newest" if same else "not the newest; run ~/lakewatch/update.sh")
    except Exception as e:
        say("LOOK", "Lakewatch version", f"couldn't compare with GitHub ({why(e)})")
    active = run("systemctl", "is-active", "lakewatch")
    boot = run("systemctl", "is-enabled", "lakewatch")
    n = run("systemctl", "show", "lakewatch", "-p", "NRestarts", "--value")
    say("OK" if active == "active" and boot == "enabled" and n in ("0", "") else "LOOK", "Lakewatch program",
        f"{active or 'unknown'}, starts at power-on: {'yes' if boot == 'enabled' else 'NO'}, crashes since power-on: {n or '?'}")
    kiosk = run("pgrep", "-fc", "chromium.*--kiosk")
    say("OK" if kiosk not in ("", "0") else "LOOK", "Full-screen display", "open" if kiosk not in ("", "0") else "closed (reboot to bring it back)")
    up = float(Path("/proc/uptime").read_text().split()[0]) / 3600
    say("INFO", "Powered on for", f"{up:.1f} hours")
    thr = run("vcgencmd", "get_throttled").partition("=")[2]
    if thr:
        v = int(thr, 16)
        say("LOOK" if v & 0x50005 else "OK", "Power supply",
            ("low power right now" if v & 1 else "low power at some point since power-on" if v & 0x10000 else
             "slowed down by low power or heat") if v & 0x50005 else "no low-power warnings")
    temp = Path("/sys/class/thermal/thermal_zone0/temp")
    if temp.exists():
        c = int(temp.read_text()) / 1000
        say("OK" if c < 80 else "LOOK", "Pi temperature", f"{c * 9 / 5 + 32:.0f} F ({'fine' if c < 80 else 'too hot'})")
    d = shutil.disk_usage(DIR)
    say("OK" if d.free > 2e9 else "LOOK", "Memory card", f"{d.free / 1e9:.0f} GB free")
    tz = run("timedatectl", "show", "-p", "Timezone", "--value")
    sync = run("timedatectl", "show", "-p", "NTPSynchronized", "--value")
    say("OK" if tz == "America/New_York" and sync == "yes" else "LOOK", "Clock",
        f"{datetime.now():%b %-d, %-I:%M %p}, {tz or '?'}, set from the internet: {sync or '?'}")
    wifi = [l.split(":") for l in run("nmcli", "-t", "-f", "ACTIVE,SIGNAL,SSID", "dev", "wifi").splitlines() if l.startswith("yes:")]
    if wifi:
        sig = int(wifi[0][1])
        say("OK" if sig >= 45 else "LOOK", "Wi-Fi", f"{':'.join(wifi[0][2:])}, signal {sig}%" + ("" if sig >= 45 else " (weak)"))
        name = run("nmcli", "-t", "-f", "GENERAL.CONNECTION", "dev", "show", "wlan0").partition(":")[2]
        auto = run("nmcli", "-g", "connection.autoconnect", "con", "show", name) if name else ""
        if auto:
            say("OK" if auto == "yes" else "LOOK", "Wi-Fi rejoins by itself", auto)
    else:
        say("INFO", "Wi-Fi", "not on Wi-Fi (wired, or couldn't tell)")


def check_screens(lw, st):
    """Screens"""
    head("Data on each screen")
    w = st.get("weather") or {}
    t = (w.get("temp") or {}).get("now")
    fresh("Weather", f"{t} F, {(w.get('forecast') or {}).get('text', '')}" if t is not None else None, w.get("updated"), 45)
    say("OK" if len(w.get("days") or []) >= 5 else "LOOK", "5-day forecast", f"{len(w.get('days') or [])} days")
    fresh("Lake level", f"{st.get('level_ft')} ft" if st.get("level_ft") else None, st.get("reading_time"), 180)
    if st.get("error"):
        say("LOOK", "Lake level site", st["error"])
    fresh("Water temperature", f"{st.get('water_temp_f')} F" if st.get("water_temp_f") else None, st.get("water_temp_time"), 200)
    pts = json.loads(get("http://localhost:8080/api/level-history"))["points"]
    day = [p for p in pts if p[0] > time.time() - 86400]
    say("OK" if day else "LOOK", "Lake charts", f"{len(day)} readings in the last 24 hours, {len(pts)} in all")
    f = st.get("flow") or {}
    g = f.get("gauges") or {}
    fresh("Project Flow, river gauges", f"{len(g)} of 6", f.get("usgs_time"), 240)
    ok = f.get("sml_ft") and f.get("lee_ft") and not f.get("error")
    say("OK" if ok else "LOOK", "Project Flow, dam readings",
        f"Smith Mountain {f.get('sml_ft')} ft, Leesville {f.get('lee_ft')} ft" + (f" ({f['error']})" if f.get("error") else ""))
    m = st.get("lakemap") or {}
    priced = [x for x in m.get("marinas") or [] if x.get("prices")]
    say("OK" if priced and (mins(m.get("gas_checked")) or 999) < 90 else "LOOK", "Lake map, marina gas",
        f"{len(priced)} of {len(lw.LAKEMAP_MARINAS)} marinas, checked {ago(mins(m.get('gas_checked')))}")
    say("OK" if m.get("boats") and (mins(m.get("boats_checked")) or 0) < 15 else "LOOK", "Lake map, food boats",
        f"{len(m.get('boats') or [])} boats, checked {ago(mins(m.get('boats_checked')))}")
    a = (st.get("aviation") or {}).get("metar") or {}
    fresh(f"METAR {a.get('station', '')}".strip(), a.get("category"), a.get("obs_time"), 120)
    say("OK" if (st.get("aviation") or {}).get("taf") else "LOOK", "TAF forecast", f"{len((st.get('aviation') or {}).get('taf') or [])} periods")
    for name, url in (("Radar picture", "https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/nexrad-n0q-900913/7/35/49.png"),
                      ("Map background", "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/7/49/35")):
        try:
            n = len(get(url))
            say("OK" if n else "LOOK", name, "downloads" if n else "came back empty")
        except Exception as e:
            say("LOOK", name, why(e))


def check_traffic(lw, st):
    """Air traffic"""
    head("Air traffic")
    d = json.loads(get("http://localhost:8080/api/traffic", 40))
    ac = d.get("aircraft") or []
    say("LOOK" if d.get("error") else "OK", "Live aircraft", d.get("error") or f"{len(ac)} within {d.get('maxNm')} NM, from {d.get('source')}")
    if not lw.FLIGHTAWARE_API_KEY:
        say("LOOK", "FlightAware routes", "no key in local_settings.py")
        return

    def used():
        try:
            u = json.loads((DIR / "data" / "flightaware_usage.json").read_text())
            return u.get("calls", 0) if u.get("month") == time.strftime("%Y-%m") else 0
        except Exception:
            return 0
    lim = lw.FLIGHTAWARE_MONTHLY_LIMIT
    if used() >= lim:
        say("LOOK", "FlightAware routes", f"this month's {lim} lookups are used up")
        return
    # Same as tapping a plane on the screen: one lookup for one airline flight.
    p = next((a for a in ac if re.match(r"^[A-Z]{3}\d", a.get("flight") or "") and a.get("kind") != "military"
              and isinstance(a.get("alt"), (int, float)) and a["alt"] > 10000), None)
    if not p:
        say("INFO", "FlightAware routes", f"key is set, {used()} of {lim} lookups used this month; no airliner overhead to try right now")
        return
    q = urllib.parse.urlencode({"hex": p["hex"], "cs": p["flight"], "lat": p["lat"], "lon": p["lon"], "type": p.get("type", ""), "cat": p.get("cat", "")})
    since = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    r = json.loads(get("http://localhost:8080/api/aircraft?" + q, 45))
    rt = r.get("route") or {}
    ends = " to ".join((rt.get(k) or {}).get("iata") or (rt.get(k) or {}).get("icao") or "?" for k in ("from", "to"))
    err = [l for l in run("journalctl", "-u", "lakewatch", "--since", since, "-o", "cat").splitlines() if "FlightAware" in l]
    if rt.get("live"):
        say("OK", "FlightAware routes", f"{p['flight']} is {ends}; {used()} of {lim} lookups used this month")
    elif err:
        say("LOOK", "FlightAware routes", err[-1])
    else:
        say("INFO", "FlightAware routes", f"nothing live for {p['flight']}" + (f", other lists say {ends}" if rt.get("from") else "") + "; try another plane")
    say("OK" if r.get("photo") else "INFO", "Aircraft photo", "found" if r.get("photo") else f"none for {p['flight']}")


def check_tempest(lw, st):
    """Tempest"""
    head("Tempest weather station")
    s = (st.get("weather") or {}).get("station") or {}
    src = (st.get("weather") or {}).get("sources") or {}
    print("       (listening for the hub for up to 70 seconds...)", flush=True)
    kinds, hub_fw, volts = set(), None, None
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", lw.TEMPEST_UDP_PORT or 50222))
        end = time.time() + 70
        while time.time() < end and "obs_st" not in kinds:
            sock.settimeout(max(0.1, end - time.time()))
            try:
                msg = json.loads(sock.recvfrom(4096)[0].decode("utf-8", "replace"))
            except socket.timeout:
                break
            except ValueError:
                continue
            kinds.add(msg.get("type"))
            if msg.get("type") == "obs_st" and msg.get("obs"):
                volts = (msg["obs"][0] + [None] * 18)[16]
    except OSError as e:
        say("LOOK", "Listening for the hub", why(e))
    finally:
        sock.close()
    say("OK" if kinds else "LOOK", "Hub on the same network as the Pi",
        "yes" if kinds else "nothing heard. Is the hub on the same Wi-Fi as the Pi (not a guest network)?")
    if kinds:
        ok = "obs_st" in kinds
        say("OK" if ok else "LOOK", "Outdoor sensor talking to the hub", "yes" if ok else "hub heard, but no weather readings from the sensor")
    if volts is not None:
        say("OK" if volts >= 2.4 else "LOOK", "Outdoor sensor battery", f"{volts:.2f} volts" + ("" if volts >= 2.4 else " (low; it charges from sunlight)"))
    if "obs_st" in kinds:                      # give Lakewatch a moment to take in that same reading
        time.sleep(2)
        w = json.loads(get("http://localhost:8080/api/status")).get("weather") or {}
        s, src = w.get("station") or {}, w.get("sources") or {}
    live = s.get("fresh")
    panels = [k for k, v in src.items() if v == "station"]
    say("OK" if live and len(panels) >= 5 else "LOOK", "Station readings on the Weather screen",
        f"live, {s.get('brand')}, used for: {', '.join(panels)}" if live else
        f"last heard {ago(s.get('age_min'))}, showing Open-Meteo estimates" if s.get("seen") else "never received, showing Open-Meteo estimates")
    if lw.TEMPEST_TOKEN and lw.TEMPEST_STATION_ID:
        c = {}
        try:
            c = json.loads((DIR / "data" / "station.json").read_text()).get("cloud") or {}
        except Exception:
            pass
        age = (time.time() - c.get("at", 0)) / 60 if c else None
        say("OK" if c.get("age_ok") and age < 20 else "LOOK", "Tempest account link", f"last answer {ago(age)}" if c else "no answer yet")
    else:
        say("INFO", "Tempest account link", "not set up (optional: official rain totals and a backup path)")


def check_phone(lw, st):
    """Phone app and iPad"""
    head("Phone app, iPad and alerts")
    base = f"http://localhost:{lw.PHONE_PORT}"
    for name, path in (("Phone app", "/login"), ("iPad page", "/display")):     # /display leads to its PIN page
        try:
            ok = b'name="pin"' in get(base + path)
            say("OK" if ok or not lw.PHONE_PIN else "LOOK", f"{name} on the Pi", "answers and asks for the PIN" if ok else "answers, but no PIN page")
        except Exception as e:
            say("LOOK", f"{name} on the Pi", why(e))
    if not lw.PHONE_PIN:
        say("LOOK", "PIN", "none set, so anyone with the address can open it")
    try:
        host = json.loads(run("tailscale", "status", "--json"))["Self"]["DNSName"].rstrip(".")
        ans = json.loads(subprocess.run(["curl", "-s", "-m", "10", "-H", "accept: application/dns-json",
                         f"https://cloudflare-dns.com/dns-query?name={host}&type=A"], capture_output=True, text=True).stdout)
        ip = next(x["data"] for x in ans.get("Answer", []) if x.get("type") == 1)
        code = run("curl", "-s", "-o", "/dev/null", "-m", "20", "-w", "%{http_code}", "--resolve", f"{host}:443:{ip}", f"https://{host}/login", timeout=30)
        say("OK" if code == "200" else "LOOK", "Reachable from outside the house", "yes" if code == "200" else f"no (answer {code})")
    except Exception:
        say("LOOK", "Reachable from outside the house", "no public address found; Tailscale may be off or signed out")
    wd = run("systemctl", "is-active", "lakewatch-funnel-watch.timer")
    say("OK" if wd == "active" else "LOOK", "Watchdog that keeps it reachable", "running" if wd == "active" else "not running")
    a = json.loads(get("http://localhost:8080/api/wx-alerts"))
    age = (time.time() - (a.get("checked") or 0)) / 60
    names = ", ".join(x.get("event", "?") for x in a.get("alerts") or [])
    say("OK" if age < 5 and not a.get("error") else "LOOK", "Weather and lake warnings",
        a.get("error") or f"checked {ago(age)}, " + (f"active now: {names}" if names else "none active"))
    try:
        import cryptography  # noqa: F401
        crypt = True
    except ImportError:
        crypt = False
    n = len(lw.push_subs())
    say("OK" if crypt and n else "LOOK", "Phones with alerts turned on",
        str(n) if crypt else "the python3-cryptography package is missing: sudo apt install -y python3-cryptography")
    if "--alert" in sys.argv and crypt and n:
        left = lw.push_all({"title": "Lakewatch test", "body": "This is only a test. Alerts are working.", "tag": "test", "url": "/"})
        say("INFO", "Test alert", f"sent to {left} phone{'s' if left != 1 else ''}; check that each one buzzed")


def check_log():
    """Log"""
    head("Problems logged in the last hour")
    bad = {}
    since = f"{datetime.now() - timedelta(hours=1):%Y-%m-%d %H:%M:%S}"
    for l in run("journalctl", "-u", "lakewatch", "--since", since, "-o", "cat").splitlines():
        if re.search(r"fail|error|couldn't|refused|timed out|Traceback|HTTP [45]", l, re.I):
            k = re.sub(r"^\[[^\]]*\]\s*", "", l)[:150]
            bad[k] = bad.get(k, 0) + 1
    if not bad:
        say("OK", "None")
    for k, c in sorted(bad.items(), key=lambda x: -x[1])[:12]:
        say("INFO", f"{c}x", k)


def main():
    print(f"Lakewatch checkup, {datetime.now():%b %-d %Y, %-I:%M %p}")
    section(check_pi)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(DIR))
    try:
        import lakewatch as lw                       # for its settings only; this doesn't start a second copy
        st = json.loads(get("http://localhost:8080/api/status"))
    except Exception as e:
        say("LOOK", "Lakewatch isn't answering", why(e))
        section(check_log)
    else:
        for fn in (check_screens, check_traffic, check_tempest, check_phone):
            f = lambda fn=fn: fn(lw, st)
            f.__doc__ = fn.__doc__
            section(f)
        section(check_log)
    print(f"\nDone: {counts['OK']} OK, {counts['LOOK']} to look at.")


if __name__ == "__main__":
    main()
