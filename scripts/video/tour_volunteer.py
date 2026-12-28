"""The volunteer tour: Riley, on a phone, from the front page to a certificate."""

from tours import PAT, Tour

tour = Tour()
beat, off = tour.beat, tour.off
PANTRY, PICKUPS = "Sort and pack pantry boxes", "Help with Sunday food pickups"
LUNCHES, CONCERT = "Pack weekend lunches", "Play a set at the Sunday community lunch"


tour.card(
    "title",
    "Meet Riley",
    [
        ("Riley wants to help.", 56, "ink", 1),
        ("Riley needs proof of hours, for school.", 56, "ink", 2),
        ("Riley has a phone.", 56, "brand", 3),
        ("The real app, with invented people and nonprofits", 22, "muted", 1),
    ],
    "Riley wants to help out. Riley also needs proof of volunteer hours, for school. And "
    "all Riley has is a phone. Let's see how far that goes.",
)


@off
def door(t):
    t.go(t.phone, "/")


@beat(
    "Looking around",
    "phone",
    "A ZIP code, and what's open nearby. No account.",
    "Riley types a ZIP code. That's all. And there it is: what's open nearby, soonest "
    "first. No account, and no form. Need hours for CalFresh or Medi-Cal? One tap shows "
    "only nonprofits that say theirs can be used for it. Riley's are for school, so: back "
    "to everything.",
)
def look(t):
    p = t.phone
    p.mouse.move(195, 420)
    t.hold(0.4)
    t.type_in(p, p.locator("[name=zip]"), "90034", 90)
    t.tap(p, p.get_by_role("button", name="See openings"))
    p.wait_for_url("**/openings")
    t.line(5)
    program = p.get_by_role("button", name="CalFresh", exact=True)
    t.point(p, program)
    t.line(6)
    t.tap(p, program)
    p.get_by_text("The county decides each case").wait_for()
    t.line(7)
    t.tap(p, program)
    p.get_by_text("The county decides each case").wait_for(state="detached")
    t.show(p, listed(p, PANTRY).get_by_text(PANTRY).first)


def listed(p, title):
    return p.locator(".cm-browse-card").filter(has_text=title).first


@beat(
    "Signing up",
    "phone",
    "Like one, and only then: a first name, an age, an email.",
    "This one, at a food pantry. Riley taps Like. Only now does the app ask who's there. "
    "A first name, an age, an email. Never a street address.",
)
def join(t):
    p = t.phone
    like_ = listed(p, PANTRY).get_by_role("link", name="Like")
    t.smooth_to(p, like_)
    t.line(2)
    t.tap(p, like_)
    p.wait_for_url("**/openings/*")
    first = p.locator("input[name=first_name]")
    t.line(3)
    t.smooth_to(p, first)
    t.line(4)
    t.type_in(p, first, "Riley", 60)
    p.locator("select[name=age]").select_option("adult")
    t.type_in(p, p.locator("input[name=email]"), "riley@example.org", 30)
    t.tap(p, p.locator("input[name=consent]"))


@beat(
    "Signing up",
    "phone",
    "One emailed link, one last tap. No password.",
    "We email a link. One last tap, and Riley is signed up, and the pantry has the like. "
    "No password to forget. It isn't booked yet: now it's the pantry's turn to say yes.",
)
def last_tap(t):
    p = t.phone
    send = p.get_by_role("button", name="Like", exact=True)
    t.emailed("riley@example.org", lambda: t.tap(p, send), p)
    t.line(2)
    t.hold(1.2)
    t.tap(p, p.get_by_role("button", name="Sign up and like it"))
    p.wait_for_url("**/deck**")
    t.line(4)
    t.point(p, p.get_by_text("Liked!").first)


@off
def to_preferences(t):
    t.go(t.phone, "/me/preferences")


@beat(
    "The box that matters",
    "phone",
    "“I need proof of my volunteer hours.”",
    "Now, under Preferences, the box that matters: I need proof of my hours. For school, "
    "a job, a court, or benefits such as CalFresh and Medi-Cal. Tick it, and Riley only "
    "sees nonprofits that confirm hours. Remember this one.",
)
def form_hours(t):
    p = t.phone
    need = p.locator("label:has(input[name=verified_hours])")
    t.show(p, need)
    t.hold(1.2)
    t.tap(p, need)
    t.line(2)
    t.type_in(p, p.locator("input[name=last_name]"), "Rivera", 60)
    t.line(3)
    t.hold(1)
    t.tap(p, p.get_by_role("button", name="Save", exact=True).last)
    p.wait_for_url("**saved=1**")


@off
def deck_ready(t):
    t.sign_in(t.hidden_pat, PAT)
    t.kept["pantry"] = t.opening(PANTRY)
    t.kept["pickups"] = t.opening(PICKUPS)
    t.go(t.phone, f"/deck?card={t.kept['pickups']}")


@beat(
    "Finding an opening",
    "phone",
    "One opening at a time, and why it was picked for you.",
    "From here on, it's one opening at a time. What it is, when, how far, how many "
    "spots. The labels say why it was picked for Riley.",
)
def card_(t):
    p = t.phone
    card = p.locator("[data-swipe-card]").first
    t.point(p, card.get_by_text(PICKUPS).first)
    t.line(2)
    t.hold(1.6)
    t.point(p, card.get_by_text("spots").first)
    t.line(3)
    t.point(p, card.get_by_text("Confirms your hours").first)


@beat(
    "Finding an opening",
    "phone",
    "More: what to bring, any orientation, any screening.",
    "Curious? More opens the details: what to bring, and whether there's an orientation "
    "or a screening first.",
)
def more(t):
    p = t.phone
    p.locator("[data-swipe-card]").first.get_by_text("More", exact=True).first.click()
    t.hold(4)


@off
def deck_again(t):
    t.go(t.phone, f"/deck?card={t.opening(CONCERT)}")


@beat(
    "Finding an opening",
    "phone",
    "Not for you? Swipe left. Nobody is told.",
    "Not for you? Swipe left. Nobody is told. No hard feelings.",
)
def pass_(t):
    t.line(2)
    t.tap(t.phone, t.phone.get_by_role("button", name="Pass").first)


@beat(
    "Finding an opening",
    "phone",
    "Next 48h: free tomorrow? See what starts soon.",
    "Suddenly free tomorrow? This switch shows only the next forty-eight hours.",
)
def soon(t):
    p = t.phone
    t.line(2)
    t.tap(p, p.get_by_role("button", name="Only openings starting within 48 hours"))
    p.wait_for_load_state()


@beat(
    "Finding an opening",
    "phone",
    "Filters narrow the cards until you clear them.",
    "Filters narrow the cards: a shorter trip, only this week, or hours for CalFresh or "
    "Medi-Cal. They hold until you clear them, and saved preferences don't move.",
)
def filters(t):
    p = t.phone
    t.tap(p, p.locator("summary", has_text="Filters").first)
    t.hold(1.5)
    t.show(p, p.get_by_text("Hours for a benefit").first)
    t.line(2)
    t.hold(0.8)
    t.tap(p, p.get_by_text("Close filters").first)


@off
def to_lunches(t):
    t.go(t.phone, f"/deck?card={t.opening(LUNCHES)}")


@beat(
    "Finding an opening",
    "phone",
    "Some openings book at once: one Like, and you're in.",
    "And some don't make you wait. This card says: like to book it at once. Heart! "
    "Booked, with where to meet, right away.",
)
def instant(t):
    p = t.phone
    card = p.locator("[data-swipe-card]").first
    t.point(p, card.get_by_text("Like to book it at once").first)
    t.line(3)
    t.tap(p, p.get_by_role("button", name="Like").first)
    p.wait_for_url("**/chat/**")
    t.line(4)
    t.point(p, p.get_by_text("Where to meet").first)


@off
def said_yes(t):
    t.go(t.phone, "/deck")
    # the app compares whole seconds: this yes must be later than the instant booking
    t.phone.wait_for_timeout(1500)
    t.accept(t.hidden_pat, PANTRY, "Riley")


@beat(
    "A like, then a match",
    "phone",
    "They said yes. It's a match, and the shift is booked.",
    "And that first like, at the pantry? Riley's phone lights up, all by itself. It's a "
    "match! The shift is booked, and an email says so too.",
)
def match(t):
    p = t.phone
    t.hold(1.8)
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.locator("dialog.cm-moment[open]").wait_for()


@beat(
    "Before the day",
    "phone",
    "A chat opens with every match.",
    "A chat opens right away. Should I bring gloves? The answer arrives live. They have "
    "gloves.",
)
def chat(t):
    p = t.phone
    t.tap(p, p.locator("dialog.cm-moment[open]").get_by_role("link", name="Say hi"))
    p.wait_for_url("**/chat/**")
    t.kept["chat"] = p.url.split("/chat/")[1].split("?")[0]
    t.type_in(p, p.locator("input[name=msg]"), "Should I bring gloves?", 40)
    t.tap(p, p.get_by_role("button", name="Send"))
    t.go(t.hidden_pat, f"/org/chat/{t.kept['chat']}")
    t.hidden_pat.locator("input[name=msg]").fill("Hi Riley! We have gloves for you.")
    t.hidden_pat.get_by_role("button", name="Send").click()
    p.get_by_text("We have gloves for you").wait_for()


@beat(
    "Before the day",
    "phone",
    "Shifts: one tap puts it in your calendar.",
    "The shift waits under, Me. One tap, and it's in Riley's calendar.",
)
def shifts(t):
    p = t.phone
    t.tap(p, p.get_by_role("link", name="Me").last)
    p.wait_for_url("**/profile")
    t.tap(p, p.get_by_role("link", name="Shifts").first)
    p.wait_for_url("**/history")
    t.line(2)
    t.point(p, p.locator("a[href$='.ics']").first)


@off
def reminder(t):
    t.kept["shift"] = t.shift_of("Riley", PANTRY)


@beat(
    "Before the day",
    "phone",
    "Still coming? One tap tells the nonprofit.",
    "Still coming? An email asks, the day before. Yes, I'll be there. One tap, and the "
    "coordinator can relax.",
)
def coming(t):
    p = t.phone
    t.go(p, f"/shifts/{t.kept['shift']}/confirm")
    t.line(2)
    t.tap(p, p.get_by_role("button", name="Yes, I'll be there"))
    p.wait_for_url("**notice=confirmed**")


@beat(
    "Before the day",
    "phone",
    "Can't make it? Say so. It beats a no-show.",
    "Something came up? Say so, with a reason or without. It beats not showing up. But "
    "Riley's going, so: keep it.",
)
def cant(t):
    p = t.phone
    t.go(p, f"/shifts/{t.kept['shift']}/cancel")
    t.line(2)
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
    "If there's a background check",
    "phone",
    "The nonprofit's own check, with its own link.",
    "Some nonprofits run their own background check or training first. Riley gets their "
    "instructions and their link, right on the match. Causematch never sees the "
    "documents, or the result.",
)
def screening(t):
    p = t.phone
    t.show(p, p.get_by_text("to confirm your screening").first)
    t.line(2)
    t.hold(1.2)
    t.show(p, p.get_by_role("link", name="Start on example.org").first)


@off
def screened(t):
    o = t.hidden_pat
    t.go(o, "/org/inbox")
    o.get_by_role("link", name="Confirm screening").first.click()
    o.get_by_role("button", name="Confirm").click()
    o.wait_for_url("**notice=screened**")


@beat(
    "If there's a background check",
    "phone",
    "Confirmed once, and remembered.",
    "Once they confirm it, the shift is booked. And they won't ask Riley again.",
)
def screening_done(t):
    p = t.phone
    t.go(p, "/matches")
    t.show(p, p.get_by_text(PICKUPS).first)
    t.line(2)
    t.go(p, "/me/screenings")


@off
def after_shift(t):
    t.days_pass(t.kept["shift"])
    t.go(t.phone, "/history")


@beat(
    "Hours that count",
    "phone",
    "Send your hours. Only the nonprofit's yes makes them count.",
    "Shift done, boxes packed. Now, remember that box? Riley sends the hours, and only "
    "the nonprofit's yes makes them count.",
)
def send_hours(t):
    p = t.phone
    send = p.locator("form[action$='/hours'] button").first
    t.show(p, send)
    t.line(3)
    t.hold(0.6)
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
    "Confirmed hours become a certificate.",
    "And there's the yes. Three hours, confirmed. One more tap turns them into a "
    "certificate: the dates, the total, and who confirmed them.",
)
def certificate(t):
    p = t.phone
    t.point(p, p.get_by_text("3 hours").first)
    t.line(3)
    t.tap(p, p.get_by_role("button", name="Get a certificate").first)
    p.wait_for_url("**/hours/certificate/**")
    t.hold(1.8)
    t.show(p, p.get_by_text("Hours confirmed by").first)
    link = p.get_by_text("/check/").first.inner_text()
    t.kept["check"] = "/check/" + link.split("/check/")[1].split()[0]


@beat(
    "Hours that count",
    "phone",
    "Send your hours: for school, a job, CalFresh or Medi-Cal.",
    "So, where does it go? To a school, a job, or for benefits such as CalFresh and "
    "Medi-Cal. The page gives the steps. Many offices want a signature, so the message asking "
    "for one is already written. The school or the county decides what it accepts, so ask "
    "them first.",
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
    "Is it real? Anyone with the link can check.",
    "Is it real? Whoever receives it opens the link and sees for themselves. No sign-in.",
)
def check(t):
    g = t.guest
    g.mouse.move(960, 450)
    t.line(2)
    t.point(g, g.get_by_text("Total hours").first)


@beat(
    "Better picks, your rules",
    "phone",
    "Preferences: where, when, and what kind of work.",
    "Want better picks? Tell the app more. A second place, like work or school. The "
    "mornings you're free. Indoors or outdoors, alone or in a crowd.",
)
def prefs(t):
    p = t.phone
    t.go(p, "/me/preferences")
    t.line(3)
    t.show(p, p.get_by_text("Add a second place").first)
    t.line(4)
    t.show(p, p.locator("input[name=availability]").first.locator("xpath=.."))
    p.locator("label:has(input[value=sat_morning])").first.click()
    t.line(5)
    t.show(p, p.get_by_text("Indoors or outdoors").first)


@beat(
    "Better picks, your rules",
    "phone",
    "Last-minute calls: off, unless you turn them on.",
    "Like to save the day? Turn on last-minute calls, for when a nonprofit is suddenly "
    "short of hands. They're off until Riley says so, with a limit on emails a week.",
)
def last_minute(t):
    p = t.phone
    t.show(p, p.get_by_role("heading", name="Last-minute calls").first)
    t.line(2)
    t.tap(p, p.get_by_text("Tell me about last-minute calls").first)
    t.line(3)
    t.hold(1.5)
    t.tap(p, p.get_by_role("button", name="Save", exact=True).last)
    p.wait_for_url("**saved=1**")


@beat(
    "Better picks, your rules",
    "phone",
    "Nonprofits see your profile only after you like them.",
    "What do nonprofits see? A photo, a first name, a few words. And only after Riley "
    "likes one of their openings.",
)
def profile(t):
    p = t.phone
    t.go(p, "/me/profile")
    t.line(2)
    t.type_in(p, p.locator("textarea[name=bio]").first, "Happy to lift.", 45)
    t.line(3)
    t.show(p, p.get_by_text("Gardening", exact=True).first)
    p.get_by_text("Gardening", exact=True).first.click()


@beat(
    "Better picks, your rules",
    "phone",
    "Withdraw, report, block, or leave. Your call.",
    "And Riley stays in charge. Withdraw, report or block, from any match. Or delete the "
    "account, and the name, email and location go with it.",
)
def safety(t):
    p = t.phone
    t.go(p, "/matches")
    t.tap(p, p.locator("summary", has_text="More").first)
    t.line(2)
    for name in ("Withdraw", "Report", "Block"):
        t.point(p, p.get_by_role("link", name=name).first)
        t.hold(0.4)
    t.line(3)
    t.go(p, "/profile/delete")


tour.card(
    "outro",
    "In short",
    [
        ("One phone.", 56, "ink", 1),
        ("One match.", 56, "ink", 2),
        ("Three hours that count.", 56, "brand", 3),
    ],
    "One phone. One match. Three hours that count. Your turn: swipe right for good.",
)
