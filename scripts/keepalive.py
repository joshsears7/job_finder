"""Open the public app in a real browser and wake it if Streamlit Cloud put it to sleep.

Community Cloud sleeps apps after 12h without visitors; an HTTP GET returns 200 from the
sleep page without waking anything, so this has to render the page and click the button.
Exits non-zero if the app never comes up, so a failed run shows red in Actions.
"""

import re
import sys

from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "https://mycareeriq.streamlit.app/"
READY = re.compile(r"Try it free|Sign in|CareerIQ AI-powered", re.I)


def body_text(page) -> str:
    return " ".join(f.inner_text("body") for f in page.frames if f.url.startswith("http"))


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    page.goto(URL, timeout=90_000)
    page.wait_for_timeout(10_000)
    for frame in page.frames:
        btn = frame.get_by_role("button", name=re.compile("get this app back up", re.I))
        if btn.count():
            print("app was asleep, waking it")
            btn.first.click()
            break
    for _ in range(20):
        page.wait_for_timeout(15_000)
        text = body_text(page)
        if READY.search(text):
            print("app is up")
            sys.exit(0)
        if "Traceback" in text or "Error running app" in text:
            print("app is up but crashing:", text[:500])
            sys.exit(2)
    print("app did not come up in 5 minutes:", body_text(page)[:500])
    sys.exit(1)
