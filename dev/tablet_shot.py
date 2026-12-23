"""The iPad page (/display) with made-up data: python3 dev/tablet_shot.py weather traffic ...  (no names = every screen)
SIZE=1133x744 picks the iPad's size in points (default 1180x820); pictures go to dev/out/tab_*.png"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
exec(open(os.path.join(HERE, "phone_shot.py")).read().split("from playwright")[0])   # same fake Pi as the phone renders
from playwright.sync_api import sync_playwright
IPAD = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.4 Safari/605.1.15"
w, h = (int(v) for v in os.environ.get("SIZE", "1180x820").split("x"))
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
    cx = b.new_context(viewport={"width": w, "height": h}, device_scale_factor=2, has_touch=True, user_agent=IPAD)
    cx.add_init_script("Object.defineProperty(navigator, 'maxTouchPoints', {get: () => 5})")   # what a real iPad reports
    pg = cx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    cx.route("**/basemap.nationalmap.gov/**", lambda r: r.fulfill(body=tile(0, *[int(v) for v in r.request.url.split("/")[-2:]]), content_type="image/jpeg"))
    cx.route("**planespotters.net/**", lambda r: r.fulfill(body=PHOTO, content_type="image/jpeg"))
    cx.route("**mesonet.agron.iastate.edu/**", lambda r: r.abort())
    pg.goto(f"http://localhost:{L.PHONE_PORT}/"); pg.fill("input[name=pin]", "4321"); pg.click("button")
    pg.wait_for_url("**/display"); pg.wait_for_timeout(2500)          # an iPad is sent on from the phone page
    fr = next(f for f in pg.frames if f.url.endswith("/display/screen"))
    for name in sys.argv[1:] or fr.evaluate("SCREENS"):
        fr.evaluate(f"show(SCREENS.indexOf('{name}'))"); pg.wait_for_timeout(1500)
        pg.screenshot(path=f"{OUT}/tab_{name}.png")
    print("errors:", errs)
    b.close()
