"""The nonprofit tour: Dana joins with a new nonprofit, then Pat, whose nonprofit is
already busy, goes from an empty Saturday to confirmed hours on a laptop."""

from tours import ADA, PAT, Tour, day

tour = Tour()
beat, off = tour.beat, tour.off
PANTRY = "Sort and pack pantry boxes"
NEW = "Pack weekend grocery bags"


tour.card(
    "title",
    "The problem",
    [
        ("Saturday needs five volunteers.", 56, "ink", 1),
        ("You have two maybes.", 56, "ink", 2),
        ("Let's fix that.", 56, "brand", 3),
        ("The real app, with invented people and nonprofits", 22, "muted", 1),
    ],
    "Saturday needs five volunteers. You have two maybes, and a group chat that's gone "
    "quiet. Let's fix that.",
)


@off
def door(t):
    t.go(t.org, "/")


@beat(
    "Joining",
    "org",
    "Ask for access: your nonprofit, its tax ID, your email.",
    "This is Dana, who runs a community garden. Dana takes the nonprofit door and asks "
    "for access: the garden's name, its tax ID, a work email.",
)
def claim(t):
    p = t.org
    t.hold(1.2)
    t.tap(p, p.get_by_role("link", name="I'm with a nonprofit").first)
    t.tap(p, p.get_by_role("link", name="Add your nonprofit"))
    p.wait_for_url("**/org/claim")
    t.type_in(p, p.get_by_label("EIN (its nine-digit tax number)"), "99-0000001", 40)
    t.fill_in(p, p.get_by_label("Nonprofit's name"), "Silver Lake Garden Friends")
    t.fill_in(p, p.get_by_label("Your name"), "Dana Cole")
    t.fill_in(p, p.get_by_label("Your email"), "dana@silverlake.example")
    t.tap(p, p.get_by_text("I'm authorized to represent this organization"))


@beat(
    "Joining",
    "org",
    "A real person checks every request.",
    "A real person checks every request, so nobody can pose as your nonprofit. And "
    "there's nothing to pay.",
)
def request(t):
    p = t.org
    t.tap(p, p.get_by_role("button", name="Request access"))
    p.get_by_text("What happens next").wait_for()
    t.hold(0.8)
    t.point(p, p.get_by_text("What happens next"))


@off
def approved(t):
    a = t.hidden_ada
    t.sign_in(a, ADA)
    enroll(t, a)
    t.go(a, "/admin/claims")
    a.get_by_role("button", name="Approve").first.click()
    a.get_by_text("Approved").first.wait_for()
    t.go(t.org, "/org/login")


def enroll(t, a):
    """The admin's second step, off camera."""
    import time

    from app import totp

    a.wait_for_url("**/admin/second-step")
    key = a.locator("code").inner_text().replace(" ", "")
    a.get_by_label("Code").fill(totp.code_at(key, int(time.time()) // totp.STEP))
    a.get_by_role("button", name="Turn it on").click()
    a.get_by_role("link", name="I've saved them").click()


@beat(
    "Joining",
    "org",
    "Approved? Sign in with an emailed link. No password.",
    "Approved! Dana opens an emailed link, no password, and lands on an empty page. One "
    "button to press. But empty is boring, so let's visit Pat, at a busy food pantry.",
)
def signin(t):
    p = t.org
    mail = "dana@silverlake.example"
    t.fill_in(p, p.get_by_label("Email"), mail)
    ask = p.get_by_role("button", name="Email me a link")
    t.emailed(mail, lambda: t.tap(p, ask), p)
    t.tap(p, p.get_by_role("button", name="Sign in"))
    p.wait_for_url("**/org")
    t.line(3)
    t.point(p, p.get_by_role("link", name="Post an opening").first)


@off
def to_pat(t):
    p = t.org
    p.context.clear_cookies()
    t.sign_in(p, PAT)
    p.wait_for_url("**/org")


@beat(
    "Your page",
    "org",
    "What needs an answer comes first.",
    "Pat's page starts with what can't wait. Three volunteers want to help. Below, every "
    "opening, and how many spots are filled.",
)
def home(t):
    p = t.org
    t.line(2)
    t.point(p, p.get_by_text("3 volunteers waiting").first)
    t.line(3)
    t.point(p, p.get_by_text("spots filled").first)


@beat(
    "Your page",
    "org",
    "Your logo, a photo, a few words: on every card.",
    "First impressions count. A logo, a photo, a few words: they go on every card "
    "volunteers see.",
)
def organization(t):
    p = t.org
    t.tap(p, p.get_by_role("link", name="Organization").first)
    p.wait_for_url("**/org/organization")
    t.line(2)
    t.point(p, p.get_by_text("Add a logo").first)
    about = p.locator("[name=about]")
    t.hold(1)
    t.show(p, about)
    about.fill("We pack and hand out fresh groceries to neighbors, every week.")


@beat(
    "Your page",
    "org",
    "One box brings more volunteers: “We can confirm volunteer hours.”",
    "And this little box brings people in. Plenty of volunteers need proof of their "
    "hours, for school or a job. They only see nonprofits that tick it. Know that your "
    "hours can be used for CalFresh or Medi-Cal? Say so here: every card shows it, and "
    "volunteers can filter for it.",
)
def confirms(t):
    p = t.org
    t.show(p, p.get_by_text("We can confirm volunteer hours").first)
    t.line(4)
    t.show(p, p.get_by_text("Volunteers can use our hours for").first)
    t.line(5)
    form = p.locator("form", has=p.locator("[name=about]"))
    t.tap(p, form.get_by_role("button", name="Save details"))
    p.wait_for_url("**notice=saved**")


@beat(
    "Posting an opening",
    "org",
    "Say the job in plain words.",
    "Now, the ask. Say the job in plain words. People read this on a phone, in about "
    "three seconds.",
)
def post_what(t):
    p = t.org
    t.go(p, "/org/openings/new")
    t.line(2)
    t.type_in(p, p.locator("[name=title]"), NEW, 35)
    t.fill_in(
        p,
        p.locator("[name=about]"),
        "Fill grocery bags with our crew, then load them for delivery.",
    )
    p.locator("select[name=cause]").select_option("food-insecurity")


@beat(
    "Posting an opening",
    "org",
    "Where, when, how many. Every week? Say so once.",
    "Where. When. How long. Every week? Say so once. Then how many people, and what they "
    "should know, like closed-toe shoes.",
)
def post_when(t):
    p = t.org
    t.fill_in(p, p.locator("[name=zip]"), "90034")
    p.locator("[name=zip]").press("Tab")
    t.line(2)
    t.show(p, p.locator("[name=starts_at]"))
    p.locator("[name=starts_at]").fill(day(6, 10))
    p.locator("select[name=duration_minutes]").select_option("180")
    t.line(4)
    t.point(p, p.locator("select[name=recurrence]"))
    p.locator("select[name=recurrence]").select_option("weekly")
    t.line(6)
    t.show(p, p.locator("[name=slots]"))
    p.locator("[name=slots]").fill("5")
    p.locator("select[name=orientation_required]").select_option("no")
    t.fill_in(
        p,
        p.locator("[name=notes]"),
        "Closed-toe shoes, please. Free parking behind us.",
    )


@beat(
    "Posting an opening",
    "org",
    "Your choice: let a like book the shift at once.",
    "Short of time? Tick, book volunteers automatically, and a like becomes a booked "
    "shift, until your spots are full. Pat likes to choose, so it stays off.",
)
def post_auto(t):
    p = t.org
    box = p.get_by_text("Book volunteers automatically").first
    t.show(p, box)
    t.line(2)
    t.tap(p, box)
    t.line(3)
    t.tap(p, box)


@beat(
    "Posting an opening",
    "org",
    "Need a background check? Use your own, with your own link.",
    "Need a background check first? Tick the box, pick the kind, and add your own link. "
    "You run it, your way, with the provider you already use. Causematch never sees the "
    "result.",
)
def post_screening(t):
    p = t.org
    box = p.get_by_text("Volunteers must clear our screening").first
    t.show(p, box)
    t.line(2)
    t.tap(p, box)
    kind = p.locator("[name=screening_kind][value=background_check]")
    t.hold(0.6)
    kind.evaluate("e => e.click()")
    t.hold(0.8)
    t.fill_in(p, p.locator("[name=screening_url]"), "https://example.org/start")
    t.line(3)
    t.fill_in(
        p,
        p.locator("[name=screening_note]"),
        "We pay for it. It takes two or three days.",
    )


@beat(
    "Posting an opening",
    "org",
    "Choose who can come. Post it, and it's live.",
    "Who can come? Adults, or high school students too, with a parent's yes. Post. And it's "
    "live, exactly as volunteers will see it.",
)
def post_rule(t):
    p = t.org
    t.show(p, p.locator("select[name=min_age]"))
    t.line(2)
    t.hold(1)
    p.locator("[name=adult_only_ok]").check()
    t.line(3)
    t.tap(p, p.get_by_role("button", name="Post opening"))
    p.wait_for_url("**posted=**")
    t.kept["new"] = p.url.split("posted=")[1].split("&")[0]
    t.hold(0.5)
    t.point(p, p.get_by_text(NEW).first)


@beat(
    "Posting an opening",
    "org",
    "Plans change. Edit it, and the people coming are told.",
    "Plans change, so you can edit it any time, and the people you accepted are told in "
    "the chat. The date locks once somebody has liked it. They said yes to that day.",
)
def edit(t):
    p = t.org
    t.go(p, f"/org/openings/{t.opening(PANTRY)}/edit")
    t.hold(1.5)
    t.point(p, p.get_by_text("are told in their chat").first)
    t.line(2)
    t.show(p, p.get_by_text("It can't change once volunteers have liked").nth(1))


@off
def riley_likes(t):
    v = t.hidden_riley
    t.volunteer(v, "Riley", "Rivera", "riley@example.org")
    t.like(v, t.kept["new"])
    t.go(v, "/matches")
    v.get_by_text(NEW).first.wait_for()
    t.go(t.org, "/org/inbox")


@beat(
    "Choosing who comes",
    "org",
    "The inbox: people who want to come.",
    "Now the good part: people. Which shift they want, whether they're usually free then, "
    "and whatever they chose to share.",
)
def inbox(t):
    p = t.org
    t.line(2)
    card = t.waiting(p, "Jordan R.")
    t.show(p, card.get_by_text("Interested in").first)
    t.hold(2)
    t.point(p, card.get_by_text("Interests").first)


@beat(
    "Choosing who comes",
    "org",
    "Accept: shift booked, chat open.",
    "Accept. Shift booked, chat open, volunteer told. One click.",
)
def accept(t):
    p = t.org
    t.tap(p, t.waiting(p, "Jordan R.").get_by_role("button", name="Accept"))
    p.wait_for_url("**accepted**")


@beat(
    "Choosing who comes",
    "org",
    "Wrong click? You have two minutes to undo.",
    "Oops, wrong button? A decline waits two minutes before anyone hears about it. Undo, "
    "and it never happened.",
)
def decline(t):
    p = t.org
    card = t.waiting(p, "Priya")
    t.tap(p, card.get_by_role("button", name="Decline"))
    p.get_by_text("hasn't been told yet").first.wait_for()
    t.line(3)
    t.tap(p, p.get_by_role("button", name="Undo").first)
    t.waiting(p, "Priya").wait_for()


@beat(
    "Choosing who comes",
    "org",
    "With a background check: accept first, book later.",
    "Riley picked the opening with the background check. So accept, and Riley gets your "
    "link, but no shift yet.",
)
def screening_wait(t):
    p = t.org
    t.point(p, t.waiting(p, "Riley", NEW).get_by_text("Riley").first)
    t.line(2)
    t.tap(p, t.waiting(p, "Riley", NEW).get_by_role("button", name="Accept"))
    p.wait_for_url("**accepted**")
    t.show(p, p.get_by_text("Screening pending").first)


@beat(
    "Choosing who comes",
    "org",
    "Check finished? Confirm, and the shift is booked.",
    "Check finished? Confirm it, and the shift is booked. You'll never be asked again for "
    "Riley.",
)
def screening_done(t):
    p = t.org
    t.tap(p, p.get_by_role("link", name="Confirm screening").first)
    t.line(2)
    t.tap(p, p.get_by_role("button", name="Confirm", exact=True))
    p.wait_for_url("**notice=screened**")


@beat(
    "Before the day",
    "org",
    "A chat with each volunteer, live.",
    "See you there, coffee's on us. Messages arrive live, and volunteers get an email if "
    "they're away.",
)
def chat(t):
    p = t.org
    t.go(p, "/org/inbox")
    row = p.locator("div", has_text="Sam Lee").filter(
        has=p.get_by_role("link", name="Chat")
    )
    t.tap(p, row.last.get_by_role("link", name="Chat"))
    t.type_in(p, p.locator("input[name=msg]"), "See you there! Coffee's on us.", 40)
    t.tap(p, p.get_by_role("button", name="Send"))


@beat(
    "Before the day",
    "org",
    "Someone great? Schedule them again.",
    "Someone was great? Don't let them get away. Schedule another shift, straight from "
    "the inbox.",
)
def another(t):
    p = t.org
    t.go(p, "/org/inbox")
    row = p.locator("details", has=p.locator("a[href$='/shifts/new']"))
    t.show(p, row.last.locator("summary"))
    row.last.locator("summary").click()
    t.line(3)
    t.tap(p, row.last.get_by_role("link", name="Schedule another shift"))
    p.locator("[name=starts_at]").fill(day(9, 14))
    p.locator("[name=duration_minutes]").select_option("120")
    t.hold(0.8)
    t.tap(p, p.get_by_role("button", name="Schedule").first)


@beat(
    "Before the day",
    "org",
    "Two people cancel? Post a last-minute call.",
    "Friday, five p.m. Two people cancel. Don't panic: post a last-minute call. Say when, "
    "and how many. You can even let the first ones who say yes straight in.",
)
def call(t):
    p = t.org
    t.go(p, f"/org/openings/{t.opening(PANTRY)}/urgent")
    t.line(4)
    p.locator("[name=starts_at]").fill(day(1, 9))
    t.point(p, p.locator("[name=needed]"))
    p.locator("[name=needed]").fill("2")
    t.line(5)
    t.point(p, p.locator("[name=auto_accept]"))


@beat(
    "Before the day",
    "org",
    "It jumps to the front of the cards.",
    "It jumps to the front of the cards nearby. And volunteers nearby who "
    "asked for these get an email.",
)
def call_live(t):
    p = t.org
    t.tap(p, p.get_by_role("button", name="Post last-minute call"))
    p.wait_for_url("**/org")
    t.hold(1)
    t.show(p, p.get_by_role("button", name="Stop last-minute call").first)


@off
def riley_worked(t):
    shift = t.shift_of("Riley", NEW)
    v = t.hidden_riley
    t.go(v, f"/shifts/{shift}/confirm")
    v.get_by_role("button", name="Yes, I'll be there").click()
    t.days_pass(shift)
    t.go(v, "/history")
    v.locator("form[action$='/hours'] button").first.click()
    v.get_by_text("Hours sent").wait_for()
    t.go(t.org, "/org/shifts")


@beat(
    "Hours, in one tap",
    "org",
    "Did they come? Attended. Done.",
    "After the shift, one question: did they come? Attended. The hours are already filled "
    "in. That was the paperwork.",
)
def attended(t):
    p = t.org
    form = p.locator("form", has=p.get_by_role("button", name="No-show")).filter(
        has=p.locator("button.uk-btn-primary", has_text="Attended")
    )
    t.hold(1.2)
    t.show(p, form.first.locator("select[name=minutes]"))
    t.line(2)
    t.tap(p, form.first.get_by_role("button", name="Attended"))
    p.get_by_text("Marked this week").first.wait_for()


@beat(
    "Hours, in one tap",
    "org",
    "Or the volunteer sends the hours, and you confirm.",
    "Or the volunteer sends you the hours, and you just confirm. Only what you confirm "
    "ever counts. Slipped? You can correct it, once.",
)
def sent(t):
    p = t.org
    t.show(p, p.get_by_role("button", name="Confirm 3 hours").first)
    t.line(2)
    t.tap(p, p.get_by_role("button", name="Confirm 3 hours").first)
    t.line(3)
    fold = p.locator("details", has=p.locator("summary", has_text="Correct")).first
    t.show(p, fold.locator("summary"))
    fold.locator("summary").click()


@off
def riley_certificate(t):
    v = t.hidden_riley
    t.go(v, "/me/hours")
    v.locator("select[name=period]").first.select_option("all")
    v.get_by_role("button", name="Get a certificate").first.click()
    v.wait_for_url("**/hours/certificate/**")
    link = v.get_by_text("/check/").first.inner_text()
    t.go(t.guest, "/check/" + link.split("/check/")[1].split()[0])


@beat(
    "Hours, in one tap",
    "guest",
    "Your tap becomes a certificate anyone can check.",
    "And your tap becomes this: a certificate with your nonprofit's name, that a school "
    "or a county office can check. Someone may ask you to sign the printed page. CalFresh "
    "wants a signature, and so do many schools.",
)
def certificate(t):
    g = t.guest
    g.mouse.move(960, 450)
    t.hold(2.5)
    t.point(g, g.get_by_text("Total hours").first)


@beat(
    "Closing up",
    "org",
    "Close it now, reopen it next season.",
    "All set? Close the opening. Need it again next season? Reopen it, with nothing to "
    "retype.",
)
def close(t):
    p = t.org
    t.go(p, f"/org/openings/{t.kept['new']}/close")
    t.line(2)
    t.tap(p, p.get_by_role("button", name="Close opening").first)
    t.line(3)
    t.show(p, p.get_by_role("button", name="Reopen").first)


@beat(
    "Closing up",
    "org",
    "Report or block, if something isn't right.",
    "And if someone isn't right for your team, report or block them, right from their "
    "card.",
)
def safety(t):
    p = t.org
    t.go(p, "/org/inbox")
    fold = p.locator("details", has=p.locator("a[href$='/report']")).first
    t.show(p, fold.locator("summary"))
    fold.locator("summary").click()
    t.hold(0.6)
    t.point(p, fold.get_by_role("link", name="Report"))
    t.hold(0.5)
    t.point(p, fold.get_by_role("link", name="Block"))


tour.card(
    "outro",
    "In short",
    [
        ("Post once.", 56, "ink", 1),
        ("Say yes.", 56, "ink", 2),
        ("Confirm the hours.", 56, "ink", 3),
        ("And stop chasing maybes.", 56, "brand", 4),
    ],
    "Post once. Say yes. Confirm the hours. And stop chasing maybes.",
)
