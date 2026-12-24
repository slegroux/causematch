"""The admin tour: Ada, who runs Causematch, on a laptop."""

import time

from tours import ADA, PAT, Tour

tour = Tour()
beat, off = tour.beat, tour.off

tour.card(
    "title",
    "Welcome",
    [
        ("The admin's tour", 60, "ink"),
        ("Who gets in, what goes wrong, and how the pilot is doing.", 30, "muted"),
        ("Recorded in the real app, with invented people and nonprofits", 22, "muted"),
    ],
    "Welcome to Causematch. This is the admin's tour, for the people who run it. An admin "
    "decides which nonprofits get in, handles reports, and follows how the pilot is doing. "
    "The people and nonprofits you'll see are invented.",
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
    "Signing in",
    "admin",
    "Admins sign in on the nonprofit page, with an emailed link.",
    "Admins use the same sign-in page as nonprofits. Ada types an email address, and opens "
    "the link we send. For most people that's all.",
)
def signin(t):
    p = t.admin
    t.line(2)
    t.type_in(p, p.get_by_label("Email"), ADA, 35)
    ask = p.get_by_role("button", name="Email me a link")
    t.emailed(ADA, lambda: t.tap(p, ask), p)
    t.tap(p, p.get_by_role("button", name="Sign in"))
    p.wait_for_url("**/admin/second-step")


@beat(
    "Signing in",
    "admin",
    "A second step for admins: a code from a phone app.",
    "Admins can see more than anyone else, so they have a second step: a code from an "
    "authenticator app on their phone. The first time, Ada scans this square with the app, and "
    "types the six digits it shows. After that, it's just the six digits.",
)
def second(t):
    from app import totp

    p = t.admin
    t.point(p, p.locator("img[alt^='QR code']"))
    t.line(2)
    t.hold(3)
    key = p.locator("code").inner_text().replace(" ", "")
    code = totp.code_at(key, int(time.time()) // totp.STEP)
    t.type_in(p, p.get_by_label("Code"), code, 120)
    t.tap(p, p.get_by_role("button", name="Turn it on"))
    p.get_by_role("link", name="I've saved them").wait_for()


@beat(
    "Signing in",
    "admin",
    "Recovery codes, for the day the phone is lost.",
    "Then come recovery codes, shown only once. Each one gets Ada in a single time if the "
    "phone is lost, so they belong in a password manager or a safe place.",
)
def recovery(t):
    p = t.admin
    t.hold(1)
    t.point(p, p.locator("code").first)
    t.line(2)
    t.hold(4)
    t.tap(p, p.get_by_role("link", name="I've saved them"))
    p.wait_for_url("**/admin")


@beat(
    "The admin home",
    "admin",
    "Five places, one line each.",
    "The admin home has a line for each job: the pilot's numbers, reports, nonprofits, "
    "requests to join, and who the admins are. The same pages are in the tabs at the top.",
)
def home(t):
    p = t.admin
    for name in ("Pilot metrics", "Reports", "Organizations", "Claims", "Admins"):
        t.point(p, p.get_by_text(name, exact=True).last)
        t.hold(0.9)


@beat(
    "Letting nonprofits in",
    "admin",
    "Claims: each request to join, waiting for a person.",
    "The most common job is here, under Claims. A claim is someone asking to manage a "
    "nonprofit. The card shows the nonprofit, its tax ID, the person, and their email "
    "address.",
)
def claims(t):
    p = t.admin
    t.tap(p, p.get_by_role("link", name="Claims").first)
    p.wait_for_url("**/admin/claims")
    t.line(3)
    t.point(p, p.get_by_text("Silver Lake Garden Friends").first)
    t.hold(1.2)
    t.point(p, p.get_by_text("Dana Cole").first)


@beat(
    "Letting nonprofits in",
    "admin",
    "Before a yes: does this person really work there?",
    "Before saying yes, take a minute to check that the person really works there. Does the "
    "email address match the nonprofit's website? If in doubt, call the number on their site. "
    "The app warns you when something looks off, for example, when the name they typed "
    "isn't the one in the tax records.",
)
def check(t):
    p = t.admin
    t.line(2)
    t.point(p, p.get_by_text("dana@silverlake.example").first)
    t.line(4)
    t.point(p, p.get_by_text("Silver Lake Garden Friends").first)


@beat(
    "Letting nonprofits in",
    "admin",
    "Approve: they're in, and an email tells them.",
    "Approve does everything in one tap. The nonprofit is verified, Dana can sign in and "
    "post, and an email tells them so. Decline also sends an email. Until a nonprofit is "
    "verified, volunteers never see its openings.",
)
def approve(t):
    p = t.admin
    t.hold(0.8)
    t.tap(p, p.get_by_role("button", name="Approve").first)
    p.get_by_text("Approved").first.wait_for()


@beat(
    "Letting nonprofits in",
    "admin",
    "Organizations: every nonprofit, verified or not.",
    "Organizations lists every nonprofit, and whether it's verified. Look up checks a tax ID "
    "against public records, for a nonprofit that was added without a claim.",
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
    "Reports: who said what about whom.",
    "Reports come from volunteers and from nonprofits. Each says who reported whom, the "
    "reason, and what they wrote.",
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
    "Dismiss, remove a photo, or suspend.",
    "Then Ada decides. Dismiss, if there's nothing to do. Remove photo, if that's the only "
    "problem. Or suspend the person, which stops them from using Causematch. When the report "
    "is about a nonprofit, the choice is to deactivate it. This one is harmless, so: "
    "dismiss.",
)
def decide(t):
    p = t.admin
    t.line(2)
    t.point(p, p.get_by_role("button", name="Dismiss").first)
    t.line(3)
    t.point(p, p.get_by_role("button", name="Remove photo").first)
    t.line(4)
    t.point(p, p.get_by_role("button", name="Suspend user").first)
    t.line(6)
    t.hold(1.5)
    t.tap(p, p.get_by_role("button", name="Dismiss").first)


@beat(
    "When something goes wrong",
    "admin",
    "Blocks, and how to undo one made by mistake.",
    "Volunteers and nonprofits can block each other, on their own. If one of them asks, "
    "because it was a mistake, Ada can undo it here.",
)
def blocks(t):
    p = t.admin
    t.tap(p, p.get_by_role("link", name="Blocks").first)
    p.wait_for_url("**/admin/blocks")
    t.point(p, p.get_by_text("blocked").first)
    t.line(2)
    t.hold(1.8)
    t.tap(p, p.get_by_role("button", name="Unblock").first)


@beat(
    "How the pilot is doing",
    "admin",
    "Pilot metrics: totals and rates, never names.",
    "Metrics shows how the pilot is doing. How many volunteers there are, how often a like "
    "gets a yes, how fast nonprofits reply, how many first shifts really happen, and how many "
    "people come back. These are totals only, never names.",
)
def metrics(t):
    p = t.admin
    t.tap(p, p.get_by_role("link", name="Metrics").first)
    p.wait_for_url("**/admin/metrics")
    t.line(2)
    t.hold(1.2)
    for head in ("Accept rate", "Org replied < 48h", "First shift done"):
        t.show(p, p.get_by_text(head).first)
        t.hold(1.3)


@beat(
    "How the pilot is doing",
    "admin",
    "By cause, and by how people heard about us.",
    "Further down, the same numbers by cause, by how a nonprofit was introduced, and by how "
    "volunteers heard about us. With very few people, a rate reads, too few, instead of a "
    "number that would mislead. Everything downloads as a spreadsheet file.",
)
def groups(t):
    p = t.admin
    t.show(p, p.get_by_text("By cause").first)
    t.hold(1.5)
    t.show(p, p.get_by_text("By how the volunteer heard of us").first)
    t.line(3)
    t.show(p, p.get_by_role("link", name="Download CSV").first)


@beat(
    "Looking after admins",
    "admin",
    "Admins: reset a second step for a colleague.",
    "Last, the admins themselves. If a colleague loses both their phone and their recovery "
    "codes, another admin resets their second step here, after checking it's really them "
    "asking. That's why there should always be two admins.",
)
def admins(t):
    p = t.admin
    t.go(p, "/admin")
    t.tap(p, p.get_by_text("Admins", exact=True).last)
    p.wait_for_url("**/admin/admins")
    t.point(p, p.get_by_text(ADA).first)


tour.card(
    "limits",
    "Looking after admins",
    [
        ("What an admin doesn't do", 56, "ink"),
        ("Pick volunteers for a nonprofit", 32, "muted"),
        ("Confirm anyone's hours", 32, "muted"),
        ("Run or see background checks", 32, "muted"),
    ],
    "It helps to know what an admin doesn't do. Admins don't choose volunteers: nonprofits do. "
    "They don't confirm hours: only the nonprofit that was there can. And background checks "
    "stay between each nonprofit and its volunteers.",
)

tour.card(
    "outro",
    "In short",
    [
        ("Check who gets in. Answer reports. Watch the numbers.", 52, "ink"),
        ("The rest is up to the nonprofits.", 28, "muted"),
    ],
    "That's the admin's side: check who gets in, answer reports, and watch the numbers. "
    "Thanks for watching.",
)
