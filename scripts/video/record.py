"""Record the full story: a new nonprofit and a new volunteer join, match, chat, and the
volunteer's hours get confirmed and certified.

python record.py BASE_URL SERVER_LOG BEATS.json DURATIONS.json DB OUT_DIR

The environment variable DEMO_PUBLIC_URL (an https origin, no path) is required: it is the
address the certificate page's check link shows on screen instead of BASE_URL's local one.

BASE_URL is scripts/video/serve.py's server and DB its throwaway database (one step edits
it: "after the shift" moves the shift's start into the past). Four recordings (phone:
Riley; jordan: the new coordinator; admin; guest: a signed-out visitor) and timeline.json. Each beat lasts at least as
long as its voice-over line. Any console error, page error, failed request, 5xx answer or
server error makes the run fail, after the recordings are saved so you can look.
"""

import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import demo  # scripts/demo.py: refuse_production

from app import totp  # demo put the repo on sys.path

BASE, LOG = sys.argv[1], Path(sys.argv[2])
# The app's own origin must stay the local one (it refuses posts from any other), so the
# check link's origin is swapped in the page's text as the page is built (PUBLIC_TEXT), and
# every beat checks that no page shows the local address.
PUBLIC = os.environ.get("DEMO_PUBLIC_URL", "").rstrip("/")
if re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?", PUBLIC) is None:
    sys.exit(
        "DEMO_PUBLIC_URL must be set to the public https origin the video shows, "
        "e.g. https://example.org (no path): refusing to record a local address"
    )
BEATS = json.loads(Path(sys.argv[3]).read_text())
DUR = json.loads(Path(sys.argv[4]).read_text())
DB = sys.argv[5]
OUT = Path(sys.argv[6])
OUT.mkdir(parents=True, exist_ok=True)
GAP = 0.8  # seconds of quiet after each line
SHIFT_HOURS = 3  # the opening's length: "3 hours", which Attended confirms in one tap

CURSOR = """
(() => {
  const go = () => {
    if (document.getElementById('cm-cursor')) return;
    const d = document.createElement('div');
    d.id = 'cm-cursor';
    Object.assign(d.style, {position: 'fixed', left: '-100px', top: '-100px', width: '26px',
      height: '26px', margin: '-13px 0 0 -13px', borderRadius: '50%', zIndex: 2147483647,
      background: 'rgba(192,69,42,0.30)', border: '2px solid rgba(192,69,42,0.85)',
      pointerEvents: 'none', transition: 'transform 120ms ease'});
    document.documentElement.appendChild(d);
    const at = (x, y) => { d.style.left = x + 'px'; d.style.top = y + 'px'; };
    addEventListener('mousemove', e => { at(e.clientX, e.clientY);
      sessionStorage.setItem('cm-xy', e.clientX + ',' + e.clientY); }, true);
    addEventListener('mousedown', () => { d.style.transform = 'scale(0.65)'; }, true);
    addEventListener('mouseup', () => { d.style.transform = 'scale(1)'; }, true);
    const last = sessionStorage.getItem('cm-xy');
    if (last) { const [x, y] = last.split(','); at(x, y); }
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go); else go();
})();
"""

# Runs in every page before it is drawn: the app's own (local) origin, wherever the page
# prints it as text (the certificate's check link), becomes the public one. Only text nodes
# change, so not even the first frames show a local address, and the app is untouched.
PUBLIC_TEXT = """
(() => {
  const from = location.origin, to = __PUBLIC__;
  if (!from.startsWith('http')) return;
  const fix = n => {
    if (n.nodeType === 3) { if (n.nodeValue.includes(from)) n.nodeValue = n.nodeValue.split(from).join(to); }
    else n.childNodes.forEach(fix);
  };
  new MutationObserver(ms => ms.forEach(m => {
    m.addedNodes.forEach(fix);
    if (m.type === 'characterData') fix(m.target);
  })).observe(document, {childList: true, subtree: true, characterData: true});
})();
""".replace("__PUBLIC__", json.dumps(PUBLIC))

problems = []


def watch(name, page):
    """Collect what a person watching the browser's console would see go wrong."""
    page.on(
        "console",
        lambda m: (
            problems.append(
                f"{name} console {m.type}: {m.text} ({m.location.get('url')})"
            )
            if m.type in ("error", "assert")
            else None
        ),
    )
    page.on("pageerror", lambda e: problems.append(f"{name} page error: {e}"))
    page.on(
        "requestfailed", lambda r: problems.append(f"{name} request failed: {r.url}")
    )
    page.on(
        "response",
        lambda r: (
            problems.append(f"{name} HTTP {r.status}: {r.url}")
            if r.status >= 500
            else None
        ),
    )


def hold(s):
    time.sleep(s)


def link_text(page):
    return page.get_by_text("/check/").first.inner_text()


def visible_text(page):
    try:
        return page.locator("body").inner_text(timeout=2000)
    except Exception:  # noqa: BLE001  a page mid-navigation: checked at the next beat
        return ""


def no_local_address(*pages):
    """Fail the run if any page's visible text holds the local address."""
    for page in pages:
        if urlsplit(BASE).netloc in visible_text(page):
            problems.append(f"local address on screen ({page.url})")


def point(page, loc, steps=12):
    """Move the cursor onto loc, first scrolling it clear of the fixed top bar and the
    phone's bottom tab bar (a tap under the tab bar would hit the tab instead)."""
    loc.scroll_into_view_if_needed()
    box = loc.bounding_box()
    vh = page.viewport_size["height"]
    if box["y"] < 80 or box["y"] + box["height"] > vh - 120:
        loc.evaluate("e => e.scrollIntoView({behavior: 'smooth', block: 'center'})")
        hold(0.8)
        box = loc.bounding_box()
    page.mouse.move(
        box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=steps
    )
    hold(0.2)


def tap(page, loc):
    point(page, loc)
    loc.click()


def smooth_to(page, loc):
    loc.evaluate("e => e.scrollIntoView({behavior: 'smooth', block: 'center'})")
    hold(0.7)


def type_in(page, loc, text, delay=45):
    tap(page, loc)
    loc.press_sequentially(text, delay=delay)
    hold(0.3)


def fill_in(page, loc, text):
    """Fill a field at once (no typing), the cursor on it first."""
    point(page, loc)
    loc.fill(text)
    hold(0.2)


def email_count():
    return LOG.read_text().count("FAKE EMAIL")


def link_after(before, masked, path="/org/login/verify"):
    """The sign-in link in the fake emailer's log line for the masked address (the
    nonprofit sign-in's by default, the volunteer's with path="/login/verify")."""
    deadline = time.time() + 15
    while time.time() < deadline:
        text = LOG.read_text()
        if text.count("FAKE EMAIL") > before:
            hits = re.findall(
                rf"FAKE EMAIL to {re.escape(masked)}.*?({re.escape(path)}\?token=[\w-]+)",
                text,
                re.DOTALL,
            )
            if hits:
                return hits[-1]
        time.sleep(0.2)
    raise RuntimeError(f"no sign-in link for {masked}")


def days_pass():
    """Time can't pass during a live recording: move Riley's shift at Silver Lake Garden
    Friends to two days ago, 9 am Los Angeles time (the app's clock), in the throwaway
    database. Refuses production, a database outside the demo seed, and a path in the repo."""
    demo.refuse_production()
    from app import demo_seed

    path = Path(DB).resolve()
    if path.is_relative_to(ROOT):
        raise RuntimeError(
            f"{path} is inside the repo: only a throwaway database is edited"
        )
    started = (
        datetime.now(ZoneInfo("America/Los_Angeles")) - timedelta(days=2)
    ).strftime("%Y-%m-%dT09:00")
    db = sqlite3.connect(f"file:{path}?mode=rw", uri=True, timeout=10)
    try:
        with db:  # one transaction: committed on success, rolled back on any error
            if not db.execute(
                "SELECT 1 FROM profile WHERE email = ?", [demo_seed.ADMIN[0]]
            ).fetchone():
                raise RuntimeError(f"{path} doesn't hold the demo seed: not editing it")
            done = db.execute(
                "UPDATE shift SET starts_at = ? WHERE status = 'scheduled' AND match_id IN "
                "(SELECT m.id FROM match m JOIN opening o ON o.id = m.opening_id "
                "JOIN org g ON g.id = o.org_id WHERE g.name = 'Silver Lake Garden Friends')",
                [started],
            ).rowcount
            if done != 1:
                raise RuntimeError(f"expected to move 1 shift, moved {done}")
    finally:
        db.close()


timeline = []
SHOWN = []  # the pages the camera sees, checked at each beat for a local address
marks = {}  # named moments inside a beat, for the short cut and the screen switch
t0 = None
need_until = 0.0


def mark(name):
    marks[name] = round(time.monotonic() - t0, 2)


def beat(bid):
    """Start a beat once the previous one's line has had its time."""
    global need_until
    now = time.monotonic() - t0
    if now < need_until:
        hold(need_until - now)
    no_local_address(*SHOWN)
    start = round(time.monotonic() - t0, 2)
    timeline.append({"id": bid, "t": start})
    need_until = start + DUR[bid] + GAP


def story(vol, org, adm, gst):
    SHOWN.extend((vol, org, adm, gst))
    # intro, under the title card: the admin signs in, every page is opened
    beat("intro")
    before = email_count()
    adm.goto("/org/login")
    adm.get_by_label("Email").fill("ada@demo.causematch.test")
    adm.get_by_role("button", name="Email me a link").click()
    adm.goto(link_after(before, "a***@d"))
    adm.get_by_role("button", name="Sign in").click()
    adm.wait_for_url("**/admin/second-step")
    key = adm.locator("code").inner_text().replace(" ", "")
    adm.get_by_label("Code").fill(totp.code_at(key, int(time.time()) // totp.STEP))
    adm.get_by_role("button", name="Turn it on").click()
    adm.get_by_role("link", name="I've saved them").click()
    adm.wait_for_url("**/admin")
    adm.goto("/admin/claims")
    org.goto("/org/claim")
    vol.goto("/login")
    for p, xy in ((vol, (195, 560)), (org, (640, 420)), (adm, (640, 420))):
        p.mouse.move(*xy)

    # 1. Jordan asks for access
    beat("claim")
    hold(0.6)
    type_in(org, org.get_by_label("Organization's EIN"), "99-0000001", 60)
    type_in(
        org, org.get_by_label("Organization name"), "Silver Lake Garden Friends", 25
    )
    fill_in(org, org.get_by_label("Your name"), "Jordan Reyes")
    fill_in(org, org.get_by_label("Your email"), "jordan@silverlake.example")
    tap(org, org.get_by_text("I'm authorized to represent this organization"))
    tap(org, org.get_by_role("button", name="Request access"))
    org.get_by_text("We'll review your request").wait_for()
    hold(0.5)
    adm.reload()  # off camera: the admin's list now holds Jordan's request

    # 2. the admin approves, then Jordan signs in from the emailed link
    beat("approve")
    hold(0.4)
    card = adm.locator("div", has_text="Jordan Reyes").last
    point(adm, card.get_by_text("Jordan Reyes").first)
    hold(0.4)
    tap(adm, card.get_by_role("button", name="Approve"))
    adm.get_by_text("Approved").first.wait_for()
    hold(0.6)
    mark("signin")  # compose switches from the admin's screen to Jordan's here
    org.goto("/org/login")
    before = email_count()
    fill_in(org, org.get_by_label("Email"), "jordan@silverlake.example")
    tap(org, org.get_by_role("button", name="Email me a link"))
    link = link_after(before, "j***@s")
    hold(1.2)  # the "check your email" page
    org.goto(link)
    hold(0.5)
    tap(org, org.get_by_role("button", name="Sign in"))
    org.wait_for_url("**/org")

    # 3. Jordan says the nonprofit confirms hours, then posts an opening
    beat("post")
    tap(org, org.get_by_role("link", name="Organization").first)
    org.wait_for_url("**/org/organization")
    confirms = org.get_by_text("We can confirm volunteer hours")
    smooth_to(org, confirms)
    tap(org, confirms)
    # the Organization page has two "Save details": the one in the confirms-hours form
    tap(
        org,
        org.locator("form")
        .filter(has=confirms)
        .get_by_role("button", name="Save details"),
    )
    org.wait_for_url("**notice=saved**")
    tap(org, org.get_by_role("link", name="Openings").first)
    org.wait_for_url("**/org")
    tap(org, org.get_by_role("link", name="Post an opening"))
    org.wait_for_url("**/org/openings/new")
    mark("form")
    fill_in(
        org,
        org.get_by_label('Opening title, e.g. "Saturday pantry sorting"'),
        "Weed and water the community garden",
    )
    fill_in(
        org,
        org.get_by_label("What will volunteers do?"),
        "Pull weeds, water the beds and tidy the tool shed with our crew.",
    )
    # the rest is set at once, then the filled form scrolls by once on the way to Post
    # (the next Saturday at 9 am: a time Riley ticks as free, the deck's reason chip)
    la = datetime.now(ZoneInfo("America/Los_Angeles"))
    start = (la + timedelta(days=(5 - la.weekday()) % 7 or 7)).replace(hour=9, minute=0)
    for sel, value in (
        ("select[name=cause]", "environment-parks"),
        ("input[name=zip]", "90026"),
        ("input[name=starts_at]", start.strftime("%Y-%m-%dT%H:%M")),
        ("select[name=duration_minutes]", str(SHIFT_HOURS * 60)),
        ("select[name=recurrence]", "one_time"),
        ("input[name=slots]", "4"),
        ("select[name=orientation_required]", "no"),
    ):
        org.locator(sel).evaluate("(e, v) => { e.value = v; }", value)
    org.locator("input[name=adult_only_ok]").evaluate("e => { e.checked = true; }")
    submit = org.locator("form button[type=submit]").last
    smooth_to(org, submit)
    tap(org, submit)
    org.wait_for_url("**/org")
    point(
        org, org.get_by_role("link", name="Edit").first
    )  # the new opening is editable

    # 4. Riley signs up with an email address and opens the emailed link
    beat("register")
    hold(0.6)
    before = email_count()
    type_in(vol, vol.get_by_label("Email"), "riley@example.org", 40)
    tap(vol, vol.get_by_role("button", name="Email me a link"))
    link = link_after(before, "r***@e", "/login/verify")
    hold(1.2)  # the "check your email" page
    vol.goto(link)
    hold(0.5)
    tap(vol, vol.get_by_role("button", name="Sign in"))
    vol.wait_for_url("**/onboarding")

    # 5. onboarding
    beat("onboard")
    hold(0.4)
    type_in(vol, vol.locator("input[name=first_name]"), "Riley", 80)
    type_in(vol, vol.get_by_label("Neighborhood or ZIP"), "90026", 90)
    for slug in ("environment-parks", "food-insecurity"):
        loc = vol.locator(f"label:has(input[name='cause_{slug}'][value=love])")
        smooth_to(vol, loc)
        tap(vol, loc)
    consent = vol.locator("input[name=consent]")
    smooth_to(vol, consent)
    tap(vol, consent)
    tap(vol, vol.get_by_role("button", name="Start swiping"))
    vol.wait_for_url("**/deck")

    # 6. free times
    beat("times")
    hold(0.4)
    tap(vol, vol.get_by_role("link", name="Me").last)
    vol.wait_for_url("**/profile")
    tap(vol, vol.get_by_role("link", name="Preferences").first)
    vol.wait_for_url("**/me/preferences")
    smooth_to(vol, vol.locator("input[name=availability]").first)
    for slot in ("sat_morning", "sun_morning", "wed_evening"):
        box = vol.locator(f"input[name=availability][value={slot}]")
        label = vol.locator(f"label:has(input[name=availability][value={slot}])")
        target = label if label.count() else box
        point(vol, target)
        target.click(force=True)
        hold(0.3)
    tap(vol, vol.get_by_role("button", name="Save", exact=True))
    vol.wait_for_url("**saved=1**")

    # 7. Riley needs hours confirmed (one checkbox); the deck then shows only nonprofits
    # that do
    beat("prefer")
    tap(vol, vol.get_by_role("link", name="Me").last)
    vol.wait_for_url("**/profile")
    tap(vol, vol.get_by_role("link", name="Preferences").first)
    vol.wait_for_url("**/me/preferences")
    need = vol.locator("label:has(input[name=verified_hours])")
    smooth_to(vol, need)
    hold(0.6)
    tap(vol, need)
    if not need.locator("input").is_checked():
        raise RuntimeError("the hours checkbox didn't tick")
    # a certificate carries a full name, so ticking asks for the last name
    type_in(vol, vol.locator("input[name=last_name]"), "Rivera", 80)
    hold(1.2)
    tap(vol, vol.get_by_role("button", name="Save", exact=True))
    vol.wait_for_url("**saved=1**")
    # on to the deck, so the next beat opens on the cards that are left
    tap(vol, vol.get_by_role("link", name="Openings").last)
    vol.wait_for_url("**/deck**")
    hold(0.6)

    # 8. the deck: Jordan's opening, with its reasons; like it
    beat("like")
    hold(0.6)
    for _ in range(12):
        card = vol.locator("[data-swipe-card]").first
        if "Silver Lake Garden Friends" in card.inner_text():
            break
        tap(vol, vol.get_by_role("button", name="Pass").first)
        hold(1.0)
    else:
        raise RuntimeError("Jordan's opening never came up in Riley's deck")
    card.get_by_text("Confirms your hours").wait_for()
    card.get_by_text("You're free Sat mornings").wait_for()  # the reason chips
    mark("deck")
    hold(5.0)  # the reasons are read out; the heart is tapped as the line says so
    tap(vol, vol.get_by_role("button", name="Like").first)
    mark("liked")
    # a first like asks two optional questions: skip them, back to the deck
    vol.wait_for_url("**/onboarding/more**", timeout=8000)
    hold(1.5)  # "Liked! When Silver Lake Garden Friends says yes, it's a match."
    tap(vol, vol.get_by_role("button", name="Skip"))
    vol.wait_for_url("**/deck**")
    hold(0.6)
    vol.reload()  # the deck drops the liked notice, so the takeover stands alone
    hold(0.4)

    # 9. Jordan's inbox
    beat("inbox")
    org.reload()
    hold(0.8)
    # the home's "Needs you" strip says a volunteer is waiting; it leads to the inbox
    tap(org, org.get_by_role("link", name=re.compile(r"1 volunteer waiting")))
    org.wait_for_url("**/org/inbox")
    row = (
        org.locator("div")
        .filter(has=org.get_by_text("Riley", exact=True))
        .filter(has=org.get_by_role("button", name="Accept"))
        .last
    )
    point(org, row.get_by_text("Riley", exact=True))

    # 10. accept, say hi; Riley's phone sits on the deck, which asks /deck/news every 10 s
    # (the fetch that brings the takeover, with no tap). The tab-visible trigger is fired
    # once, so the takeover lands while the narration says so, not up to 10 s later.
    beat("accept")
    tap(org, row.get_by_role("button", name="Accept"))
    mark("accepted")
    org.wait_for_url("**notice=accepted**")
    hold(0.8)
    vol.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    tap(org, org.get_by_role("link", name="Say hi").first)
    org.wait_for_url("**/org/chat/**")
    type_in(
        org,
        org.locator("input[name=msg]"),
        "Hi Riley! Thanks for signing up. Bring gloves if you have them.",
        30,
    )
    tap(org, org.get_by_role("button", name="Send"))
    takeover = vol.locator("dialog.cm-moment[open]")
    takeover.wait_for(timeout=15000)  # no tap on Riley's side: the poll drew it
    mark("takeover")
    hold(1.2)

    # 11. Riley: taps Say hi on the takeover, reads Jordan's message, replies
    beat("reply")
    hold(1.2)
    tap(vol, takeover.get_by_role("link", name="Say hi").first)
    vol.wait_for_url("**/chat/**")
    hold(1.0)
    type_in(vol, vol.locator("input[name=msg]"), "Great, see you then!", 55)
    tap(vol, vol.get_by_role("button", name="Send"))

    # 12. the reply lands; the dashboard flags it
    beat("answer")
    org.get_by_text("see you then").wait_for()
    hold(1.2)
    tap(org, org.get_by_role("link", name="Openings").first)
    org.wait_for_url("**/org")
    answer = org.get_by_role("link", name="1 message to answer")
    point(org, answer)
    hold(0.6)
    answer.click()
    org.wait_for_url("**/org/inbox")

    # 13. the shift is on the schedule; after it happens Jordan marks it attended, the
    # hours already filled in
    beat("attend")
    tap(org, org.get_by_role("link", name="Shifts").first)
    org.wait_for_url("**/org/shifts")
    hold(0.8)
    point(org, org.get_by_text("Riley").first)
    hold(1.0)
    days_pass()
    org.reload()
    hold(0.8)
    mark("passed")
    hours = org.locator("form select[name=minutes]").first
    point(org, hours)
    hold(1.2)  # the select reads "3 hours": the shift's own length
    if org.locator("form select[name=minutes] option[selected]").first.inner_text() != (
        f"{SHIFT_HOURS} hours"
    ):
        raise RuntimeError("the hours select isn't preset to the shift's length")
    tap(org, org.get_by_role("button", name="Attended").first)
    org.get_by_text(f"{SHIFT_HOURS} hours confirmed").wait_for()
    hold(0.6)
    # off camera, on a page of its own: a certificate carries the full name, so Riley's
    # last name is added now (the recorded phone screen is untouched)
    side = vol.context.new_page()  # its own recording is never composed
    watch("riley (side page)", side)
    side.goto("/me/profile")
    side.get_by_label("Last name (optional)").fill("Chen")
    side.get_by_role("button", name="Save profile").click()
    side.wait_for_url("**notice=details**")
    side.close()

    # 14. Riley's hours, at the foot of Shifts and hours
    beat("hours")
    hold(0.4)
    tap(vol, vol.get_by_role("link", name="Me").last)
    vol.wait_for_url("**/profile")
    hold(0.4)
    tap(vol, vol.get_by_role("link", name="Shifts and hours").first)
    vol.wait_for_url("**/history")
    vol.get_by_text("Confirmed by").first.wait_for()
    hold(0.6)
    smooth_to(vol, vol.get_by_text("Confirmed by").first)
    hold(1.0)

    # 15. a certificate for Silver Lake Garden Friends: every confirmed shift, the total,
    # a signature code
    beat("certificate")
    certificates = vol.get_by_role("heading", name="Certificates")
    smooth_to(vol, certificates)
    period = vol.locator("select[name=period]").first
    smooth_to(vol, period)
    period.select_option("all")
    hold(0.6)
    mark("cert")
    tap(vol, vol.get_by_role("button", name="Get a certificate").first)
    vol.wait_for_url("**/hours/certificate/**")
    vol.get_by_text("Volunteer hours certificate").wait_for()
    if PUBLIC not in link_text(vol):
        raise RuntimeError("the certificate page doesn't show the public address")
    hold(1.0)
    smooth_to(vol, vol.get_by_text("Signature code:"))
    hold(0.8)
    link = vol.get_by_text("/check/").first
    check_path = urlsplit(link.inner_text().strip()).path  # the real link's path
    smooth_to(vol, link)
    mark("link")
    hold(1.5)

    # 16. anyone with the link: a fresh browser, signed out, on the laptop side
    beat("check")
    gst.goto(check_path)
    gst.get_by_role("heading", name="Genuine certificate").wait_for()
    hold(1.0)
    point(gst, gst.get_by_text("Total hours"))
    hold(2.5)
    point(gst, gst.get_by_text("Signature code"))
    hold(1.0)

    beat("outro")  # waits for the last line; the outro itself is a card
    timeline.append({"id": "end", "t": round(time.monotonic() - t0, 2)})


def main():
    global t0
    with sync_playwright() as pw:
        browser = pw.chromium.launch()

        def ctx(**kw):
            c = browser.new_context(base_url=BASE, **kw)
            c.add_init_script(CURSOR)
            c.add_init_script(PUBLIC_TEXT)
            return c

        phone_ctx = ctx(
            **pw.devices["iPhone 13"],
            record_video_dir=str(OUT / "raw-phone"),
            record_video_size={"width": 390, "height": 664},
        )
        laptop = {
            "viewport": {"width": 1280, "height": 800},
            "record_video_size": {"width": 1280, "height": 800},
        }
        jordan_ctx = ctx(record_video_dir=str(OUT / "raw-jordan"), **laptop)
        admin_ctx = ctx(record_video_dir=str(OUT / "raw-admin"), **laptop)
        # a fresh browser, never signed in: it opens a certificate's check link
        guest_ctx = ctx(record_video_dir=str(OUT / "raw-guest"), **laptop)
        vol = phone_ctx.new_page()
        t0 = time.monotonic()
        org = jordan_ctx.new_page()
        off_jordan = time.monotonic() - t0
        adm = admin_ctx.new_page()
        off_admin = time.monotonic() - t0
        gst = guest_ctx.new_page()
        off_guest = time.monotonic() - t0
        for name, page in (
            ("riley", vol),
            ("jordan", org),
            ("admin", adm),
            ("guest", gst),
        ):
            watch(name, page)

        failure = None
        try:
            story(vol, org, adm, gst)
        except Exception as e:  # noqa: BLE001  keep the recordings and a still of each page to look at
            failure = e
            for name, page in (
                ("riley", vol),
                ("jordan", org),
                ("admin", adm),
                ("guest", gst),
            ):
                page.screenshot(path=str(OUT / f"failed-{name}.png"))
        paths = {
            "phone": vol.video.path(),
            "jordan": org.video.path(),
            "admin": adm.video.path(),
            "guest": gst.video.path(),
        }
        for c in (phone_ctx, jordan_ctx, admin_ctx, guest_ctx):
            c.close()
        browser.close()

    for name, p in paths.items():
        Path(p).rename(OUT / f"{name}.webm")
    (OUT / "timeline.json").write_text(
        json.dumps(
            {
                "offsets": {
                    "phone": 0.0,
                    "jordan": round(off_jordan, 3),
                    "admin": round(off_admin, 3),
                    "guest": round(off_guest, 3),
                },
                "beats": timeline,
                "marks": marks,
            },
            indent=1,
        )
    )
    log = LOG.read_text()
    server = [
        line
        for line in log.splitlines()
        if "Traceback" in line or re.search(r"\b(ERROR|CRITICAL)\b", line)
    ]
    problems.extend(f"server: {line}" for line in server)
    (OUT / "problems.txt").write_text("\n".join(problems))
    if failure:
        print(f"RECORDING FAILED: {failure!r}; see {OUT}/failed-*.png", file=sys.stderr)
    if problems:
        print("PROBLEMS DURING THE RECORDING:", *problems, sep="\n  ", file=sys.stderr)
    if failure or problems:
        sys.exit(1)
    print(json.dumps(timeline))


main()
