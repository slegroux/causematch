"""Screenshot every page of a demo (scripts/demo.py's data), for reviewing the design.

uv run python scripts/screenshots.py --out DIR [--seed-file PATH] [--port 5078]

Volunteer pages at iPhone 13 size (v*.png), nonprofit and admin pages at 1280x860 (o*.png,
a*.png). The preferences page (causes, when, work and last-minute calls in one form) gets
one full-page shot. The demo auto-accepts a like soon after sign-in, so the "It's a match!"
sheet can open over any volunteer page; the script closes it before each click. Runs the demo in this process, on a throwaway database, and needs Playwright's
chromium (uv run playwright install chromium).
"""

import argparse
import os
import re
import sys
import threading
import time
from pathlib import Path

import demo  # scripts/demo.py: this script's folder is first on sys.path

from app import demo_seed, totp  # demo put the repo on sys.path


def start_server(port):
    import uvicorn

    from main import UVICORN, app

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", **UVICORN)
    )
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise SystemExit("the demo server did not start")
        time.sleep(0.05)
    return server


def emailed_link(email):
    """The link in the last email to this address: the demo's fake emailer keeps it, and
    sends it just after the page answers."""
    from app import notify

    deadline = time.monotonic() + 15
    while True:
        for to, _, body in reversed(notify.get_emailer().sent):
            if to == email:
                return re.search(r"https?://\S+/login/verify\?token=[\w-]+", body)[0]
        if time.monotonic() > deadline:
            raise SystemExit(f"no sign-in email to {email}")
        time.sleep(0.05)


def volunteer_sign_in(page, email):
    page.goto("/login")
    page.get_by_label("Email").fill(email)
    page.get_by_role("button", name="Email me a link").click()
    page.goto(emailed_link(email))
    page.get_by_role("button", name="Sign in").click()


def close_match_sheet(page):
    """The demo auto-accepts a like, so the match dialog can open over the deck at any moment
    and would intercept the next click. Close it if it is there."""
    page.wait_for_timeout(300)
    button = page.locator("dialog[open] button[data-close-sheet]")
    if button.count() > 0:
        button.first.click()
        page.wait_for_timeout(300)


def staff_sign_in(page, email, lands_on):
    page.goto(demo_seed.sign_in_link(email))
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(f"**{lands_on}")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--seed-file", help="nonprofits JSON, kept outside the repo")
    p.add_argument("--port", type=int, default=5078)
    a = p.parse_args()
    demo.refuse_production()
    if a.seed_file and demo.inside_this_repo(a.out):
        sys.exit(
            "--out must be outside the repo with --seed-file: real org data never "
            "enters git"
        )
    a.out.mkdir(parents=True, exist_ok=True)
    demo.configure(a.port, seed_file=a.seed_file)
    # production has no Twilio, so its pages say "email", never "text" or a number; the
    # demo's fake SMS would make the pages speak of texts (notify.texts_on)
    os.environ.pop("CAUSEMATCH_FAKE_SMS", None)
    os.environ.pop("CAUSEMATCH_COLLECT_PHONE", None)
    info = demo_seed.seed(a.seed_file)
    server = start_server(a.port)
    url = f"http://127.0.0.1:{a.port}"
    shots = []

    from playwright.sync_api import sync_playwright

    def shot(page, name, full_page=True):
        page.wait_for_load_state("networkidle")
        page.screenshot(path=a.out / f"{name}.png", full_page=full_page)
        shots.append(name)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        phone = browser.new_context(**pw.devices["iPhone 13"], base_url=url)
        v = phone.new_page()
        v.goto("/login")
        shot(v, "v01-login", full_page=False)
        v.get_by_label("Email").fill("new@example.org")
        v.get_by_role("button", name="Email me a link").click()
        v.wait_for_load_state("networkidle")
        shot(v, "v02-link-sent", full_page=False)
        v.goto(emailed_link("new@example.org"))
        v.get_by_role("button", name="Sign in").click()
        v.wait_for_url("**/onboarding")
        shot(v, "v03-onboarding")
        phone.clear_cookies()
        volunteer_sign_in(v, demo_seed.ME_EMAIL)
        v.wait_for_url("**/deck")
        # the Home Screen toast shows (an iPhone user agent, in a tab); then dismiss it, so
        # it covers nothing in the other shots
        shot(v, "v04a-home-screen-toast", full_page=False)
        close_match_sheet(v)
        v.get_by_role("button", name="Dismiss").click()
        shot(v, "v04-deck", full_page=False)
        for n in range(1, 7):  # the next cards: photos, logos and links vary by org
            close_match_sheet(v)
            v.wait_for_timeout(500)  # swipe.js ignores taps right after a swap
            if v.get_by_role("button", name="Pass").count() == 0:
                shot(v, "v04-deck-empty", full_page=False)  # fewer than six cards
                break
            v.get_by_role("button", name="Pass").click()
            v.wait_for_load_state("networkidle")
            shot(v, f"v04-deck-{n}", full_page=False)
        for name, path in (
            ("v05-matches", "/matches"),
            ("v06-chat", f"/chat/{info['match_id']}"),
            ("v07-history", "/history"),
            ("v07b-hours", "/me/hours"),
            ("v08-profile", "/profile"),
            ("v09-preferences", "/me/preferences"),
            ("v10-deck-free-today", "/deck?today=1"),
            ("v12-my-profile", "/me/profile"),
            ("v13-report", f"/matches/{info['match_id']}/report"),
        ):
            v.goto(path)
            close_match_sheet(v)
            shot(v, name, full_page=name != "v06-chat")
        v.goto("/deck")
        close_match_sheet(v)
        v.locator("summary").click()  # the deck's filter sheet, open over the card
        shot(v, "v11-deck-filters", full_page=False)

        desk = browser.new_context(
            viewport={"width": 1280, "height": 860}, base_url=url
        )
        o = desk.new_page()
        o.goto("/org/login")
        shot(o, "o01-login", full_page=False)
        staff_sign_in(o, demo_seed.COORDINATOR[0], "/org")
        shot(o, "o02-dashboard")
        for name, path in (
            ("o03-inbox", "/org/inbox"),
            ("o04-new-opening", "/org/openings/new"),
            ("o05-shifts", "/org/shifts"),
            ("o06-chat", f"/org/chat/{info['match_id']}"),
            ("o10-block", f"/org/matches/{info['match_id']}/block"),
            ("o07-privacy", "/privacy"),
            ("o08-organization", "/org/organization"),
            ("o09-opening-media", f"/org/openings/{info['opening_id']}/media"),
            ("o11-urgent-call", f"/org/openings/{info['opening_id']}/urgent"),
        ):
            o.goto(path)
            shot(o, name, full_page=name != "o06-chat")

        admin = browser.new_context(
            viewport={"width": 1280, "height": 860}, base_url=url
        )
        ad = admin.new_page()
        staff_sign_in(ad, demo_seed.ADMIN[0], "/admin/second-step")
        shot(ad, "a00-second-step")
        key = ad.locator("code").inner_text().replace(" ", "")
        ad.get_by_label("Code").fill(totp.code_at(key, int(time.time()) // totp.STEP))
        ad.get_by_role("button", name="Turn it on").click()
        ad.get_by_role("link", name="I've saved them").click()
        ad.wait_for_url("**/admin")
        shot(ad, "a01-admin")
        ad.goto("/admin/orgs")
        shot(ad, "a02-admin-orgs")
        ad.goto("/admin/reports")
        shot(ad, "a03-admin-reports")

        # a volunteer with no photo: the deck's "Add a photo" nudge
        bare = browser.new_context(**pw.devices["iPhone 13"], base_url=url)
        n = bare.new_page()
        volunteer_sign_in(n, demo_seed.NO_PHOTO_EMAIL)
        n.wait_for_url("**/deck")
        close_match_sheet(n)  # no Dismiss: without a photo the deck shows the nudge
        shot(n, "v10-deck-photo-nudge")
        browser.close()
    server.should_exit = True
    print(f"{len(shots)} screenshots in {a.out}")


if __name__ == "__main__":
    main()
