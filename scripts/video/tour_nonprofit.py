"""The nonprofit tour: Dana joins with a new nonprofit, then Pat, whose nonprofit is
already busy, goes through every feature on a laptop."""

from tours import ADA, PAT, Tour, day

tour = Tour()
beat, off = tour.beat, tour.off
PANTRY = "Sort and pack pantry boxes"
NEW = "Pack weekend grocery bags"

tour.card(
    "title",
    "Welcome",
    [
        ("The nonprofit's tour", 60, "ink"),
        ("From joining to confirming hours, one feature at a time.", 30, "muted"),
        ("Recorded in the real app, with invented people and nonprofits", 22, "muted"),
    ],
    "Welcome to Causematch. This is the nonprofit's tour: how to join, post what you need, "
    "choose who comes, and confirm their hours. The people and nonprofits you'll see are "
    "invented.",
)


@beat(
    "Joining",
    "org",
    "One front page. Nonprofits take the second door.",
    "Everyone starts on the same front page. A nonprofit takes the second door: I'm with "
    "a nonprofit. This is Dana, who runs a community garden and is new here, so the next "
    "step is, add your nonprofit.",
)
def front(t):
    p = t.org
    t.go(p, "/")
    p.mouse.move(640, 420)
    t.line(2)
    t.tap(p, p.get_by_role("link", name="I'm with a nonprofit").first)
    t.line(3)
    t.tap(p, p.get_by_role("link", name="Add your nonprofit"))
    p.wait_for_url("**/org/claim")


@beat(
    "Joining",
    "org",
    "Ask for access: the nonprofit, its tax ID, and who you are.",
    "Dana can search for the nonprofit by name, in the public tax records, or type its tax "
    "ID number. Then the nonprofit's name, Dana's own name, and a work email. One box says "
    "that Dana may speak for the organization. There is no password, and nothing to pay.",
)
def claim(t):
    p = t.org
    t.point(p, p.get_by_label("Find your nonprofit").first)
    t.hold(1.5)
    t.type_in(p, p.get_by_label("EIN (its nine-digit tax number)"), "99-0000001", 60)
    t.line(2)
    t.type_in(p, p.get_by_label("Nonprofit's name"), "Silver Lake Garden Friends", 25)
    t.fill_in(p, p.get_by_label("Your name"), "Dana Cole")
    t.fill_in(p, p.get_by_label("Your email"), "dana@silverlake.example")
    t.line(3)
    t.tap(p, p.get_by_text("I'm authorized to represent this organization"))


@beat(
    "Joining",
    "org",
    "A person checks every request before anyone gets in.",
    "Then, request access. Someone at Causematch checks every request by hand, so nobody can "
    "speak for a nonprofit that isn't theirs. The page says what happens next, and the "
    "answer comes by email.",
)
def request(t):
    p = t.org
    t.tap(p, p.get_by_role("button", name="Request access"))
    p.get_by_text("What happens next").wait_for()
    t.line(3)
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
    "Signing in: an emailed link, no password.",
    "Once approved, Dana signs in with that same email address. We send a link that works "
    "once, for fifteen minutes. People who use Google can sign in that way too.",
)
def signin(t):
    p = t.org
    mail = "dana@silverlake.example"
    t.type_in(p, p.get_by_label("Email"), mail, 40)
    ask = p.get_by_role("button", name="Email me a link")
    t.emailed(mail, lambda: t.tap(p, ask), p)
    t.line(3)
    t.tap(p, p.get_by_role("button", name="Sign in"))
    p.wait_for_url("**/org")


@beat(
    "Joining",
    "org",
    "A new nonprofit starts here: post a first opening.",
    "A new nonprofit starts with an empty page and one thing to do: post an opening. To "
    "show you everything else, let's switch to Pat, at a food pantry that has been using "
    "Causematch for a few weeks.",
)
def empty(t):
    t.point(t.org, t.org.get_by_role("link", name="Post an opening").first)


@off
def to_pat(t):
    p = t.org
    p.context.clear_cookies()
    t.sign_in(p, PAT)
    p.wait_for_url("**/org")


@beat(
    "The home page",
    "org",
    "Needs you: what's waiting for an answer today.",
    "Pat's home page starts with what needs an answer: volunteers who are waiting, and shifts "
    "to mark. The same numbers sit on the tabs at the top. If nothing is waiting, that part "
    "isn't there.",
)
def home(t):
    p = t.org
    t.point(p, p.get_by_text("2 volunteers waiting").first)
    t.line(2)
    t.point(p, p.get_by_role("link", name="Inbox").first)


@beat(
    "The home page",
    "org",
    "Every opening, with its spots and who's waiting.",
    "Below are Pat's openings, the ones with volunteers waiting first. Each shows when and "
    "where it is, and how many spots are filled. Closed ones stay at the bottom, ready to be "
    "reopened.",
)
def openings(t):
    p = t.org
    t.point(p, p.get_by_text(PANTRY).first)
    t.line(2)
    t.point(p, p.get_by_text("spots filled").first)
    t.line(3)
    t.show(p, p.get_by_role("button", name="Reopen").first)


@beat(
    "Your organization",
    "org",
    "Your logo, a photo, and a few words about your work.",
    "Under Organization, Pat sets what volunteers see about the pantry: a logo, a photo of "
    "volunteers at work, a few words, and the website. It's worth ten minutes, because "
    "these appear on every card.",
)
def organization(t):
    p = t.org
    t.tap(p, p.get_by_role("link", name="Organization").first)
    p.wait_for_url("**/org/organization")
    t.hold(1)
    t.point(p, p.get_by_text("Add a logo").first)
    about = p.locator("[name=about]")
    t.line(2)
    t.show(p, about)
    about.fill("We pack and hand out fresh groceries to neighbors, every week.")


@beat(
    "Your organization",
    "org",
    "We can confirm volunteer hours: one important box.",
    "One box matters a lot: we can confirm volunteer hours. Many people need proof of their "
    "hours, for school, a job, or benefits such as CalFresh and Medi-Cal, and they only see "
    "nonprofits that tick it. The street "
    "address and contact email are optional. They're printed on certificates, so an office "
    "knows whom to ask, and shown nowhere else.",
)
def confirms(t):
    p = t.org
    t.show(p, p.get_by_text("We can confirm volunteer hours").first)
    t.line(3)
    t.show(p, p.get_by_label("Street address (optional)"))
    p.get_by_label("Street address (optional)").fill("100 Example Street, Los Angeles")
    t.hold(0.5)
    p.get_by_label("Contact email for questions about hours (optional)").fill(
        "hours@pantry.example"
    )


@beat(
    "Your organization",
    "org",
    "Your own name and role, as volunteers see it.",
    "At the bottom is Pat's own name and role, which volunteers see in the chat and on "
    "certificates. Then, save.",
)
def details(t):
    p = t.org
    t.show(p, p.get_by_text("Your details").first)
    t.line(2)
    form = p.locator("form", has=p.locator("[name=about]"))
    t.tap(p, form.get_by_role("button", name="Save details"))
    p.wait_for_url("**notice=saved**")


@beat(
    "Posting an opening",
    "org",
    "The basics: a title, what volunteers will do, the cause.",
    "Now, a new opening. A title that says the job, a sentence or two about what volunteers "
    "will do, and the cause it belongs to. Plain words work best: people read this on a "
    "phone, in a few seconds.",
)
def post_what(t):
    p = t.org
    t.go(p, "/org")
    t.tap(p, p.get_by_role("link", name="Post an opening").first)
    p.wait_for_url("**/org/openings/new")
    t.line(2)
    t.type_in(p, p.locator("[name=title]"), NEW, 35)
    t.fill_in(
        p,
        p.locator("[name=about]"),
        "Fill grocery bags with our crew, then load them for delivery.",
    )
    t.point(p, p.locator("select[name=cause]"))
    p.locator("select[name=cause]").select_option("food-insecurity")


@beat(
    "Posting an opening",
    "org",
    "Where, when, how long, and whether it repeats.",
    "Where: the zip code is enough, and the neighborhood fills itself in. Volunteers see the "
    "neighborhood, and how long the trip takes them. Then the date and time, how long a "
    "shift is, and whether it repeats.",
)
def post_when(t):
    p = t.org
    t.type_in(p, p.locator("[name=zip]"), "90034", 90)
    p.locator("[name=zip]").press("Tab")
    t.line(3)
    t.show(p, p.locator("[name=starts_at]"))
    p.locator("[name=starts_at]").fill(day(6, 10))
    t.hold(0.8)
    t.point(p, p.locator("select[name=duration_minutes]"))
    p.locator("select[name=duration_minutes]").select_option("180")
    t.hold(0.8)
    t.point(p, p.locator("select[name=recurrence]"))
    p.locator("select[name=recurrence]").select_option("weekly")


@beat(
    "Posting an opening",
    "org",
    "How many people, any orientation, and what to know.",
    "How many volunteers, and whether there's an orientation first. If there is, Pat says "
    "whether it's the same day, or a separate session. Then anything people should know: "
    "shoes, lifting, parking.",
)
def post_who(t):
    p = t.org
    t.show(p, p.locator("[name=slots]"))
    p.locator("[name=slots]").fill("5")
    t.hold(1)
    t.point(p, p.locator("select[name=orientation_required]"))
    t.line(2)
    p.locator("select[name=orientation_required]").select_option("no")
    t.line(3)
    t.fill_in(
        p,
        p.locator("[name=notes]"),
        "Closed-toe shoes, please. Free parking behind us.",
    )


@beat(
    "Posting an opening",
    "org",
    "Your own screening or background check, with your own link.",
    "If your nonprofit does its own screening, say so here. You choose which kind: a "
    "background check, Live Scan fingerprints, a training, or something else. You can add the link where volunteers "
    "start it, with your usual provider, and a few words, like who pays and how long it "
    "takes. Causematch doesn't run the check, and never sees the result.",
)
def post_screening(t):
    p = t.org
    box = p.get_by_text("Volunteers must clear our screening").first
    t.show(p, box)
    t.tap(p, box)
    t.line(2)
    kind = p.locator("[name=screening_kind][value=background_check]")
    t.hold(0.6)
    kind.evaluate("e => e.click()")
    t.line(3)
    t.fill_in(p, p.locator("[name=screening_url]"), "https://example.org/start")
    t.hold(1.5)
    t.fill_in(
        p,
        p.locator("[name=screening_note]"),
        "We pay for it. It takes two or three days.",
    )


@beat(
    "Posting an opening",
    "org",
    "Adults only. Then a few optional details, and post.",
    "Every opening is for adults only, and Pat confirms it here. An opening without a "
    "screening also can't leave anyone one to one with vulnerable people. The details below are optional: "
    "indoors or outdoors, how active, group size, languages, skills. The more you fill in, "
    "the better the match. Then, post.",
)
def post_rule(t):
    p = t.org
    t.show(p, p.locator("[name=adult_only_ok]"))
    t.line(2)
    p.locator("[name=adult_only_ok]").check()
    t.line(3)
    t.show(p, p.get_by_text("More details (optional)").first)
    if not p.get_by_text("Group size (optional)").first.is_visible():
        p.get_by_text("More details (optional)").first.click()
    t.hold(1)
    t.show(p, p.get_by_text("Group size (optional)").first)
    t.line(5)
    t.tap(p, p.get_by_role("button", name="Post opening"))
    p.wait_for_url("**posted=**")
    t.kept["new"] = p.url.split("posted=")[1].split("&")[0]


@beat(
    "Posting an opening",
    "org",
    "It's live. See the card as volunteers see it.",
    "It's live. Pat sees the same card volunteers will see, and can add a photo to it.",
)
def posted(t):
    p = t.org
    t.point(p, p.get_by_text(NEW).first)


@beat(
    "Posting an opening",
    "org",
    "A photo, and a link to your own event page.",
    "An opening can have its own photo, and a link to your own page about the event. Without "
    "a photo, the card uses your organization's.",
)
def media(t):
    p = t.org
    t.go(p, f"/org/openings/{t.kept['new']}/media")
    t.point(p, p.get_by_text("Add a photo").first)
    t.hold(1.5)
    t.fill_in(p, p.locator("[name=event_url]"), "https://example.org/bags")


@beat(
    "Changing an opening",
    "org",
    "Edit any time. What people signed up for stays fixed.",
    "Openings can be edited at any time. Volunteers who were already accepted are told in their "
    "chat what changed. But once people have liked an opening, its date and cause are "
    "locked, because that's what they said yes to.",
)
def edit(t):
    p = t.org
    t.go(p, f"/org/openings/{t.opening(PANTRY)}/edit")
    p.mouse.move(640, 300)
    t.line(2)
    t.point(p, p.get_by_text("are told in their chat").first)
    t.line(3)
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
    "The inbox: who's interested, and in what.",
    "When volunteers like an opening, they land in the inbox, and an email says so. Each card "
    "says which shift they want, whether it fits their usual times, and what they chose to "
    "share: a few words, interests, languages, a neighborhood. You see a last initial "
    "until you accept.",
)
def inbox(t):
    p = t.org
    p.mouse.move(640, 300)
    t.line(2)
    card = t.waiting(p, "Jordan R.")
    t.show(p, card.get_by_text("Interested in").first)
    t.hold(3)
    t.point(p, card.get_by_text("Interests").first)


@beat(
    "Choosing who comes",
    "org",
    "Accept: the shift is booked and a chat opens.",
    "Accept, and it's a match. The first shift goes on the schedule, a chat opens, and the "
    "volunteer hears about it right away.",
)
def accept(t):
    p = t.org
    t.tap(p, t.waiting(p, "Jordan R.").get_by_role("button", name="Accept"))
    p.wait_for_url("**accepted**")
    t.hold(1)


@beat(
    "Choosing who comes",
    "org",
    "Decline, with two minutes to change your mind.",
    "Or decline. Nothing is sent for two minutes, so a wrong tap can be undone. After that, the "
    "volunteer gets a kind, not this time, without a reason.",
)
def decline(t):
    p = t.org
    card = t.waiting(p, "Priya")
    t.tap(p, card.get_by_role("button", name="Decline"))
    p.get_by_text("hasn't been told yet").first.wait_for()
    t.line(2)
    t.hold(1.5)
    t.tap(p, p.get_by_role("button", name="Undo").first)
    t.waiting(p, "Priya").wait_for()


@beat(
    "Choosing who comes",
    "org",
    "With a screening: accept first, confirm once it's done.",
    "For the opening with a background check, it goes in two steps. Pat accepts Riley, "
    "and the match shows, screening pending. No shift is booked yet. Riley gets your "
    "instructions and your link.",
)
def screening_wait(t):
    p = t.org
    t.tap(p, t.waiting(p, "Riley", NEW).get_by_role("button", name="Accept"))
    p.wait_for_url("**accepted**")
    t.line(2)
    t.show(p, p.get_by_text("Screening pending").first)


@beat(
    "Choosing who comes",
    "org",
    "Confirm screening: this is what books the shift.",
    "When your own check is finished, tap confirm screening. That books the shift, and "
    "it's remembered, so you're never asked again for this person. Causematch keeps only the "
    "fact, and the date.",
)
def screening_done(t):
    p = t.org
    t.tap(p, p.get_by_role("link", name="Confirm screening").first)
    t.line(2)
    t.hold(2)
    t.tap(p, p.get_by_role("button", name="Confirm", exact=True))
    p.wait_for_url("**notice=screened**")


@beat(
    "Talking to volunteers",
    "org",
    "A chat with each volunteer. Replies arrive live.",
    "Every match has a chat. It shows the shift, and the times this person is usually free. "
    "Messages arrive live, and volunteers get an email if they're away. When a volunteer "
    "wrote last, the home page says there's a message to answer.",
)
def chat(t):
    p = t.org
    t.go(p, "/org/inbox")
    row = p.locator("div", has_text="Sam Lee").filter(
        has=p.get_by_role("link", name="Chat")
    )
    t.tap(p, row.last.get_by_role("link", name="Chat"))
    t.line(2)
    t.point(p, p.get_by_text("Available:").first)
    t.line(3)
    t.type_in(p, p.locator("input[name=msg]"), "See you there! Side door, 9 sharp.", 40)
    t.tap(p, p.get_by_role("button", name="Send"))


@beat(
    "Shifts and hours",
    "org",
    "Schedule another shift with someone you already know.",
    "The first shift books itself. For the next ones, open, More, on a volunteer in the inbox, "
    "and choose, schedule another shift. For a weekly opening, there's also a "
    "one-tap, same time next week.",
)
def another(t):
    p = t.org
    t.go(p, "/org/inbox")
    t.line(2)
    row = p.locator("details", has=p.locator("a[href$='/shifts/new']"))
    t.show(p, row.last.locator("summary"))
    row.last.locator("summary").click()
    t.hold(1)
    t.tap(p, row.last.get_by_role("link", name="Schedule another shift"))
    p.locator("[name=starts_at]").fill(day(9, 14))
    p.locator("[name=duration_minutes]").select_option("120")
    t.line(3)
    t.hold(1)
    t.tap(p, p.get_by_role("button", name="Schedule").first)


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
    "Shifts and hours",
    "org",
    "Did they come? One tap confirms the hours.",
    "The Shifts page has three parts. At the top: did they come? After a shift, tap, attended. "
    "The hours are already set to the shift's length, and you can change them. If somebody "
    "didn't show, tap, no-show.",
)
def attended(t):
    p = t.org
    p.mouse.move(640, 260)
    form = p.locator("form", has=p.get_by_role("button", name="No-show")).filter(
        has=p.locator("button.uk-btn-primary", has_text="Attended")
    )
    t.line(4)
    t.show(p, form.first.locator("select[name=minutes]"))
    t.line(5)
    t.point(p, form.first.get_by_role("button", name="No-show"))
    t.hold(1.8)
    t.tap(p, form.first.get_by_role("button", name="Attended"))
    p.get_by_text("Marked this week").first.wait_for()


@beat(
    "Shifts and hours",
    "org",
    "Volunteers can send their hours. You only confirm.",
    "Volunteers can also send you their hours, as Riley did here. Check them, and confirm in "
    "one tap, or choose something else. Only hours that you confirm ever count.",
)
def sent(t):
    p = t.org
    t.show(p, p.get_by_role("button", name="Confirm 3 hours").first)
    t.line(2)
    t.hold(1.5)
    t.tap(p, p.get_by_role("button", name="Confirm 3 hours").first)


@beat(
    "Shifts and hours",
    "org",
    "A mistake can be corrected once.",
    "Everything you marked in the last week stays on this page. If something is wrong, you can "
    "correct it, one time.",
)
def correct(t):
    p = t.org
    fold = p.locator("details", has=p.locator("summary", has_text="Correct")).first
    t.show(p, fold.locator("summary"))
    t.line(2)
    fold.locator("summary").click()


@beat(
    "Shifts and hours",
    "org",
    "Upcoming shifts: who's coming, and a way to cancel.",
    "Upcoming shifts have their own list. A shift reads, confirmed, once the volunteer has said "
    "they're still coming. If you have to cancel one, the volunteer is told. And if a "
    "volunteer can't make it, you get an email at once.",
)
def upcoming(t):
    p = t.org
    t.show(p, p.get_by_role("heading", name="Upcoming").first)
    t.line(3)
    t.show(p, p.get_by_role("button", name="Cancel").first)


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
    "Shifts and hours",
    "guest",
    "What your confirmation becomes: a certificate anyone can check.",
    "This is what your tap turns into. The volunteer gets a certificate with your nonprofit's "
    "name, and a public link where a school or a county office can check it. They may bring "
    "you the printed page to sign and date: CalFresh asks for a signature, and so do many "
    "schools.",
)
def certificate(t):
    g = t.guest
    g.mouse.move(640, 300)
    t.line(2)
    t.point(g, g.get_by_text("Total hours").first)


@beat(
    "Short of people?",
    "org",
    "A last-minute call, for the next 48 hours.",
    "Someone cancelled, and you're short tomorrow? Post a last-minute call. Say when, "
    "and how many more people. You can let the first ones who say yes straight in, without "
    "asking you.",
)
def call(t):
    p = t.org
    t.go(p, f"/org/openings/{t.opening(PANTRY)}/urgent")
    t.line(3)
    t.hold(0.2)
    p.locator("[name=starts_at]").fill(day(1, 9))
    t.point(p, p.locator("[name=needed]"))
    p.locator("[name=needed]").fill("2")
    t.line(4)
    t.point(p, p.locator("[name=auto_accept]"))


@beat(
    "Short of people?",
    "org",
    "It goes first in the cards. Stop it any time.",
    "Volunteers nearby who are free see it first, marked last-minute. Emails to the people "
    "who asked for these will start when Causematch launches. You can stop the call "
    "whenever you have enough people.",
)
def call_live(t):
    p = t.org
    t.tap(p, p.get_by_role("button", name="Post last-minute call"))
    p.wait_for_url("**/org")
    t.line(3)
    t.show(p, p.get_by_role("button", name="Stop last-minute call").first)


@beat(
    "Closing up",
    "org",
    "Close an opening. Reopen it when you need it again.",
    "When an opening is full or over, close it. Volunteers stop seeing it, and the shifts "
    "you've booked stay. You can reopen it later, with nothing to type again.",
)
def close(t):
    p = t.org
    t.go(p, f"/org/openings/{t.kept['new']}/close")
    t.line(2)
    t.hold(1.5)
    t.tap(p, p.get_by_role("button", name="Close opening").first)
    t.line(3)
    t.show(p, p.get_by_role("button", name="Reopen").first)


@beat(
    "Closing up",
    "org",
    "Report or block, if something isn't right.",
    "If something isn't right with a volunteer, open, More, on their card. Report sends it to "
    "the Causematch team. Block ends the match, and that person won't reach you again.",
)
def safety(t):
    p = t.org
    t.go(p, "/org/inbox")
    fold = p.locator("details", has=p.locator("a[href$='/report']")).first
    t.show(p, fold.locator("summary"))
    fold.locator("summary").click()
    t.line(2)
    t.point(p, fold.get_by_role("link", name="Report"))
    t.line(3)
    t.point(p, fold.get_by_role("link", name="Block"))


tour.card(
    "outro",
    "In short",
    [
        ("Post once. Say yes. Confirm the hours.", 56, "ink"),
        ("It works the same on a phone.", 28, "muted"),
        ("Next: the admin's tour.", 28, "muted"),
    ],
    "That's the nonprofit's side: post what you need once, say yes to the right people, and "
    "confirm their hours with a tap. Everything here works the same on a phone.",
)
