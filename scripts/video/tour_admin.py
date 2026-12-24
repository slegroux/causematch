"""The admin tour: Ada, who runs Causematch, on a laptop."""

import time

from tours import ADA, PAT, Tour

tour = Tour()
beat, off = tour.beat, tour.off


tour.card(
    "title",
    "The job",
    [
        ("Anyone can say they run a nonprofit.", 56, "ink", 1),
        ("Somebody has to check.", 56, "ink", 2),
        ("That's you.", 56, "brand", 3),
        ("The real app, with invented people and nonprofits", 22, "muted", 1),
    ],
    "Anyone can say they run a nonprofit. Somebody has to check. That's you, the admin.",
)


@off
def before(t):
    d, o, v = t.hidden_dana, t.hidden_pat, t.hidden_riley
    t.go(d, "/org/claim")
    d.locator("[name=ein]").fill("99-0000001")
    d.get_by_label("Nonprofit's name").fill("Silver Lake Garden Friends")
    d.get_by_label("Your name").fill("Dana Cole")
    d.get_by_label("Your email").fill("dana@silverlake.example")
    d.get_by_text("I'm authorized to represent this organization").click()
    d.get_by_role("button", name="Request access").click()
    d.get_by_text("What happens next").wait_for()
    # someone blocks someone: a block to undo
    t.volunteer(v, "Riley", "Rivera", "riley@example.org")
    t.like(v, t.opening("Sort and pack pantry boxes"))
    t.sign_in(o, PAT)
    t.accept(o, "Sort and pack pantry boxes", "Riley")
    t.go(v, "/matches")
    t.go(v, v.locator("a[href$='/block']").first.get_attribute("href"))
    v.get_by_role("button", name="Block").first.click()
    v.wait_for_load_state()
    t.go(t.admin, "/org/login")


@beat(
    "Two keys to get in",
    "admin",
    "Two keys: an emailed link, then a code from your phone.",
    "Admins see more than anyone, so they need two keys. First, a link by email. Second, "
    "six digits from an app on Ada's phone.",
)
def signin(t):
    from app import totp

    p = t.admin
    t.fill_in(p, p.get_by_label("Email"), ADA)
    ask = p.get_by_role("button", name="Email me a link")
    t.emailed(ADA, lambda: t.tap(p, ask), p)
    t.tap(p, p.get_by_role("button", name="Sign in"))
    p.wait_for_url("**/admin/second-step")
    t.line(3)
    t.point(p, p.locator("img[alt^='QR code']"))
    t.hold(1)
    key = p.locator("code").inner_text().replace(" ", "")
    code = totp.code_at(key, int(time.time()) // totp.STEP)
    t.type_in(p, p.get_by_label("Code"), code, 120)
    t.tap(p, p.get_by_role("button", name="Turn it on"))
    p.get_by_role("link", name="I've saved them").wait_for()


@beat(
    "Two keys to get in",
    "admin",
    "Recovery codes: shown once. Save them now.",
    "Then recovery codes, shown once. Save them now, and a lost phone is only a lost "
    "phone.",
)
def recovery(t):
    p = t.admin
    t.point(p, p.locator("code").first)
    t.line(2)
    t.hold(2.5)
    t.tap(p, p.get_by_role("link", name="I've saved them"))
    p.wait_for_url("**/admin")


@beat(
    "Who gets in",
    "admin",
    "The main job: requests from nonprofits.",
    "Here's the main job. Dana says: I run Silver Lake Garden Friends. Is that true?",
)
def claims(t):
    p = t.admin
    t.tap(p, p.get_by_role("link", name="Claims").first)
    p.wait_for_url("**/admin/claims")
    t.line(2)
    t.point(p, p.get_by_text("Dana Cole").first)


@beat(
    "Who gets in",
    "admin",
    "Take a minute: does this person really work there?",
    "Play detective for a minute. Does the email match the nonprofit's website? Not sure? "
    "Call the number on their site. If the name isn't the one in the tax records, the app "
    "warns you.",
)
def check(t):
    p = t.admin
    t.line(2)
    t.point(p, p.get_by_text("dana@silverlake.example").first)
    t.line(5)
    t.point(p, p.get_by_text("Silver Lake Garden Friends").first)


@beat(
    "Who gets in",
    "admin",
    "Approve: they're in, and an email tells them.",
    "It checks out. Approve! Dana can post, and an email says so. Until that click, "
    "volunteers never see a thing.",
)
def approve(t):
    p = t.admin
    t.line(2)
    t.tap(p, p.get_by_role("button", name="Approve").first)
    p.get_by_text("Approved").first.wait_for()


@beat(
    "Who gets in",
    "admin",
    "Every nonprofit, verified or not.",
    "Every nonprofit is on one list, verified or not. Look up checks a tax ID against "
    "public records.",
)
def orgs(t):
    p = t.admin
    t.tap(p, p.get_by_role("link", name="Orgs").first)
    p.wait_for_url("**/admin/orgs")
    t.line(2)
    t.point(p, p.get_by_role("button", name="Look up").first)


@beat(
    "When something goes wrong",
    "admin",
    "Reports: who, about whom, and why.",
    "Now and then, someone reports someone. You see who, about whom, and what they wrote.",
)
def reports(t):
    p = t.admin
    t.tap(p, p.get_by_role("link", name="Reports").first)
    p.wait_for_url("**/admin/reports")
    t.line(2)
    t.point(p, p.get_by_text("reported").first)


@beat(
    "When something goes wrong",
    "admin",
    "Your call: dismiss, remove a photo, or suspend.",
    "Your call. Remove a photo. Suspend the person. Or, like this one, a false alarm: "
    "dismiss it.",
)
def decide(t):
    p = t.admin
    t.line(2)
    t.point(p, p.get_by_role("button", name="Remove photo").first)
    t.line(3)
    t.point(p, p.get_by_role("button", name="Suspend user").first)
    t.line(4)
    t.hold(1.8)
    t.tap(p, p.get_by_role("button", name="Dismiss").first)


@beat(
    "When something goes wrong",
    "admin",
    "A block made by mistake? Undo it.",
    "People can also block each other. Made by mistake? Undo it here.",
)
def blocks(t):
    p = t.admin
    t.tap(p, p.get_by_role("link", name="Blocks").first)
    p.wait_for_url("**/admin/blocks")
    t.point(p, p.get_by_text("blocked").first)
    t.line(3)
    t.tap(p, p.get_by_role("button", name="Unblock").first)


@beat(
    "Is it working?",
    "admin",
    "Is it working? Totals, never names.",
    "So, is it working? How often does a like get a yes? How fast do nonprofits answer? "
    "How many first shifts really happen? Totals only, never names.",
)
def metrics(t):
    p = t.admin
    t.tap(p, p.get_by_role("link", name="Metrics").first)
    p.wait_for_url("**/admin/metrics")
    for n, head in (
        (2, "Accept rate"),
        (3, "Org replied < 48h"),
        (4, "First shift done"),
    ):
        t.line(n)
        t.show(p, p.get_by_text(head).first)


@beat(
    "Is it working?",
    "admin",
    "By cause, and as a spreadsheet.",
    "The same numbers, cause by cause. With only a few people it says, too few, instead "
    "of guessing. And it all downloads as a spreadsheet.",
)
def groups(t):
    p = t.admin
    t.show(p, p.get_by_text("By cause").first)
    t.line(2)
    t.show(p, p.get_by_text("By how the volunteer heard of us").first)
    t.line(3)
    t.show(p, p.get_by_role("link", name="Download CSV").first)


@beat(
    "Never alone",
    "admin",
    "Always two admins.",
    "One last rule: always have two admins. If one loses the phone and the codes, the "
    "other lets them back in.",
)
def admins(t):
    p = t.admin
    t.go(p, "/admin")
    t.tap(p, p.get_by_text("Admins", exact=True).last)
    p.wait_for_url("**/admin/admins")
    t.point(p, p.get_by_text(ADA).first)


tour.card(
    "limits",
    "Never alone",
    [
        ("Not your job:", 40, "muted", 1),
        ("Picking volunteers", 50, "ink", 2),
        ("Confirming hours", 50, "ink", 3),
        ("Background checks", 50, "ink", 4),
    ],
    "And here's what you can skip. Picking volunteers. Confirming hours. Background "
    "checks. The nonprofits do all three.",
)


tour.card(
    "outro",
    "In short",
    [
        ("Guard the door.", 56, "ink", 1),
        ("Answer reports.", 56, "ink", 2),
        ("Watch the numbers.", 56, "brand", 3),
    ],
    "Guard the door. Answer reports. Watch the numbers. That's the job.",
)
