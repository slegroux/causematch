"""The high school tour: Jamie signs up on a phone, a parent says yes on a laptop, and
Pat's food pantry books the first shift. Only while students are on (CAUSEMATCH_TEENS), so
it isn't one of the website's tours."""

import re

from tours import PAT, Tour

tour = Tour()
tour.students = True
beat, off = tour.beat, tour.off
SATURDAY = "Student Saturday at the pantry"
PARENT = "morgan@example.org"
AS_PARENT = {"role": "Parent", "url": "causematch / your child and Causematch"}


tour.card(
    "title",
    "Meet Jamie",
    [
        ("Jamie is 16.", 56, "ink", 1),
        ("Forty service hours. Due in June.", 56, "ink", 2),
        ("So who says yes first?", 56, "brand", 4),
        ("The real app, with invented people and nonprofits", 22, "muted", 1),
    ],
    "Jamie is sixteen. Forty service hours, due in June. Plenty of nonprofits would love "
    "the help. But at sixteen, somebody else has to say yes first.",
)


@off
def door(t):
    t.sign_in(t.phone, "jamie@example.org", "/login")
    t.phone.wait_for_url("**/onboarding")


@beat(
    "Signing up",
    "phone",
    "An age group, never a date of birth.",
    "Jamie signs up in the same app as everyone else. One extra question: how old are "
    "you? An age group is enough. No date of birth.",
)
def age(t):
    p = t.phone
    t.type_in(p, p.locator("input[name=first_name]"), "Jamie", 80)
    t.line(2)
    pick = p.locator("select[name=age]")
    t.show(p, pick)
    t.hold(0.6)
    pick.select_option("16-17")


@beat(
    "Signing up",
    "phone",
    "A parent's or guardian's email.",
    "And one more thing: a parent's email. Not Jamie's other email. We check for that.",
)
def parent_email(t):
    p = t.phone
    t.type_in(p, p.locator("input[name=parent_email]"), PARENT, 60)


@beat(
    "Signing up",
    "phone",
    "Look around now. Liking waits for a yes.",
    "Jamie can look around right away, and sees only openings that welcome sixteen year "
    "olds. But tap the heart, and the app says: ask your parent first.",
)
def waiting(t):
    p = t.phone
    p.get_by_label("Neighborhood or ZIP").fill("Palms")
    t.tap(p, p.locator("label:has(input[name='cause_food-insecurity'][value=love])"))
    t.tap(p, p.locator("input[name=consent]"))
    t.tap(p, p.get_by_role("button", name="Start swiping"))
    p.wait_for_url("**/deck")
    t.point(p, p.get_by_text("Waiting for your parent or guardian").first)
    t.line(2)
    t.tap(p, p.get_by_role("button", name="Like").first)
    p.get_by_text("once your parent or guardian says yes").first.wait_for()


@off
def parent_opens(t):
    t.kept["link"] = re.findall(r"/parent/[\w-]+", t.log.read_text())[-1]
    t.go(t.guest, t.kept["link"])


@beat(
    "A parent says yes",
    "guest",
    "One emailed link. No account, no app.",
    "Meanwhile, Morgan, Jamie's parent, opens one email. No account and no app to "
    "install. Just a plain page that says what a yes means.",
    **AS_PARENT,
)
def parent_reads(t):
    p = t.guest
    t.line(2)
    t.point(p, p.get_by_text("What you're agreeing to"))
    t.line(3)
    t.point(p, p.get_by_text("You get a copy of every chat message").first)


@beat(
    "A parent says yes",
    "guest",
    "A full name, a tick, and it's done. Change your mind any time.",
    "A copy of every chat message. An email about every shift. Morgan types a full name, "
    "ticks the box, and agrees. And every email carries a way to take it back.",
    **AS_PARENT,
)
def parent_agrees(t):
    p = t.guest
    t.line(3)
    t.type_in(p, p.locator("input[name=name]"), "Morgan Avery", 50)
    t.tap(p, p.locator("input[name=guardian]"))
    t.tap(p, p.get_by_role("button", name="I agree", exact=True))
    p.get_by_text("You agreed that Jamie").wait_for()
    t.line(4)
    t.point(p, p.get_by_role("button", name="Withdraw my permission"))


@off
def find_it(t):
    t.sign_in(t.org, PAT)
    t.kept["id"] = t.opening("Sample: " + SATURDAY)
    t.go(t.phone, f"/deck?card={t.kept['id']}")


@beat(
    "The first shift",
    "phone",
    "Now the heart works.",
    "Now the heart works. And look at this one: a Saturday at the pantry, made for high "
    "school students. Jamie taps.",
)
def like(t):
    p = t.phone
    t.line(2)
    t.point(p, p.locator("[data-swipe-card]").first.get_by_text(SATURDAY).first)
    t.line(3)
    t.tap(p, p.get_by_role("button", name="Like").first)
    p.wait_for_url("**/onboarding/more**")


@off
def pat_looks(t):
    t.go(t.org, "/org/openings/new")


@beat(
    "The nonprofit's side",
    "org",
    "The nonprofit decides who can come: 18, 16 or 14 and over.",
    "How did it get there? Pat, at the pantry, chose who can come: eighteen and over, "
    "sixteen, or fourteen. Under eighteen, Pat also confirms how students are looked "
    "after. An adult leads, and nobody is left alone with one adult.",
)
def post_age(t):
    p = t.org
    pick = p.locator("select[name=min_age]")
    t.show(p, pick)
    t.line(2)
    t.hold(1.5)
    pick.select_option("14")
    t.line(3)
    t.show(p, p.get_by_text("I confirm an adult leads").first)


@off
def pat_inbox(t):
    t.go(t.org, "/org/inbox")


@beat(
    "The nonprofit's side",
    "org",
    "The age group and “Parent agreed”, before saying yes.",
    "In the inbox, Pat sees Jamie's age group, and that a parent agreed. Never the "
    "parent's email. Pat says yes.",
)
def inbox(t):
    p = t.org
    card = t.waiting(p, "Jamie", SATURDAY)
    t.show(p, card.get_by_text("Parent agreed").first)
    t.line(3)
    t.tap(p, card.get_by_role("button", name="Accept"))
    p.wait_for_url("**accepted**")


@beat(
    "The nonprofit's side",
    "org",
    "The shift waits for the pantry's own signed permission form.",
    "One last check. The shift isn't booked until Pat has the pantry's own permission "
    "form, signed by the parent. The paper stays with the pantry. Got it? Confirm, and "
    "the shift is booked.",
)
def form(t):
    p = t.org
    ask = p.get_by_role("link", name="Confirm permission form").first
    t.show(p, ask)
    t.line(4)
    t.tap(p, ask)
    t.line(5)
    t.tap(p, p.get_by_role("button", name="Confirm", exact=True))
    p.wait_for_url("**notice=screened**")


@off
def open_chat(t):
    p = t.phone
    t.go(p, "/matches")
    p.locator("a[href^='/chat/']").first.click()
    p.wait_for_url("**/chat/**")


@beat(
    "The first shift",
    "phone",
    "Everyone in the chat knows a parent gets a copy.",
    "On Jamie's phone: booked. There's a chat with the pantry, and it says, right at the "
    "top, that a parent gets a copy. No surprises, for anyone.",
)
def chat(t):
    p = t.phone
    t.line(2)
    t.point(p, p.get_by_text("A parent or guardian gets a copy").first)


tour.card(
    "outro",
    "One down",
    [
        ("Three hours. Thirty-seven to go.", 56, "ink", 1),
        ("Same app. One extra yes.", 56, "brand", 2),
        ("Being tested. Not open to students yet.", 26, "muted", 3),
    ],
    "Three hours booked, thirty-seven to go. The same app, with one extra yes. We're still "
    "testing this part, so it isn't open to students yet.",
)
