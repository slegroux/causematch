"""Walk every role's flows in a demo, pressing the buttons as a person would.

uv run python scripts/walk.py [--desktop] [--screenshots DIR] [--only volunteer browse signup student nonprofit admin together safety]
PREVIEW_PASSWORD=... uv run python scripts/walk.py --at https://<service>.run.app

Starts a throwaway copy (scripts/demo.py) for each walk and opens it at http://localhost,
the address people type, not the one the app is configured with. Each step prints `ok` or
`FAIL <step>: <why>`; a refused request (400 or more), a script error or a page that
scrolls sideways fails the step it happened in. Exit code 0 only when every step passed.
Run it before handing a copy to anyone: opening pages doesn't show that their buttons
work.

--at walks the deployed preview instead, one walk after the other, since they share its
data: they suspend a volunteer and close down the demo nonprofit, so reset the demo data
afterwards (Admin, Reset demo data) and never run it during a demo. It never sends real
email: every address is a demo one, whose sign-in link the preview shows on the page.
PREVIEW_PASSWORD comes from the environment only and is never printed.
scripts/smoke_preview.py is the short check after a deploy.
"""

import argparse
import io
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1280, "height": 900}
LA = ZoneInfo("America/Los_Angeles")
RILEY = "riley.walk@demo.causematch.test"
JORDAN = "jordan.walk@demo.causematch.test"
CASEY = "casey.walk@demo.causematch.test"
STUDENT = "noa.walk@demo.causematch.test"
PARENT = "dana.walk@demo.causematch.test"
SECRET = ""
LIKE = re.compile("^(Like|Book this shift)$")  # a card that books at once says so


def scrub(text):
    for form in (SECRET, quote(SECRET, safe="")):
        text = text.replace(form, "***") if form else text
    return text


def need(ok, why):
    if not ok:
        raise AssertionError(why)


def picture():
    out = io.BytesIO()
    Image.new("RGB", (900, 900), "#3b7d5a").save(out, "JPEG")
    return {"name": "photo.jpg", "mimeType": "image/jpeg", "buffer": out.getvalue()}


def local(days, hour=9):
    at = datetime.now(LA) + timedelta(days=days)
    return at.replace(hour=hour, minute=0).strftime("%Y-%m-%dT%H:%M")


class Walk:
    def __init__(self, name, browser, base, log, shots, size):
        self.size = size
        self.name, self.browser, self.log, self.shots = name, browser, log, shots
        self.base = base  # with no log, a deployed preview
        # near the sample nonprofit: the deployed preview's one is downtown
        self.zip = "90025" if log else "90012"
        self.trouble, self.expected, self.lines, self.failed = [], set(), [], 0
        self.stuck = False

    def person(self):
        page = self.browser.new_context(viewport=self.size).new_page()
        page.set_default_timeout(6000 if self.log else 20000)
        if not self.log:
            page.goto(f"{self.base}/?access={quote(SECRET, safe='')}")
        page.on("response", self._response)
        page.on("pageerror", lambda e: self.trouble.append(f"script error: {e}"))
        return page

    def _response(self, r):
        if r.status >= 400 and r.status not in self.expected:
            self.trouble.append(f"{r.status} on {r.request.method} {r.url}")

    def step(self, name, page, fn, refusal=None):
        """refusal: the status a step provokes on purpose (a wrong ZIP code: 400)."""
        self.trouble, self.expected, why = [], {refusal} if refusal else set(), ""
        if self.stuck:  # nobody signed in: every later step would fail for that alone
            return
        try:
            fn()
            page.wait_for_load_state()
            wide = page.evaluate(
                "document.documentElement.scrollWidth - window.innerWidth"
            )
            need(wide <= 0, f"{page.url} scrolls sideways by {wide}px")
            need(not self.trouble, "; ".join(self.trouble))
        except Exception as e:  # noqa: BLE001 - a failing step must not stop the next
            why = scrub(" ".join([*self.trouble, *str(e).split("\n")[:3]]))[:400]
        self.failed += bool(why)
        # "together" is one story: each step needs the one before
        self.stuck = bool(why) and (
            name in ("front door", "by email") or self.name == "together"
        )
        self.lines.append(f"FAIL {self.name}: {name}: {why}" if why else f"ok {name}")
        if self.shots:
            n = f"{self.name}-{len(self.lines):02}-{re.sub(r'\W+', '-', name)}.png"
            page.screenshot(path=str(self.shots / n), full_page=True)

    # --- what people do

    def go(self, page, path):
        page.goto(self.base + path)

    def press(self, page, name, role="button", exact=True):
        page.get_by_role(role, name=name, exact=exact).first.click()
        page.wait_for_load_state()

    def sees(self, page, *texts):
        for t in texts:
            page.get_by_text(t).first.wait_for()

    def emailed_link(self, page, path, email):
        before = self.log.read_text().count("FAKE EMAIL") if self.log else 0
        self.go(page, path)
        page.get_by_label("Email").fill(email)
        self.press(page, "Email me a link")
        if not self.log:
            self.press(page, "Open your sign-in link", "link")
            return self.press(page, "Sign in")
        page.goto(self.link_after(before, email))
        return self.press(page, "Sign in")

    def link_after(self, before, email):
        """The link in the first sign-in email after the first `before` emails."""
        for _ in range(40):
            sent = self.log.read_text().split("FAKE EMAIL")[before + 1 :]
            for mail in sent:
                if m := re.search(r"https?://\S+/verify\?token=[\w-]+", mail):
                    return m.group(0)
            time.sleep(0.2)
        raise AssertionError(f"no sign-in link was sent for {email}")


def volunteer(w):
    p = w.person()

    def front_door():
        w.go(p, "/")
        p.locator("[name=zip]").fill(w.zip)
        w.press(p, "See openings")
        w.sees(p, "soonest first", "Pack weekend lunches")
        w.press(p, "Try it as a volunteer")
        p.wait_for_url("**/deck")

    def pass_and_like():
        first = p.locator("[data-swipe-card]").first.inner_text()
        w.press(p, "Pass")
        p.wait_for_function(
            "t => document.querySelector('[data-swipe-card]')?.innerText !== t",
            arg=first,
        )
        p.wait_for_timeout(600)
        w.press(p, LIKE)
        p.wait_for_timeout(1200)

    def filters():
        w.go(p, "/deck")
        p.locator("summary").first.click()
        p.locator("input[name=this_week]").first.evaluate("e => e.click()")
        p.wait_for_timeout(500)
        w.go(p, "/deck")

    def like_becomes_a_match():
        """The demo volunteer arrives with one match; a like at another nonprofit makes
        the second, and books its shift."""
        for n in range(24):
            w.go(p, "/matches")
            if p.locator("a[href$='.ics']").count():
                return
            if n % 4 == 3:  # that team needs a screening first, say: like another
                w.go(p, "/deck")
                w.press(p, LIKE)
            p.wait_for_timeout(1500)
        raise AssertionError("no match with a shift")

    def chat():
        p.locator("a[href^='/chat/']").first.click()
        p.locator("input[name=msg]").fill("Looking forward to it")
        w.press(p, "Send")
        w.sees(p, "Looking forward to it")

    def preferences():
        w.go(p, "/me/preferences")
        p.locator("input[name=availability]").first.evaluate("e => e.click()")
        p.get_by_role("button", name="Save", exact=True).last.click()
        p.wait_for_url("**saved=1**")

    def profile():
        w.go(p, "/me/profile")
        p.locator("input[name=last_name]").fill("Lee")
        w.press(p, "Save profile")
        w.sees(p, "Profile saved")

    def photo():
        w.go(p, "/me/profile")
        p.locator("input[type=file]").first.set_input_files(picture())
        w.press(p, "Save photo")
        w.sees(p, "Photo saved")
        w.press(p, "Remove photo")
        w.sees(p, "Photo removed")

    def google():
        w.go(p, "/me/profile")
        w.press(p, "Connect Google")
        need("consent" in p.url, f"no Google page, at {p.url}")

    def shifts():
        w.go(p, "/history")
        w.sees(p, "Upcoming", "Past")

    def calendar_file():
        w.go(p, "/history")
        ics = p.locator("a[href$='.ics']").first.get_attribute("href")
        r = p.context.request.get(w.base.replace("localhost", "127.0.0.1") + ics)
        need(r.ok and "BEGIN:VCALENDAR" in r.text(), f"{ics}: {r.status}")

    def cancel_shift():
        w.go(p, "/matches")
        p.locator("summary", has_text="More").first.click()
        p.locator("a[href^='/shifts/'][href$='/cancel']").first.click()
        w.press(p, "Cancel this shift")
        w.go(p, "/matches")
        w.sees(p, "No shift booked")

    def certificate():
        w.go(p, "/me/hours")
        p.locator("select[name=period]").first.select_option("all")
        p.get_by_role("button", name=re.compile("certificate$")).first.click()
        p.wait_for_url("**/hours/certificate/*")
        pdf = p.context.request.get(p.url + ".pdf")
        need(pdf.ok and pdf.body()[:4] == b"%PDF", f"PDF: {pdf.status}")
        page = p.url
        link = re.search(r"https?://\S+/check/[\w-]+", p.inner_text("body"))
        need(link, "no check link on the certificate")
        w.sees(p, "Send your hours", "Could you sign and date the certificate")
        need(
            p.locator("a[href='https://benefitscal.com/']").is_visible(),
            "no BenefitsCal link on the certificate",
        )
        stranger = w.person()
        stranger.goto(link.group(0))
        w.sees(stranger, "This is a genuine Causematch certificate")
        p.goto(page + "/withdraw")
        w.press(p, "Withdraw")
        w.sees(p, "Certificate withdrawn")
        stranger.reload()
        w.sees(stranger, "withdrawn")

    def withdraw():
        w.go(p, "/matches")
        href = p.locator("a[href$='/withdraw']").first.get_attribute("href")
        w.go(p, href)
        w.press(p, "Withdraw")

    def report_and_block():
        w.go(p, "/matches")
        report = p.locator("a[href$='/report']").first.get_attribute("href")
        w.go(p, report)
        p.locator("[name=reason]").first.evaluate(
            "e => e.tagName == 'SELECT' ? (e.selectedIndex = 1) : e.click()"
        )
        w.press(p, "Send report")
        w.go(p, "/matches")
        block = p.locator("a[href$='/block']")
        if block.count():
            w.go(p, block.first.get_attribute("href"))
            w.press(p, "Block")

    def sign_out():
        w.go(p, "/profile")
        w.press(p, "Sign out")
        w.go(p, "/deck")
        need("/login" in p.url, f"still signed in, at {p.url}")

    for fn in (
        front_door,
        pass_and_like,
        filters,
        like_becomes_a_match,
        chat,
        preferences,
        profile,
        photo,
        google,
        shifts,
        calendar_file,
        cancel_shift,
        certificate,
        withdraw,
        report_and_block,
        sign_out,
    ):
        w.step(fn.__name__.replace("_", " "), p, fn)


def signup(w):
    p, g = w.person(), w.person()

    def by_email():
        w.emailed_link(p, "/login", RILEY)
        p.wait_for_url("**/onboarding")

    def onboarding():
        p.locator("input[name=first_name]").fill("Riley")
        p.locator("select[name=age]").select_option("adult")
        p.get_by_label("Neighborhood or ZIP").fill("90026")
        p.locator("summary", has_text="Need proof of hours").click()
        for c in ("environment-parks", "food-insecurity"):
            p.locator(f"label:has(input[name='cause_{c}'][value=love])").click()
        p.locator("input[name=consent]").check()
        w.press(p, "Start swiping")
        p.wait_for_url("**/deck")

    def first_like():
        w.press(p, LIKE)
        w.sees(p, "We'll email you")

    def back_in():
        w.go(p, "/profile")
        w.press(p, "Sign out")
        w.emailed_link(p, "/login", RILEY)
        p.wait_for_url("**/deck")

    def delete_account():
        w.go(p, "/profile/delete")
        w.press(p, "Delete my account")
        w.go(p, "/deck")
        need("/login" in p.url, f"still signed in, at {p.url}")

    def by_google():
        w.go(g, "/login")
        w.press(g, "Continue with Google", "link")
        need("consent" in g.url, f"no Google page, at {g.url}")
        if w.log:  # a preview asks for none: the account is the browser's own
            g.get_by_label("Subject").fill("ana")
        g.get_by_label("Email", exact=True).fill("ana.walk@demo.causematch.test")
        g.locator("button[type=submit]").first.click()
        g.wait_for_url("**/onboarding")

    for fn in (by_email, onboarding, first_like, back_in, delete_account):
        w.step(fn.__name__.replace("_", " "), p, fn)
    w.step("by google", g, by_google)


def browse(w):
    """Signed out: what is near a ZIP code, one Like, and signed up; then an opening that
    books by itself, liked as the sample volunteer (a demo hides an emailed tester's like
    from its nonprofit, so theirs can't book)."""
    p, d, s = w.person(), w.person(), w.person()
    st = {}

    def search(who):
        w.go(who, "/")
        who.locator("[name=zip]").fill(w.zip)
        w.press(who, "See openings")
        w.sees(who, "soonest first")

    def like_card(who, title, button="Like"):
        card = who.locator(".cm-browse-card", has_text=title).first
        card.get_by_role("link", name=button).click()
        who.wait_for_load_state()
        w.sees(who, "Tell them who's coming")

    def bad_zip():
        w.go(p, "/")
        p.locator("[name=zip]").fill("10001")
        w.press(p, "See openings")
        w.sees(p, "only in Los Angeles County")

    def look_around():
        search(p)
        w.press(p, "In high school? See yours", "link")
        w.press(p, "Show openings for every age", "link")
        w.press(p, "CalFresh")  # only nonprofits that name it; again: everything
        w.sees(p, "that name CalFresh", "The county decides each case")
        w.press(p, "CalFresh")
        w.sees(p, "soonest first")

    def high_school():
        """From the front page to the students' list; an adults-only opening leads there."""
        w.go(p, "/")
        p.locator("[name=zip]").fill(w.zip)
        w.press(p, "See high school openings")
        w.sees(p, "for high school students within")
        w.press(p, "Show openings for every age", "link")
        like_card(p, "Sunday food pickups")
        p.locator("select[name=age]").select_option("16-17")
        w.sees(p, "This one is for 18 and over")
        w.press(p, "See openings for students", "link")
        w.sees(p, "for high school students within")
        p.locator(".cm-browse-card a").first.click()
        w.press(p, "← Openings for high school students", "link")
        w.press(p, "Show openings for every age", "link")

    def like_and_sign_up():
        like_card(p, "Sunday food pickups")
        p.locator("[name=first_name]").fill("Casey")
        p.locator("select[name=age]").select_option("adult")
        p.locator("[name=email]").fill(CASEY)
        p.locator("[name=consent]").check()
        before = w.log.read_text().count("FAKE EMAIL") if w.log else 0
        w.press(p, "Like")
        w.sees(p, "Check your email")
        if w.log:
            p.goto(w.link_after(before, CASEY))
        else:
            w.press(p, "Open your sign-in link", "link")
        w.sees(p, "signing up as Casey")
        w.press(p, "Sign up and like it")
        p.wait_for_url("**/deck?like=**")
        w.sees(p, "Liked!")
        w.go(p, "/matches")
        w.sees(p, "Sunday food pickups")

    def book_at_once():
        search(d)
        like_card(d, "Pack weekend lunches", "Book this shift")
        w.sees(d, "Booked at once", "nothing is booked until you open it")
        st["path"] = urlsplit(d.url).path
        w.press(d, "Try it as a volunteer")
        d.wait_for_url("**/chat/**")
        w.go(d, "/history")
        w.sees(d, "Pack weekend lunches", "Where to meet")

    def shared_link():
        """Signed in, a shared link shows the card in the deck, and one tap books it."""
        w.go(s, "/login")
        w.press(s, "Try it as a volunteer")
        s.wait_for_url("**/deck")
        w.go(s, st["path"])
        card = s.locator("[data-swipe-card]").first
        need("Pack weekend lunches" in card.inner_text(), "another card")
        w.press(s, "Book this shift")
        s.wait_for_url("**/chat/**")
        w.sees(s, "Your shift is booked")

    def delete_account():
        w.go(p, "/profile/delete")
        w.press(p, "Delete my account")

    for fn in (bad_zip, look_around, high_school, like_and_sign_up, delete_account):
        w.step(fn.__name__.replace("_", " "), p, fn)
    w.step("book at once", d, book_at_once)
    w.step("shared link", s, shared_link)


def nonprofit(w):
    p, visitor = w.person(), w.person()
    title = "Paint the library fence"

    def front_door():
        w.go(p, "/")
        w.press(p, "I'm with a nonprofit", "link")
        w.press(p, "Try it as a nonprofit")
        p.wait_for_url("**/org")
        w.sees(p, "Your openings")

    def form(zip_code):
        w.go(p, "/org/openings/new")
        p.locator("[name=title]").fill(title)
        p.locator("[name=about]").fill("Sand, prime and paint with our crew.")
        for name, value in (
            ("cause", "environment-parks"),
            ("duration_minutes", "180"),
            ("recurrence", "weekly"),
            ("orientation_required", "no"),
        ):
            p.locator(f"select[name={name}]").select_option(value)
        p.locator("[name=zip]").fill(zip_code)
        p.locator("[name=starts_at]").fill(local(1))
        p.locator("[name=slots]").fill("4")
        p.locator("[name=adult_only_ok]").check()
        w.press(p, "Post opening")

    def wrong_zip():
        form("00000")
        need(p.locator(".cm-error").count(), "no message by the field")

    def post():
        form("90026")
        w.sees(p, "Posted", title, "Add a photo")

    def copy_link():
        """What it copies opens the opening for someone signed out."""
        p.context.grant_permissions(["clipboard-read", "clipboard-write"])
        w.go(p, "/org?posted=" + re.search(r"openings/(\d+)", opening("edit"))[1])
        w.press(p, "Copy link")
        w.sees(p, "Copied")
        copied = p.evaluate("navigator.clipboard.readText()")
        w.go(visitor, urlsplit(copied).path)
        w.sees(visitor, title, "Tell them who's coming")

    def opening(action):
        w.go(p, "/org")
        card = p.locator("div", has_text=title).filter(
            has=p.locator(f"a[href$='/{action}']")
        )
        return card.last.locator(f"a[href$='/{action}']").first.get_attribute("href")

    def edit():
        w.go(p, opening("edit"))
        p.locator("[name=slots]").fill("6")
        w.press(p, "Save changes")

    def opening_photo():
        w.go(p, opening("media"))
        p.locator("input[type=file]").set_input_files(picture())
        w.press(p, "Save photo")
        p.locator("[name=event_url]").fill("https://example.org/fence")
        w.press(p, "Save link")

    def last_minute():
        w.go(p, opening("edit").replace("/edit", "/urgent"))
        need("/urgent" in p.url, f"the page sent me to {p.url}")
        p.locator(
            "main button[type=submit], form[action$='/urgent'] button"
        ).last.click()
        p.wait_for_url("**/org**")
        w.press(p, "Stop last-minute call")

    def close_and_reopen():
        w.go(p, opening("close"))
        w.press(p, "Close opening")
        w.go(p, "/org")
        p.locator("div", has_text=title).get_by_role(
            "button", name="Reopen"
        ).last.click()

    def accept():
        w.go(p, "/org/inbox")
        w.press(p, "Accept")
        p.wait_for_url("**accepted**")

    def decline_and_undo():
        w.go(p, "/org/inbox")
        w.press(p, "Decline")
        w.sees(p, "hasn't been told yet")
        w.press(p, "Undo")
        p.get_by_role("button", name="Decline").first.wait_for()

    def chat():
        w.go(p, "/org/inbox")
        p.locator("a[href^='/org/chat/']").first.click()
        p.locator("input[name=msg]").fill("See you on Saturday")
        w.press(p, "Send")
        w.sees(p, "See you on Saturday")

    def schedule():
        w.go(p, "/org/inbox")
        p.get_by_text("More", exact=True).last.click()
        p.get_by_role("link", name="Schedule another shift").last.click()
        p.locator("[name=starts_at]").fill(local(9, 14))
        p.locator("[name=duration_minutes]").select_option("120")
        w.press(p, "Schedule")

    def attended():
        w.go(p, "/org/shifts")
        w.press(p, "Attended")
        w.sees(p, "Marked this week", "3 hours confirmed")

    def correct():
        w.go(p, "/org/shifts")
        p.locator("summary", has_text="Correct").first.click()
        fold = p.locator("details[open]").first
        fold.locator("select[name=minutes]").select_option("120")
        fold.get_by_role("button").first.click()
        w.sees(p, "2 hours confirmed", "Corrected")

    def cancel():
        w.go(p, "/org/shifts")
        p.get_by_role("button", name=re.compile("^Cancel")).first.click()
        p.wait_for_load_state()

    def organization():
        w.go(p, "/org/organization")
        f = p.locator("form", has=p.locator("[name=about]"))
        f.locator("[name=about]").fill("We feed our neighbors.")
        f.locator("[name=confirms_hours]").check()
        f.locator("[name=calfresh_hours]").check()
        f.locator("[name=hours_email]").fill("hours@example.org")
        f.get_by_role("button", name="Save details").click()
        p.wait_for_url("**notice=saved**")

    def logo():
        w.go(p, "/org/organization")
        p.locator("form[action$='/logo'] input[type=file]").set_input_files(picture())
        w.press(p, "Save logo")

    def report_and_block():
        w.go(p, "/org/inbox")
        p.get_by_text("More", exact=True).first.click()
        p.get_by_role("link", name="Report").first.click()
        p.locator("[name=reason]").first.evaluate(
            "e => e.tagName == 'SELECT' ? (e.selectedIndex = 1) : e.click()"
        )
        w.press(p, "Send report")
        w.go(p, "/org/inbox")
        p.get_by_text("More", exact=True).first.click()
        p.get_by_role("link", name="Block").first.click()
        w.press(p, "Block")

    def sign_out():
        w.press(p, "Sign out")
        w.go(p, "/org/inbox")
        need("/org/login" in p.url, f"still signed in, at {p.url}")

    def emailed():
        w.emailed_link(p, "/org/login", "pat@demo.causematch.test")
        p.wait_for_url("**/org")

    for fn in (
        front_door,
        wrong_zip,
        post,
        copy_link,
        edit,
        opening_photo,
        last_minute,
        close_and_reopen,
        accept,
        decline_and_undo,
        chat,
        schedule,
        attended,
        correct,
        cancel,
        organization,
        logo,
        report_and_block,
        sign_out,
        emailed,
    ):
        refused = 400 if fn is wrong_zip else None
        w.step(fn.__name__.replace("_", " "), p, fn, refused)


def admin(w):
    p, c = w.person(), w.person()

    def claim():
        w.go(c, "/org/login")
        w.press(c, "Add your nonprofit", "link")
        c.locator("[name=ein]").fill("99-0000001")
        c.locator("[name=org_name], [name=name]").first.fill("Echo Park Tool Library")
        c.get_by_label("Your name").fill("Jordan Reyes")
        c.get_by_label("Your email").fill(JORDAN)
        c.get_by_text("I'm authorized to represent this organization").click()
        w.press(c, "Request access")
        w.sees(c, "What happens next")

    def front_door():
        w.go(p, "/org/login")
        w.press(p, "Try it as an admin")
        p.wait_for_url("**/admin")

    def pages():
        for path in (
            "",
            "/metrics",
            "/orgs",
            "/claims",
            "/blocks",
            "/admins",
            "/reports",
        ):
            w.go(p, "/admin" + path)
            need("/login" not in p.url, "not signed in")
            wide = p.evaluate("document.documentElement.scrollWidth - innerWidth")
            need(wide <= 0, f"/admin{path} scrolls sideways by {wide}px")

    def numbers_file():
        r = p.context.request.get(p.url.split("/admin")[0] + "/admin/metrics.csv")
        need(r.ok, f"metrics.csv: {r.status}")

    def approve():
        w.go(p, "/admin/claims")
        card = p.locator("div", has_text="Jordan Reyes").filter(
            has=p.get_by_role("button", name="Approve")
        )
        card.last.get_by_role("button", name="Approve").click()
        # another name than the IRS has for that number: the admin must tick it
        p.locator("input[name=name_checked]").check()
        card.last.get_by_role("button", name="Approve").click()
        p.get_by_text("Approved", exact=False).first.wait_for()
        need(not p.locator("input[name=name_checked]").count(), "not approved")

    def decline():
        w.go(p, "/admin/claims")
        w.press(p, "Decline")

    def claimant_gets_in():
        w.emailed_link(c, "/org/login", JORDAN)
        c.wait_for_url("**/org")

    def dismiss_report():
        w.go(p, "/admin/reports")
        w.press(p, "Dismiss")

    def sign_out():
        w.go(p, "/admin")
        w.press(p, "Sign out")
        w.go(p, "/admin")
        need("/org/login" in p.url, f"still signed in, at {p.url}")

    w.step("claim", c, claim)
    for fn in (front_door, pages, numbers_file, approve, decline):
        w.step(fn.__name__.replace("_", " "), p, fn)
    w.step("claimant gets in", c, claimant_gets_in)
    for fn in (dismiss_report, sign_out):
        w.step(fn.__name__.replace("_", " "), p, fn)


def together(w):
    """One shift from both sides: posted, liked, screened, talked about, worked, its hours
    sent, confirmed and on a certificate."""
    o, v = w.person(), w.person()
    title, st = "Sort the seed library", {}

    def front_door():
        w.go(o, "/org/login")
        w.press(o, "Try it as a nonprofit")
        o.wait_for_url("**/org")

    def post():
        w.go(o, "/org/openings/new")
        o.locator("[name=title]").fill(title)
        o.locator("[name=about]").fill("Sort and label donated seeds.")
        for name, value in (
            ("cause", "environment-parks"),
            ("duration_minutes", "180"),
            ("recurrence", "one_time"),
            ("orientation_required", "no"),
        ):
            o.locator(f"select[name={name}]").select_option(value)
        o.locator("[name=zip]").fill("90026")
        o.locator("[name=starts_at]").fill(local(5))
        o.locator("[name=slots]").fill("4")
        o.locator("[name=adult_only_ok]").check()
        for box in ("screening", "screening_kind"):
            o.locator(f"[name={box}]").first.evaluate("e => e.click()")
        o.locator("[name=screening_url]").fill("https://example.org/check")
        o.locator("[name=screening_note]").fill("Fill in the short form.")
        o.locator("[name=meeting_place]").fill("12 Example St, side door")
        w.press(o, "Post opening")
        w.sees(o, "Posted")
        st["id"] = o.url.split("posted=")[1].split("&")[0]

    def volunteer():
        # a demo copy: a demo hides a like by someone's own address from its nonprofit
        w.go(v, "/login")
        w.press(v, "Try it as a volunteer")
        v.wait_for_url("**/deck")

    def like():
        w.go(v, f"/deck?card={st['id']}")
        need(title in v.locator("[data-swipe-card]").first.inner_text(), "other card")
        w.press(v, "Like")
        v.wait_for_timeout(1000)
        w.go(v, "/matches")
        w.sees(v, title)

    def accept():
        w.go(o, "/org/inbox")
        card = o.locator("div", has_text=title).filter(
            has=o.get_by_role("button", name="Accept")
        )
        card.last.get_by_role("button", name="Accept").click()
        o.wait_for_url("**accepted**")

    def waits_for_screening():
        w.go(v, "/matches")
        w.sees(v, "to confirm your screening", "Fill in the short form.")
        need("12 Example St" not in v.content(), "told where before a shift is booked")
        link = v.get_by_role("link", name="Start on example.org").first
        need(link.get_attribute("href") == "https://example.org/check", "wrong link")

    def confirm_screening():
        w.go(o, "/org/inbox")
        w.press(o, "Confirm screening", "link")
        w.press(o, "Confirm")
        o.wait_for_url("**notice=screened**")

    def booked():
        w.go(v, "/history")
        w.sees(v, title, "Where to meet: 12 Example St, side door")
        href = v.locator("a[href$='.ics']").first.get_attribute("href")
        st["shift"] = re.search(r"/shifts/(\d+)", href).group(1)

    def still_coming():
        w.go(v, f"/shifts/{st['shift']}/confirm")
        w.press(v, "Yes, I'll be there")
        w.go(o, "/org/shifts")
        w.sees(o, "Confirmed")

    def talk():
        w.go(v, "/matches")
        w.sees(v, title, "12 Example St")
        v.locator("a[href^='/chat/']").first.click()  # the newest match
        match = v.url.split("/chat/")[1].split("?")[0]
        w.go(o, f"/org/chat/{match}")
        o.locator("input[name=msg]").fill("Bring reading glasses")
        w.press(o, "Send")
        w.sees(v, "Bring reading glasses")  # arrives with no reload
        v.locator("input[name=msg]").fill("Will do")
        w.press(v, "Send")
        w.sees(o, "Will do")

    def another_shift_booked_then_cancelled():
        """The volunteer reads of both in the chat (a demo copy has no address to email)."""
        chat = v.url.split("?")[0]
        w.go(o, f"/org/matches/{chat.split('/chat/')[1]}/shifts/new")
        o.locator("[name=starts_at]").fill(local(12, 14))
        o.locator("[name=duration_minutes]").select_option("120")
        w.press(o, "Schedule")
        v.goto(chat)
        w.sees(v, "booked you for")
        w.go(o, "/org/shifts")
        card = o.locator("div", has_text=title).filter(
            has=o.get_by_role("button", name="Cancel this shift")
        )
        card.last.get_by_role("button", name="Cancel this shift").click()
        o.wait_for_load_state()
        v.goto(chat)
        w.sees(v, "cancelled your shift on")

    def send_hours():
        # time can't pass in a walk: the shift moves to two days ago, in the walk's own
        # throwaway database
        found = re.search(r"\(database (.+?)\)", w.log.read_text())
        db = sqlite3.connect(found.group(1), timeout=10)
        with db:
            db.execute(
                "UPDATE shift SET starts_at = ? WHERE id = ?", [local(-2), st["shift"]]
            )
        db.close()
        w.go(v, "/history")
        v.locator("form[action$='/hours'] button").first.click()
        w.sees(v, "Hours sent")

    def confirm_hours():
        w.go(o, "/org/shifts")
        w.sees(o, "Sam Lee sent 3 hours")
        old = o.context.new_page()  # a second tab, left open
        w.go(old, "/org/shifts")
        w.press(o, "Confirm 3 hours")
        w.sees(o, "3 hours confirmed")
        form = old.locator(f"form[action='/org/shifts/{st['shift']}/mark']").last
        form.get_by_role("button", name="No-show").click()
        w.sees(old, "Someone already marked that shift", "3 hours confirmed")
        old.close()

    def certificate():
        w.go(v, "/me/hours")
        w.sees(v, "6 hours")  # these and the 3 the demo volunteer arrives with
        v.locator("select[name=period]").first.select_option("all")
        v.get_by_role("button", name=re.compile("certificate$")).first.click()
        v.wait_for_url("**/hours/certificate/*")
        w.sees(v, "Sam Lee", title)

    steps = (
        (o, front_door),
        (o, post),
        (v, volunteer),
        (v, like),
        (o, accept),
        (v, waits_for_screening),
        (o, confirm_screening),
        (v, booked),
        (o, still_coming),
        (v, talk),
        (o, another_shift_booked_then_cancelled),
        (v, send_hours),
        (o, confirm_hours),
        (v, certificate),
    )
    # a deployed preview's shift can't be moved into the past
    for page, fn in steps if w.log else steps[:-3]:
        w.step(fn.__name__.replace("_", " "), page, fn)


def student(w):
    """A high school student: signs up, waits for a parent, and is booked when the
    nonprofit accepts. The parent's part needs the local log."""
    p, a, v, o = w.person(), w.person(), w.person(), w.person()
    again, boss = w.person(), w.person()
    title, st = "Sort books with students", {}

    def signs_up():
        w.emailed_link(p, "/login", STUDENT)
        p.wait_for_url("**/onboarding")
        p.locator("input[name=first_name]").fill("Noa")
        p.locator("select[name=age]").select_option("16-17")
        p.locator("input[name=parent_email]").fill(PARENT)
        p.get_by_label("Neighborhood or ZIP").fill("90026")
        p.locator("input[name=consent]").check()
        w.press(p, "Start swiping")
        p.wait_for_url("**/deck")
        w.sees(p, "Waiting for your parent or guardian")

    def like_is_saved():
        for _ in range(2):
            w.press(p, "Like")
            w.sees(p, "Saved! We send your like when your parent or guardian says yes.")
            p.wait_for_timeout(700)  # the next card
        w.go(p, "/matches")
        w.sees(p, "Waiting for your parent or guardian")
        st["saved"] = p.locator("form[action^='/matches/saved/']").count()
        need(st["saved"] == 2, f"{st['saved']} saved likes, not 2")
        p.get_by_role("button", name="Remove").first.click()
        p.wait_for_load_state()
        w.sees(p, "Removed. The opening is back in your cards.")
        need(p.locator("form[action^='/matches/saved/']").count() == 1, "not removed")

    def parent_agrees():
        links = re.findall(r"https?://\S+(/parent/[\w-]+)", w.log.read_text())
        st["link"] = links[-1]
        w.go(a, st["link"])
        w.sees(a, "When you agree, we ask")
        a.locator("input[name=name]").fill("Dana Walker")
        a.locator("input[name=guardian]").check()
        w.press(a, "I agree")
        w.sees(a, "You agreed that Noa can volunteer")

    def saved_like_went_out():
        w.go(p, "/matches")
        w.sees(p, "Your likes")
        need("Waiting for your parent" not in p.content(), "still waiting")

    def likes():
        w.go(p, "/deck")
        w.press(p, "Like")
        w.sees(p, "We'll email you")

    def parent_withdraws():
        w.go(a, st["link"])
        w.press(a, "Withdraw my permission")
        w.sees(a, "You said no")
        w.go(p, "/deck")
        w.sees(p, "Your parent or guardian didn't agree")

    def no_way_back_as_an_adult():
        w.emailed_link(again, "/login", STUDENT.replace("@", "+x@"))
        again.wait_for_url("**/onboarding")
        again.locator("input[name=first_name]").fill("Noa")
        again.locator("select[name=age]").select_option("adult")
        again.get_by_label("Neighborhood or ZIP").fill("90026")
        again.locator("input[name=consent]").check()
        w.press(again, "Start swiping")
        w.sees(again, "This email already has a student account")

    def admin_clears_an_18_year_old():
        w.go(boss, "/org/login")
        w.press(boss, "Try it as an admin")
        boss.wait_for_url("**/admin")
        for address, said in (
            ("nobody.walk@demo.causematch.test", "No student account has that email"),
            (STUDENT, "The student limits are lifted"),
        ):
            w.go(boss, "/admin/blocks")
            boss.locator("input[name=email]").fill(address)
            w.press(boss, "They are 18")
            w.sees(boss, said)
        w.go(p, "/deck")
        need("didn't agree" not in p.content(), "still a student")
        w.press(p, "Like")

    def nonprofit_posts():
        w.go(o, "/org/login")
        w.press(o, "Try it as a nonprofit")
        o.wait_for_url("**/org")
        w.go(o, "/org/openings/new")
        o.locator("[name=title]").fill(title)
        o.locator("[name=about]").fill("Sort donated books by age.")
        for name, value in (
            ("cause", "food-insecurity"),
            ("duration_minutes", "120"),
            ("recurrence", "one_time"),
            ("orientation_required", "no"),
            ("min_age", "16"),
        ):
            o.locator(f"select[name={name}]").select_option(value)
        o.locator("[name=zip]").fill("90026")
        o.locator("[name=starts_at]").fill(local(6))
        o.locator("[name=slots]").fill("4")
        o.locator("[name=minors_ok]").check()
        o.locator("[name=adult_only_ok]").check()
        w.press(o, "Post opening")
        w.sees(o, "Posted")
        st["id"] = o.url.split("posted=")[1].split("&")[0]

    def sample_student_likes():
        w.go(v, "/login")
        w.press(v, "Try it as a high school student")
        v.wait_for_url("**/deck")
        w.go(v, f"/deck?card={st['id']}")
        need(title in v.locator("[data-swipe-card]").first.inner_text(), "other card")
        w.press(v, "Like")
        v.wait_for_timeout(1000)
        w.go(v, "/matches")
        w.sees(v, title)

    def nonprofit_accepts():
        w.go(o, "/org/inbox")
        card = o.locator("div", has_text=title).filter(
            has=o.get_by_role("button", name="Accept")
        )
        need("16 or 17. Parent agreed" in card.last.inner_text(), "no age on the card")
        card.last.get_by_role("button", name="Accept").click()
        o.wait_for_url("**accepted**")
        w.go(v, "/history")
        w.sees(v, title)

    def student_chats():
        w.go(v, "/matches")
        v.locator("a[href^='/chat/']").first.click()
        v.locator("input[name=msg]").fill("See you there")
        w.press(v, "Send")
        w.sees(v, "See you there")

    mine = (
        (p, signs_up),
        (p, like_is_saved),
        (a, parent_agrees),
        (p, saved_like_went_out),
        (p, likes),
        (a, parent_withdraws),
        (again, no_way_back_as_an_adult),
        (boss, admin_clears_an_18_year_old),
    )
    for page, fn in mine if w.log else mine[:2]:
        w.step(fn.__name__.replace("_", " "), page, fn)
    for page, fn in (
        (o, nonprofit_posts),
        (v, sample_student_likes),
        (o, nonprofit_accepts),
        (v, student_chats),
    ):
        w.step(fn.__name__.replace("_", " "), page, fn)


def safety(w):
    """What an admin does about a report, and what the people it is about then see."""
    a, o, v, v2 = w.person(), w.person(), w.person(), w.person()

    def front_door():
        for page in (v, v2):
            w.go(page, "/login")
            w.press(page, "Try it as a volunteer")
            page.wait_for_url("**/deck")
        w.go(o, "/org/login")
        w.press(o, "Try it as a nonprofit")
        o.wait_for_url("**/org")
        w.go(a, "/org/login")
        w.press(a, "Try it as an admin")
        a.wait_for_url("**/admin")

    def match_of(page):
        w.go(page, "/matches")
        link = page.locator("a[href^='/chat/']").last.get_attribute("href")
        return re.search(r"/chat/(\d+)", link).group(1)

    def report(page, path):
        w.go(page, path)
        page.locator("[name=reason]").first.evaluate(
            "e => e.tagName == 'SELECT' ? (e.selectedIndex = 1) : e.click()"
        )
        w.press(page, "Send report")

    def act(button, match=""):
        """Press a report's button; the report then leaves the list."""
        w.go(a, "/admin/reports")
        found = a.get_by_role("button", name=button, exact=True)
        card = a.locator("div", has_text=f"match {match}").filter(has=found).last
        before = found.count()
        need(before, f"no report offers {button}")
        card.get_by_role("button", name=button, exact=True).click()
        a.wait_for_load_state()
        w.go(a, "/admin/reports")
        need(found.count() < before, f"{button} left the report open")

    def remove_photo():
        act("Remove photo")

    def suspend():
        match = match_of(v)
        report(o, f"/org/matches/{match}/report")
        act("Suspend user", f"{match},")
        w.go(v, "/deck")
        need("/login" in v.url, f"a suspended volunteer is still in, at {v.url}")

    def unblock():
        w.go(v2, f"/matches/{match_of(v2)}/block")
        w.press(v2, "Block")
        w.go(a, "/admin/blocks")
        buttons = a.get_by_role("button", name="Unblock")
        before = buttons.count()
        need(before, "the block isn't listed")
        buttons.first.click()
        a.wait_for_load_state()
        w.go(a, "/admin/blocks")
        need(buttons.count() == before - 1, "still blocked")

    def wrong_ein():
        w.go(a, "/admin/orgs")
        a.locator("[name=ein]").first.fill("123")
        w.press(a, "Look up")
        w.sees(a, "An EIN is nine digits")

    def look_up():  # asks ProPublica for real, so not in CI
        w.go(a, "/admin/orgs")
        a.locator("[name=ein]").first.fill("53-0196605")
        w.press(a, "Look up")
        w.sees(a, "ProPublica:")

    def deactivate():
        w.go(v2, "/login")
        w.press(v2, "Try it as a volunteer")
        v2.wait_for_url("**/deck")
        match = match_of(v2)
        report(v2, f"/matches/{match}/report")
        act("Deactivate org", f"{match},")
        w.go(a, "/admin/orgs")
        w.sees(a, "· Deactivated")
        # its openings are closed, and pressing Reopen is refused
        w.go(o, "/org")
        closed = o.get_by_role("button", name="Reopen").count()
        need(closed, "a deactivated nonprofit's openings are still open")
        w.press(o, "Reopen")
        w.go(o, "/org")
        need(
            o.get_by_role("button", name="Reopen").count() == closed,
            "a deactivated nonprofit reopened an opening",
        )

    steps = [front_door, remove_photo, suspend, unblock, wrong_ein, deactivate]
    if not w.log:
        steps.insert(-1, look_up)
    for fn in steps:
        refused = 403 if fn is deactivate else None
        w.step(fn.__name__.replace("_", " "), a, fn, refused)


WALKS = {
    f.__name__: f
    for f in (volunteer, browse, signup, student, nonprofit, admin, together, safety)
}


def walk_at(base, names, shots, size):
    done = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for name in names:
            w = Walk(name, browser, base, None, shots, size)
            WALKS[name](w)
            done.append(w)
        browser.close()
    return done


def walk(name, shots, size=PHONE):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    log = Path(tempfile.mkdtemp(prefix="causematch-walk-")) / "demo.log"
    with log.open("w") as out:
        demo = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts/demo.py"), "--port", str(port)],
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=ROOT,
            env=os.environ | {"PYTHONUNBUFFERED": "1"},
        )
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/privacy", timeout=2)
                break
            except OSError:
                time.sleep(0.5)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            w = Walk(name, browser, f"http://localhost:{port}", log, shots, size)
            WALKS[name](w)
            browser.close()
    finally:
        demo.terminate()
        demo.wait()
    return w


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--screenshots", metavar="DIR", help="save one PNG per step here")
    p.add_argument("--only", nargs="+", choices=WALKS, default=list(WALKS))
    p.add_argument("--desktop", action="store_true", help="not a phone: a laptop")
    p.add_argument("--at", metavar="URL", help="walk this deployed preview (see above)")
    a = p.parse_args()
    size = DESKTOP if a.desktop else PHONE
    shots = Path(a.screenshots) if a.screenshots else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    if a.at:
        global SECRET
        SECRET = os.environ.get("PREVIEW_PASSWORD", "")
        host = urlsplit(a.at).hostname or ""
        if not SECRET or not a.at.startswith("https://") or "preview" not in host:
            p.error("--at needs PREVIEW_PASSWORD and a preview's https address")
        done = walk_at(a.at.rstrip("/"), a.only, shots, size)
    else:
        with ThreadPoolExecutor(len(a.only)) as pool:
            done = list(pool.map(lambda n: walk(n, shots, size), a.only))
    for w in done:
        print(f"--- {w.name}", *w.lines, sep="\n")
    failed = sum(w.failed for w in done)
    print(f"summary: {sum(len(w.lines) for w in done) - failed} ok, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
