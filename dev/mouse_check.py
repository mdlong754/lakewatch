"""Checks mouse use of the display: python3 dev/mouse_check.py
Arrow shows and works at /display on a computer; on the Pi's own screen it stays hidden for taps and hides again when idle."""
import os
HERE = os.path.dirname(os.path.abspath(__file__))
exec(open(os.path.join(HERE, "phone_shot.py")).read().split("from playwright")[0])
from playwright.sync_api import sync_playwright
L.ALERT_RANGE_NM = 0      # no made-up helicopter alert on top of the buttons (read when a page loads)
bad = []
def ok(name, v): print("ok  " if v else "FAIL", name); v or bad.append(name)
CUR = "([x,y]) => getComputedStyle(document.elementFromPoint(x,y)).cursor"
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome"); errs = []
    def page(url, **kw):
        pg = b.new_context(viewport={"width": 1440, "height": 800}, **kw).new_page(); pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.route(lambda u: "localhost" not in u, lambda r: r.abort()); pg.goto(url); return pg
    def wiggle(pg, x, y):
        for i in range(8): pg.mouse.move(x - 40 + i * 5, y); pg.wait_for_timeout(20)
        pg.mouse.move(x, y); pg.wait_for_timeout(50)
    # ---- a computer: /display, inside its frame
    pg = page(f"http://localhost:{L.PHONE_PORT}/"); pg.fill("input[name=pin]", "4321"); pg.click("button"); pg.wait_for_timeout(500)
    pg.goto(f"http://localhost:{L.PHONE_PORT}/display"); pg.wait_for_timeout(2500)
    fr = next(f for f in pg.frames if f.url.endswith("/display/screen")); ox = pg.locator("#screen").bounding_box()["x"]
    go = lambda n: (fr.evaluate(f"show(SCREENS.indexOf('{n}'))"), pg.wait_for_timeout(700))
    scr = lambda: fr.evaluate("SCREENS[idx]")
    mid = lambda sel: (lambda q: (q["x"] + q["width"] / 2, q["y"] + q["height"] / 2))(fr.locator(sel).first.bounding_box())
    go("weather"); wiggle(pg, ox + 600, 780)
    ok("computer: arrow shows", fr.evaluate(CUR, [600, 780]) == "default")
    pg.wait_for_timeout(6500); ok("computer: arrow stays when still", fr.evaluate(CUR, [600, 780]) == "default")
    for kind in ("hum", "baro"):
        x, y = mid(f".bx-tap[data-pop='{kind}']"); wiggle(pg, x, y); hand = fr.evaluate(CUR, [x - ox, y]); pg.mouse.click(x, y); pg.wait_for_timeout(300)
        ok(f"computer: {kind} pop-up opens, hand shown", hand == "pointer" and fr.evaluate("$('bx-back').classList.contains('show')"))
        pg.mouse.click(ox + 5, 795); pg.wait_for_timeout(300); ok(f"computer: {kind} pop-up closes", not fr.evaluate("$('bx-back').classList.contains('show')"))
    a = scr(); wiggle(pg, *mid("#next")); ok("computer: edge arrows light up", fr.evaluate("$('next').classList.contains('hint')"))
    pg.mouse.click(*mid("#next")); ok("computer: edge arrow changes screen", scr() != a)
    pg.mouse.move(ox + 300, 780); pg.mouse.down(); pg.mouse.move(ox + 900, 780, steps=8); pg.mouse.up(); ok("computer: drag goes back", scr() == a)
    go("charts"); pg.mouse.click(*mid("#lc-seg button[data-r='30D']")); ok("computer: chart range button", fr.evaluate("LC.range") == "30D")
    go("traffic"); pg.wait_for_timeout(1000); x, y = mid("#t-rows"); wiggle(pg, x, y); pg.mouse.wheel(0, 300); pg.wait_for_timeout(500)
    ok("computer: wheel scrolls the aircraft list", fr.evaluate("$('t-rows').scrollTop > 0 || $('t-rows').scrollHeight <= $('t-rows').clientHeight"))
    pg.mouse.click(x, y); pg.wait_for_timeout(500); ok("computer: aircraft opens", fr.evaluate("$('t-close') && $('t-close').offsetParent !== null"))
    # ---- the Pi's own screen
    pg = page("http://localhost:8080/", has_touch=True); pg.wait_for_timeout(1500); shown = lambda: pg.evaluate(CUR, [600, 780]) != "none"
    ok("Pi: no arrow at start", not shown())
    for x in (300, 500, 700, 400, 650, 350): pg.mouse.click(x, 780)      # taps reported as mouse clicks
    ok("Pi: no arrow after quick taps", not shown())
    pg.mouse.move(300, 780); pg.mouse.down(); pg.mouse.move(340, 780, steps=10); pg.mouse.up(); ok("Pi: no arrow after a finger drag", not shown())
    wiggle(pg, 600, 780); ok("Pi: arrow shows for a real mouse", shown())
    pg.touchscreen.tap(500, 780); ok("Pi: a touch hides it", not shown())
    wiggle(pg, 600, 780); pg.wait_for_timeout(5600); ok("Pi: hides after 5 s still", not shown())
    b.close()
print("page errors:", errs); sys.exit(bool(bad or errs))
