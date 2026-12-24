"""The volunteer tour: Riley, on a phone, from the front page to a certificate."""

from tours import PAT, Tour

tour = Tour()
beat, off = tour.beat, tour.off
PANTRY, PICKUPS = "Sort and pack pantry boxes", "Help with Sunday food pickups"

tour.card(
    "title",
    "Welcome",
    [
        ("The volunteer's tour", 60, "ink"),
        ("Every feature, one at a time, on a phone.", 30, "muted"),
        ("Recorded in the real app, with invented people and nonprofits", 22, "muted"),
    ],
    "Welcome to Causematch. This is the volunteer's tour. We'll follow Riley, on a phone, "
    "from the first visit to a certificate of hours, and stop at every feature. The "
    "people and nonprofits you'll see are invented.",
)


@beat(
    "Signing in",
    "phone",
    "One front page, two doors: volunteers and nonprofits.",
    "Everyone starts on the same front page. It says what Causematch is for, and offers "
    "two doors. Riley taps, I want to volunteer.",
)
def front(t):
    t.go(t.phone, "/")
    t.phone.mouse.move(195, 420)
    t.line(3)
    t.tap(t.phone, t.phone.get_by_role("link", name="I want to volunteer").first)
    t.phone.wait_for_url("**/login**")


@beat(
    "Signing in",
    "phone",
    "An emailed link instead of a password. Google works too.",
    "There is no password to invent or forget. Riley types an email address, and we send "
    "a link that works once, for fifteen minutes. Opening it signs Riley in. People who "
    "use Google can sign in that way instead.",
)
def signin(t):
    t.line(2)
    t.type_in(t.phone, t.phone.get_by_label("Email"), "riley@example.org", 45)
    ask = t.phone.get_by_role("button", name="Email me a link")
    t.emailed("riley@example.org", lambda: t.tap(t.phone, ask), t.phone)
    t.line(3)
    t.hold(0.8)
    t.tap(t.phone, t.phone.get_by_role("button", name="Sign in"))
    t.phone.wait_for_url("**/onboarding")


@beat(
    "The one short form",
    "phone",
    "A first name, and where Riley will help from.",
    "The first time, there is one short form. A first name. Then where Riley will help "
    "from: a neighborhood or a zip code, never a street address. And how they get "
    "around, and for how long: car, transit, bike or on foot.",
)
def form_where(t):
    p = t.phone
    t.line(2)
    t.type_in(p, p.locator("input[name=first_name]"), "Riley", 80)
    t.line(3)
    t.type_in(p, p.get_by_label("Neighborhood or ZIP"), "Palms", 90)
    t.line(4)
    t.show(p, p.get_by_text("Transit", exact=True).first)
    t.hold(0.8)
    t.show(p, p.get_by_text("30", exact=True).first)


@beat(
    "The one short form",
    "phone",
    "Each cause: love it, open to it, or not for me.",
    "Next, the causes. For each one Riley says: love it, open to it, or not for me. Loved "
    "causes come first, and, not for me, hides that cause completely.",
)
def form_causes(t):
    p = t.phone
    t.line(2)
    for slug in ("food-insecurity", "environment-parks"):
        t.tap(p, p.locator(f"label:has(input[name='cause_{slug}'][value=love])"))
        t.hold(0.5)


@beat(
    "The one short form",
    "phone",
    "Need proof of hours? One box. Then a consent, and that's it.",
    "Some people need proof of their hours, for school, a job, a court, or benefits such as "
    "CalFresh and Medi-Cal. One box takes care of it: from then on, Riley sees only nonprofits that confirm hours. It asks "
    "for a last name, because a certificate carries a full name. Last, Riley confirms "
    "being eighteen or older and agrees to the privacy policy. That's the whole sign-up.",
)
def form_hours(t):
    p = t.phone
    need = p.locator("label:has(input[name=verified_hours])")
    t.show(p, need)
    t.line(2)
    t.tap(p, need)
    t.line(3)
    t.type_in(p, p.locator("input[name=last_name]"), "Rivera", 80)
    t.line(4)
    t.tap(p, p.locator("input[name=consent]"))
    t.line(5)
    t.tap(p, p.get_by_role("button", name="Start swiping"))
    p.wait_for_url("**/deck")


@off
def deck_ready(t):
    t.sign_in(t.hidden_pat, PAT)
    t.kept["pantry"] = t.opening(PANTRY)
    t.kept["pickups"] = t.opening(PICKUPS)
    t.go(t.phone, f"/deck?card={t.kept['pantry']}")


@beat(
    "Finding an opening",
    "phone",
    "One opening at a time, with the reasons it was picked.",
    "Now the openings, one card at a time. Each card says what the work is and who it is "
    "for, when it is, how long the trip takes, and how many spots are left. The small "
    "labels give the reasons it was picked for Riley: a cause they love, for example, or, "
    "confirms your hours.",
)
def card_(t):
    p = t.phone
    card = p.locator("[data-swipe-card]").first
    t.point(p, card.get_by_text(PANTRY).first)
    t.line(2)
    t.hold(2)
    t.point(p, card.get_by_text("spots").first)
    t.line(3)
    t.point(p, card.get_by_text("Confirms your hours").first)


@beat(
    "Finding an opening",
    "phone",
    "More: the details, before deciding.",
    "Tapping, More, opens the details: what to bring, whether there is an orientation, how "
    "active the work is, and whether the nonprofit does its own screening first.",
)
def more(t):
    p = t.phone
    t.hold(0.5)
    p.locator("[data-swipe-card]").first.get_by_text("More", exact=True).first.click()
    t.hold(5)


@off
def deck_again(t):
    t.go(t.phone, "/deck")


@beat(
    "Finding an opening",
    "phone",
    "Swipe left or tap the cross to pass.",
    "If a card isn't right, Riley swipes left, or taps the cross. The next one comes up, "
    "and nobody is told.",
)
def pass_(t):
    t.hold(2)
    t.tap(t.phone, t.phone.get_by_role("button", name="Pass").first)
    t.hold(1.2)


@beat(
    "Finding an opening",
    "phone",
    "Next 48h: only what starts in the next two days.",
    "Free right now? The switch at the top, next forty-eight hours, keeps only what starts "
    "in the next two days, the soonest first. A second tap brings everything back.",
)
def soon(t):
    p = t.phone
    t.line(2)
    t.tap(p, p.get_by_role("button", name="Only openings starting within 48 hours"))
    p.wait_for_load_state()
    t.line(3)
    t.tap(p, p.get_by_role("button", name="Only openings starting within 48 hours"))
    p.wait_for_load_state()


@beat(
    "Finding an opening",
    "phone",
    "Filters are for this visit. Preferences are for good.",
    "Filters narrow things down just for this visit: a shorter trip, fewer causes, or only "
    "this week. They hold until they're cleared, and they don't touch Riley's saved "
    "preferences.",
)
def filters(t):
    p = t.phone
    t.hold(0.5)
    t.tap(p, p.locator("summary", has_text="Filters").first)
    t.hold(1.5)
    t.show(p, p.get_by_text("Only this week").first)
    t.line(2)
    t.hold(1.5)
    t.tap(p, p.get_by_text("Close filters").first)


@off
def back_to_pantry(t):
    t.go(t.phone, f"/deck?card={t.kept['pantry']}")


@beat(
    "A like, then a match",
    "phone",
    "A heart is a like. The nonprofit answers it.",
    "This one looks good, so Riley taps the heart, or swipes right. A like isn't a "
    "booking yet: it tells the nonprofit that Riley is interested. After the very first "
    "like, we ask two short questions that help nonprofits say yes. Both can be skipped.",
)
def like(t):
    p = t.phone
    t.hold(2.2)
    t.tap(p, p.get_by_role("button", name="Like").first)
    p.wait_for_url("**/onboarding/more**")
    t.line(4)
    t.tap(p, p.get_by_role("button", name="Skip"))
    p.wait_for_url("**/deck**")


@beat(
    "A like, then a match",
    "phone",
    "Matches: every like, and where it stands.",
    "The Matches tab keeps track. Under, your likes, Riley sees each one that is still "
    "waiting for the nonprofit's answer.",
)
def waiting(t):
    p = t.phone
    t.tap(p, p.get_by_role("link", name="Matches").last)
    p.wait_for_url("**/matches")
    t.line(2)
    t.show(p, p.get_by_text(PANTRY).first)


@off
def said_yes(t):
    t.go(t.phone, "/deck")
    t.accept(t.hidden_pat, PANTRY, "Riley")


@beat(
    "A like, then a match",
    "phone",
    "The nonprofit said yes: it's a match, and the shift is booked.",
    "And here is the good part. The nonprofit said yes, and Riley's phone says so by itself: "
    "it's a match. The first shift is booked, and an email goes out too, in case the app "
    "is closed.",
)
def match(t):
    p = t.phone
    t.line(2)
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.locator("dialog.cm-moment[open]").wait_for()


@beat(
    "Talking and showing up",
    "phone",
    "A chat opens with every match.",
    "Every match opens a chat with the nonprofit's coordinator. Riley can ask a question, "
    "and the answers arrive live. If the nonprofit changes something about the shift, "
    "a line in the chat says what changed.",
)
def chat(t):
    p = t.phone
    t.tap(p, p.locator("dialog.cm-moment[open]").get_by_role("link", name="Say hi"))
    p.wait_for_url("**/chat/**")
    t.kept["chat"] = p.url.split("/chat/")[1].split("?")[0]
    t.line(2)
    t.type_in(p, p.locator("input[name=msg]"), "Hi! Should I bring gloves?", 40)
    t.tap(p, p.get_by_role("button", name="Send"))
    t.go(t.hidden_pat, f"/org/chat/{t.kept['chat']}")
    t.hidden_pat.locator("input[name=msg]").fill("Hi Riley! We have gloves for you.")
    t.hidden_pat.get_by_role("button", name="Send").click()
    p.get_by_text("We have gloves for you").wait_for()


@beat(
    "Talking and showing up",
    "phone",
    "Shifts: what's coming up, and a tap to put it in a calendar.",
    "Shifts live under, Me. Each one can be added to Riley's own calendar with a tap.",
)
def shifts(t):
    p = t.phone
    t.tap(p, p.get_by_role("link", name="Me").last)
    p.wait_for_url("**/profile")
    t.tap(p, p.get_by_role("link", name="Shifts").first)
    p.wait_for_url("**/history")
    t.point(p, p.get_by_text(PANTRY).first)
    t.line(2)
    t.point(p, p.locator("a[href$='.ics']").first)


@off
def reminder(t):
    t.kept["shift"] = t.shift_of("Riley", PANTRY)


@beat(
    "Talking and showing up",
    "phone",
    "Still coming? One tap tells the nonprofit.",
    "This page asks a simple question before a shift: still coming? One tap on, yes, I'll "
    "be there, and the coordinator sees, confirmed. It opens from a day-before reminder "
    "email, which will start going out when Causematch launches.",
)
def coming(t):
    p = t.phone
    t.go(p, f"/shifts/{t.kept['shift']}/confirm")
    t.line(2)
    t.tap(p, p.get_by_role("button", name="Yes, I'll be there"))
    p.wait_for_url("**notice=confirmed**")


@beat(
    "Talking and showing up",
    "phone",
    "Can't make it? Say so early, with a reason if you like.",
    "Plans change. Can't make this one, tells the nonprofit right away, with a reason if "
    "Riley wants to give one. The page says plainly whether only this shift is "
    "cancelled, or the whole spot is given up. Riley is still coming, so we go back.",
)
def cant(t):
    p = t.phone
    t.go(p, f"/shifts/{t.kept['shift']}/cancel")
    t.line(2)
    t.hold(1.5)
    t.point(p, p.locator("textarea, input[name=reason]").first)
    t.line(4)
    t.tap(p, p.get_by_role("link", name="Keep it"))


@off
def ask_screening(t):
    t.like(t.phone, t.kept["pickups"])
    t.accept(t.hidden_pat, PICKUPS, "Riley")
    t.go(t.phone, "/matches")
    # the match screen has had its moment already: close it before the camera is back
    news = t.phone.locator("dialog.cm-moment[open]")
    news.wait_for()
    news.get_by_role("button", name="Close").click()
    news.wait_for(state="hidden")


@beat(
    "When a nonprofit does a screening",
    "phone",
    "The nonprofit's own screening, with its own link.",
    "Some nonprofits do their own screening before a first shift, such as a background "
    "check or a training. The match then waits, and says why. Riley sees the nonprofit's "
    "instructions, and a link to start on the nonprofit's own site or screening partner. "
    "Causematch never sees the documents or the result.",
)
def screening(t):
    p = t.phone
    note = p.get_by_text("to confirm your screening").first
    t.show(p, note)
    t.line(3)
    t.show(p, p.get_by_role("link", name="Start on example.org").first)


@off
def screened(t):
    o = t.hidden_pat
    t.go(o, "/org/inbox")
    o.get_by_role("link", name="Confirm screening").first.click()
    o.get_by_role("button", name="Confirm").click()
    o.wait_for_url("**notice=screened**")


@beat(
    "When a nonprofit does a screening",
    "phone",
    "Once confirmed, the shift is booked, and it's remembered.",
    "When the nonprofit confirms it, the shift is booked. That nonprofit won't ask again, and "
    "Riley can see which ones have confirmed a screening, and when, under Screenings.",
)
def screening_done(t):
    p = t.phone
    t.go(p, "/matches")
    t.show(p, p.get_by_text(PICKUPS).first)
    t.line(2)
    t.hold(1)
    t.go(p, "/me/screenings")


@off
def after_shift(t):
    t.days_pass(t.kept["shift"])
    t.go(t.phone, "/history")


@beat(
    "Hours that count",
    "phone",
    "After a shift, Riley can send the hours to the nonprofit.",
    "A few days later, the shift is done. If the nonprofit hasn't marked it yet, Riley "
    "can send the hours: pick how long, and tap send. It saves the coordinator time, but "
    "only the nonprofit's yes makes them count.",
)
def send_hours(t):
    p = t.phone
    send = p.locator("form[action$='/hours'] button").first
    t.show(p, send)
    t.line(2)
    t.hold(3.2)
    t.tap(p, send)
    p.get_by_text("Hours sent").wait_for()


@off
def confirmed(t):
    o = t.hidden_pat
    t.go(o, "/org/shifts")
    o.get_by_role("button", name="Confirm 3 hours").first.click()
    o.get_by_text("3 hours confirmed").first.wait_for()
    t.go(t.phone, "/me/hours")


@beat(
    "Hours that count",
    "phone",
    "Hours: the confirmed total, per nonprofit and per month.",
    "Under, Me, then Hours, is the total the nonprofits have confirmed. Below it, "
    "each nonprofit has its own card, and every month lists its shifts, and who "
    "confirmed them.",
)
def hours(t):
    p = t.phone
    t.point(p, p.get_by_text("3 hours").first)
    t.line(2)
    t.hold(1.5)
    t.show(p, p.get_by_text("Confirmed by").first)


@beat(
    "Hours that count",
    "phone",
    "A certificate for one month, or for everything.",
    "For a certificate, Riley picks a month, or all the hours at that nonprofit, and taps, "
    "get a certificate. It has Riley's name, the nonprofit and its tax ID, every shift, "
    "the total, and who confirmed them.",
)
def certificate(t):
    p = t.phone
    period = p.locator("select[name=period]").first
    t.show(p, period)
    t.hold(1.5)
    t.tap(p, p.get_by_role("button", name="Get a certificate").first)
    p.wait_for_url("**/hours/certificate/**")
    t.line(2)
    t.hold(2.5)
    t.show(p, p.get_by_text("Hours confirmed by").first)


@beat(
    "Hours that count",
    "phone",
    "A PDF to print or attach, and a public check link.",
    "It downloads as a PDF, with a line for a signature and date. It also carries a code "
    "and a check link, so whoever receives it can see that it's genuine.",
)
def certificate_pdf(t):
    p = t.phone
    t.show(p, p.get_by_role("link", name="PDF").first)
    t.line(2)
    t.show(p, p.get_by_text("/check/").first)
    link = p.get_by_text("/check/").first.inner_text()
    t.kept["check"] = "/check/" + link.split("/check/")[1].split()[0]


@beat(
    "Hours that count",
    "phone",
    "Send your hours: for school, a job, CalFresh or Medi-Cal.",
    "New on this page: send your hours. It walks Riley through handing them in, to a school, "
    "a job, or for benefits such as CalFresh and Medi-Cal. Download the PDF. Ask the "
    "nonprofit to sign it, with a message that's already written: CalFresh asks for a "
    "signature, and so do many schools. For CalFresh or Medi-Cal, upload a photo of it on the "
    "BenefitsCal website, or take it to the county office. The school or the county decides "
    "what it accepts, so ask first. Causematch never sends anything on Riley's behalf, and "
    "never asks what the hours are for.",
)
def send_steps(t):
    p = t.phone
    t.show(p, p.get_by_role("heading", name="Send your hours"))
    t.line(4)
    t.show(p, p.get_by_text("Could you sign and date").first)
    t.line(5)
    t.show(p, p.locator("a[href='https://benefitscal.com/']").first)


@off
def open_check(t):
    t.go(t.guest, t.kept["check"])


@beat(
    "Hours that count",
    "guest",
    "What a school or a county office sees when it opens the check link.",
    "Here is what the school or the county sees when it opens the check link, without "
    "signing in. A genuine certificate: the name, the nonprofit, the dates and the total. If "
    "Riley withdraws the certificate, the page says so.",
)
def check(t):
    g = t.guest
    g.mouse.move(640, 300)
    t.line(2)
    t.point(g, g.get_by_text("Total hours").first)


@beat(
    "Preferences",
    "phone",
    "Preferences decide what Riley sees, and in what order.",
    "Preferences, under Me, decide which openings Riley sees, and in what order. There's a "
    "place for where they'll help from, and room for a second one, such as work or school. "
    "For each kind of preference, Riley chooses: prefer, which only ranks, or, only show, "
    "which hides the rest.",
)
def prefs(t):
    p = t.phone
    t.go(p, "/me/preferences")
    t.line(2)
    t.show(p, p.get_by_text("Your main place").first)
    t.hold(1)
    t.show(p, p.get_by_text("Add a second place").first)
    t.line(3)
    t.show(p, p.get_by_text("Only show", exact=True).nth(1))


@beat(
    "Preferences",
    "phone",
    "Usual free times, and a weekly limit.",
    "Riley ticks the times they're usually free, and openings at those times come first. "
    "They can add single dates, choose one-time or recurring work, and set a limit of "
    "shifts per week.",
)
def times(t):
    p = t.phone
    t.show(p, p.locator("input[name=availability]").first.locator("xpath=.."))
    for slot in ("sat_morning", "sun_morning"):
        p.locator(f"label:has(input[value={slot}])").first.click()
        t.hold(0.6)
    t.line(2)
    t.show(p, p.get_by_text("Specific dates you're free").first)
    t.hold(1)
    t.show(p, p.get_by_text("Up to this many shifts a week").first)


@beat(
    "Preferences",
    "phone",
    "The kind of work, languages, and what Riley brings.",
    "Then the kind of work: indoors or outdoors, how active, alone or in a group, friendly "
    "to first-timers. And the languages Riley speaks, and what they can bring, like a car "
    "or cooking.",
)
def work(t):
    p = t.phone
    t.show(p, p.get_by_text("Indoors or outdoors").first)
    t.hold(2.5)
    t.show(p, p.get_by_text("Group size").first)
    t.line(2)
    t.show(p, p.get_by_text("Languages you speak besides English").first)


@beat(
    "Preferences",
    "phone",
    "Last-minute calls: off, unless Riley turns them on.",
    "Last-minute calls are for people who like to jump in when a nonprofit is short of hands. "
    "They're off unless Riley turns them on, with quiet hours and a weekly maximum. The "
    "emails for these will start when Causematch launches. One Save button keeps the "
    "whole page.",
)
def last_minute(t):
    p = t.phone
    t.show(p, p.get_by_role("heading", name="Last-minute calls").first)
    t.line(2)
    t.tap(p, p.get_by_text("Tell me about last-minute calls").first)
    t.line(4)
    t.tap(p, p.get_by_role("button", name="Save", exact=True).last)
    p.wait_for_url("**saved=1**")


@beat(
    "Profile and privacy",
    "phone",
    "Your profile: what a nonprofit sees, and only after a like.",
    "Your profile is what nonprofits see, and only after Riley likes one of their openings: "
    "a photo, a first name and last initial, a short bio and interests. The full last name "
    "shows once they've said yes.",
)
def profile(t):
    p = t.phone
    t.go(p, "/me/profile")
    t.hold(2)
    t.show(p, p.locator("textarea[name=bio]").first)
    t.type_in(
        p, p.locator("textarea[name=bio]").first, "Early riser, happy to lift.", 35
    )
    t.show(p, p.get_by_text("Gardening", exact=True).first)
    p.get_by_text("Gardening", exact=True).first.click()
    t.line(2)
    t.show(p, p.locator("input[name=last_name]").first)


@beat(
    "Profile and privacy",
    "phone",
    "Report or block, from any match.",
    "Each match also has a, More, menu. Withdraw ends the match. Report tells the "
    "Causematch team about a problem. Block hides that nonprofit for good, and closes the "
    "chat.",
)
def safety(t):
    p = t.phone
    t.go(p, "/matches")
    menu = p.locator("summary", has_text="More").first
    t.tap(p, menu)
    t.line(2)
    t.point(p, p.get_by_role("link", name="Withdraw").first)
    t.line(3)
    t.point(p, p.get_by_role("link", name="Report").first)
    t.line(4)
    t.point(p, p.get_by_role("link", name="Block").first)


@beat(
    "Profile and privacy",
    "phone",
    "Delete the account at any time.",
    "And Riley can leave at any time. Deleting the account removes the name, email and "
    "location, and withdraws the matches. The privacy policy, in plain words, is one tap "
    "away.",
)
def leave(t):
    p = t.phone
    t.go(p, "/profile/delete")
    t.line(3)
    t.go(p, "/privacy")


tour.card(
    "outro",
    "In short",
    [
        ("Swipe, match, show up, prove it.", 56, "ink"),
        ("Next: the nonprofit's tour, and the admin's.", 28, "muted"),
    ],
    "That's the volunteer's side: find something close to home, hear back, show up, and "
    "leave with hours a nonprofit has confirmed. Next, see the same story from the "
    "nonprofit's side.",
)
