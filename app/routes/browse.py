"""Openings before signing up: a ZIP code lists what is near it, and a Like asks who you are.
The emailed link (app/routes/auth.py) then signs up and sends the like. Nothing typed here
makes an account: it travels with the link (data.create_email_token's wish) and goes with it.
"""

from fasthtml.common import (
    H1,
    H2,
    A,
    Button,
    Div,
    Form,
    Hidden,
    P,
    Redirect,
    Span,
)
from monsterui.all import AT, Alert, AlertT, LabelCheckboxX
from starlette.concurrency import run_in_threadpool

from app import counts, data, prefs, security
from app.choices import ADULT, AGES, MAX_MINUTES, ORIENTATION_SHORT, PROGRAMS
from app.config import teens_on
from app.forms import (
    EMAIL,
    HIDDEN_CHARS_MESSAGE,
    abuse_key,
    bad_request,
    hidden_chars,
    query,
    str_form,
)
from app.geo import zip_latlon
from app.routes.auth import BAD_EMAIL, link_sent
from app.routes.deck import (
    ORIENTATION_WORDS,
    PROGRAM_NOTE,
    SCREENING_CHIP,
    SCREENING_WORDS,
    CauseArt,
    WhyChip,
    place_line,
)
from app.routes.onboarding import (
    LA_ONLY,
    LIMITS,
    NO_CONSENT,
    NO_CONSENT_TEENS,
    TOO_YOUNG,
)
from app.ui import (
    BOOK,
    CALENDAR,
    CARD,
    HEART,
    PEOPLE,
    PIN,
    BigButton,
    Choice,
    DemoSignIn,
    EventLink,
    Field,
    Icon,
    Meta,
    PrivacyFooter,
    Router,
    TextInput,
    Wordmark,
    ZipForm,
    when,
)

ar = Router()

NEAR = "near"  # the session's ZIP code, as typed on the list
PROGRAM = "program"  # the session's benefit filter (choices.PROGRAMS), never an address
MINUTES = 30  # by car: the same reach a new volunteer's deck starts with
LA_CENTER = (34.05, -118.24)  # stands in until there is a ZIP; no distance is shown
GONE = "That opening isn't available any more. Here is what's open now."


def _near(sess):
    """(ZIP, point) of the visitor's last search, or (None, None)."""
    zip_code = sess.get(NEAR)
    point = zip_latlon(zip_code) if isinstance(zip_code, str) else None
    return (zip_code, point) if point else (None, None)


def _program(sess):
    slug = sess.get(PROGRAM)
    return slug if slug in dict(PROGRAMS) else None


def _allowed(req):
    return security.allow((security.BROWSE_PER_IP, security.ip_subject(req)))


def Page(*content, narrow=False):
    return Div(
        Div(
            A(
                Wordmark(small=True),
                href="/welcome",
                aria_label="Causematch, front page",
            ),
            A(
                "Sign in",
                href="/login",
                cls="inline-flex min-h-11 items-center font-bold text-brand-ink",
            ),
            cls="flex items-center justify-between py-4",
        ),
        *content,
        PrivacyFooter(),
        cls="mx-auto px-4 pb-10 " + ("max-w-md" if narrow else "max-w-5xl"),
    )


def Chips(c):
    orientation = ORIENTATION_SHORT.get(c["orientation"])
    return Div(
        *[WhyChip(w) for w in c["why"]],
        WhyChip({"text": f"Ages {c['min_age']} and up", "slug": None})
        if c["min_age"] < ADULT and teens_on()
        else None,
        WhyChip(SCREENING_CHIP) if c["screening"] else None,
        WhyChip({"text": orientation, "slug": None}) if orientation else None,
        cls="flex flex-wrap gap-1.5",
    )


def Facts(c):
    return Div(
        Meta(CALENDAR, when(c["starts_at"], c["duration_minutes"], sep=" · ")),
        Meta(PIN, place_line(c)),
        Meta(PEOPLE, f"{c['slots']} spot{'' if c['slots'] == 1 else 's'}"),
        cls="space-y-1",
    )


def Urgent(c):
    return (
        P(
            c["urgent"],
            cls="inline-flex self-start rounded-full bg-red-700 px-3 py-1 text-xs font-extrabold "
            "text-white",
        )
        if c["urgent"]
        else None
    )


def books(c):
    """Whether the button says it books: not where a student may be the one pressing it,
    since a student's like always waits for the nonprofit."""
    return bool(c["booked"]) and c["min_age"] >= ADULT


def LikeLink(c, students=False):
    """The Like of someone we don't know yet: a link to the short form."""
    return A(
        Icon(CALENDAR, size=20) if books(c) else Icon(HEART, size=20, filled=True),
        Span(BOOK if books(c) else "Like"),
        Span(f": {c['title']}", cls="sr-only"),
        href=f"/openings/{c['id']}" + "?students=1" * students,
        cls="uk-btn uk-btn-primary h-12 w-full gap-2 text-lg",
    )


def BrowseCard(c, students=False):
    return Div(
        CauseArt(c["slugs"][0]) if c["slugs"] else None,
        Div(
            Urgent(c),
            Chips(c),
            H2(
                c["title"],
                cls="font-display text-xl font-extrabold leading-tight text-ink",
            ),
            P(c["org"], cls="font-semibold text-ink-muted"),
            P(c["about"], cls="line-clamp-3 text-sm leading-snug text-ink")
            if c["about"]
            else None,
            Facts(c),
            Div(
                P(c["booked"], cls="mb-2 text-sm font-bold text-brand-ink")
                if c["booked"]
                else None,
                LikeLink(c, students),
                cls="mt-auto pt-2",
            ),
            cls="flex flex-1 flex-col gap-2 px-5 py-4",
        ),
        cls="cm-browse-card flex flex-col overflow-hidden " + CARD,
    )


def ProgramFilter(program, students):
    """One button per benefit program; pressing the one that is on shows everything again.
    A POST to the ZIP search's own address, so a server's log shows neither the choice nor
    that anyone made one."""
    return Form(
        Hidden(name="students", value="1") if students else None,
        P("Need hours for a benefit? Show only:", cls="font-bold text-ink"),
        Div(
            *[
                Button(
                    name,
                    type="submit",
                    name="program",
                    value="" if slug == program else slug,
                    aria_pressed="true" if slug == program else "false",
                    cls="uk-btn h-11 px-5 "
                    + ("uk-btn-primary" if slug == program else "uk-btn-default"),
                )
                for slug, name in PROGRAMS
            ],
            cls="mt-1.5 flex flex-wrap gap-2",
        ),
        P(PROGRAM_NOTE, cls="mt-1.5 max-w-md text-sm text-ink-muted")
        if program
        else None,
        action="/openings",
        method="post",
        cls="mt-3",
    )


def ListPage(zip_code, point, students=False, error=None, typed=None, program=None):
    """What is near the ZIP code, soonest first; past MINUTES away only when nothing is
    nearer. Without a ZIP code, the question alone."""
    ask = Div(
        ZipForm(typed if typed is not None else zip_code or "", students=students),
        P(error, role="alert", cls="mt-2 text-sm font-bold text-red-700")
        if error
        else None,
        cls="max-w-md",
    )
    if not point:
        return Page(
            H1(
                "Openings near you",
                cls="mb-4 font-display text-3xl font-extrabold text-ink",
            ),
            ask,
            DemoSignIn(),
            narrow=True,
        )
    cards, count = data.browse(*point, MINUTES, students, program=program)
    far = not cards
    if far:
        cards, count = data.browse(*point, None, students, program=program)
    who = " for high school students" if students else ""
    if program:
        who += f" from nonprofits that name {dict(PROGRAMS)[program]}"
    line = (
        f"Nothing{who} is open right now. Check back soon."
        if not cards
        else f"Nothing{who} within {MINUTES} minutes of {zip_code} yet. These are farther."
        if far
        else f"{count} opening{'' if count == 1 else 's'}{who} within {MINUTES} minutes "
        f"by car of {zip_code}, soonest first."
    )
    return Page(
        H1("Openings near you", cls="font-display text-3xl font-extrabold text-ink"),
        P(line, role="status", cls="mb-4 mt-1 text-ink-muted"),
        ask,
        P(
            A(
                "Show openings for every age"
                if students
                else "In high school? See yours",
                href="/openings" if students else "/openings?students=1",
                cls="inline-flex min-h-11 items-center font-bold text-brand-ink underline",
            ),
            cls="mt-2",
        )
        if teens_on()
        else None,
        ProgramFilter(program, students),
        Div(
            *[BrowseCard(c, students) for c in cards],
            cls="mt-4 grid gap-5 sm:grid-cols-2 lg:grid-cols-3",
        ),
        P(
            "Sign up to see them all.",
            cls="mt-6 text-center text-ink-muted",
        )
        if count > len(cards)
        else None,
        Div(DemoSignIn(), cls="mx-auto max-w-md"),
    )


@ar("/openings", methods=["GET"])
def openings_page(req, sess):
    if sess.get("uid"):
        return Redirect("/deck")
    if not _allowed(req):
        return security.too_many()
    zip_code, point = _near(sess)
    return ListPage(
        zip_code,
        point,
        students=query(req, "students") == "1" and teens_on(),
        error=GONE if query(req, "gone") == "1" else None,
        program=_program(sess),
    )


@ar("/openings", methods=["POST"])
async def openings_search(req, sess):
    """The ZIP code, or the benefit filter's choice, goes into the visitor's own session,
    never into an address."""
    form = await str_form(req)
    if form is None:
        return bad_request()
    students = form.get("students") == "1" and teens_on()
    if "program" in form:
        if form["program"] not in ("", *dict(PROGRAMS)):
            return bad_request()
        sess[PROGRAM] = form["program"]
    else:
        typed = form.get("zip", "").strip()[:20]
        if error := zip_error(typed):
            return ListPage(None, None, students, error, typed)
        sess[NEAR] = typed
        counts.add(counts.ZIP_SEARCH)  # that there was one, never the ZIP code
    return Redirect("/openings?students=1" if students else "/openings")


def zip_error(typed):
    if not prefs.as_zip(typed):
        return prefs.FIVE_DIGITS
    return None if zip_latlon(typed) else f"{LA_ONLY}. Try another ZIP code."


def YourAge(said):
    """What a student reads on an opening their age can't join, and the way to theirs."""
    return Div(
        P(said, cls="font-bold text-ink"),
        A(
            "See openings for students",
            href="/openings?students=1",
            cls="uk-btn uk-btn-primary h-12 w-full text-lg",
        ),
        cls="space-y-3 rounded-2xl bg-sand p-4",
    )


def JoinPage(c, f, zip_known, error=None, students=False, age_error=None):
    """The opening whole, then the few things a like needs from someone new. students:
    they came from the students' list. age_error: why this age can't join it."""
    adults_only = c["min_age"] >= ADULT
    return Page(
        A(
            "← Openings for high school students" if students else "← All openings",
            href="/openings" + "?students=1" * students,
            cls="inline-flex min-h-11 items-center font-bold text-brand-ink",
        ),
        Div(
            Urgent(c),
            Chips(c),
            H1(
                c["title"],
                cls="font-display text-2xl font-extrabold leading-tight text-ink",
            ),
            P(c["org"], cls="font-semibold text-ink-muted"),
            Facts(c),
            P(c["about"], cls="whitespace-pre-line text-ink") if c["about"] else None,
            P(ORIENTATION_WORDS[c["orientation"]], cls="text-sm font-semibold text-ink")
            if c["orientation"] in ORIENTATION_WORDS
            else None,
            P(SCREENING_WORDS[c["screening"]], cls="text-sm font-semibold text-ink")
            if c["screening"] in SCREENING_WORDS
            else None,
            EventLink(c["event_url"], "-my-2"),
            cls="space-y-2 p-5 " + CARD,
        ),
        Form(
            H2(
                "Tell them who's coming"
                if books(c)
                else "Like it? Tell them who's coming",
                cls="text-xl font-extrabold text-ink",
            ),
            Alert(error, cls=AlertT.error) if error else None,
            Div(YourAge(age_error), role="alert") if age_error else None,
            Hidden(name="students", value="1") if students else None,
            Field(
                "First name",
                TextInput(
                    name="first_name",
                    value=f.get("first_name", ""),
                    autocomplete="given-name",
                    maxlength=str(LIMITS["first_name"]),
                    required=True,
                ),
            ),
            Field("How old are you?", Choice("age", AGES, f.get("age", "")))
            if teens_on()
            else None,
            # shown once an age under 18 is picked (static/theme.css)
            Div(
                YourAge("In high school? This one is for 18 and over."), cls="cm-parent"
            )
            if teens_on() and adults_only and not age_error
            else None,
            Div(
                Field(
                    "Your parent's or guardian's email",
                    TextInput(
                        name="parent_email",
                        type="email",
                        value=f.get("parent_email", ""),
                        autocomplete="off",
                    ),
                ),
                P(
                    "We'll ask them to say yes first. Then you can like openings.",
                    cls="text-sm text-ink-muted",
                ),
                cls="cm-parent space-y-2",
            )
            if teens_on() and not adults_only
            else None,
            Field(
                "Your email",
                TextInput(
                    name="email",
                    type="email",
                    inputmode="email",
                    value=f.get("email", ""),
                    autocomplete="email",
                    required=True,
                ),
            ),
            Hidden(name="zip", value=f["zip"])
            if zip_known
            else Field(
                "Your ZIP code",
                TextInput(
                    name="zip",
                    value=f.get("zip", ""),
                    inputmode="numeric",
                    autocomplete="postal-code",
                    maxlength="5",
                    required=True,
                ),
            ),
            Hidden(name="call_id", value=str(c["call_id"])) if c["call_id"] else None,
            Hidden(name="books", value="1")
            if c["booked"] and not c["call_id"]
            else None,
            LabelCheckboxX(
                Span(
                    "I agree to the "
                    if teens_on()
                    else "I'm 18 or older and I agree to the ",
                    A("privacy policy", href="/privacy", cls=AT.muted),
                ),
                name="consent",
                value="1",
                checked=f.get("consent") == "1",
                required=True,
            ),
            P(c["booked"], cls="text-sm font-bold text-brand-ink")
            if c["booked"]
            else None,
            BigButton(BOOK if books(c) else "Like"),
            P(
                "We email you a link to confirm it's you"
                + (": nothing is booked until you open it" if books(c) else "")
                + ". No password. Already signed up? Use the same email.",
                cls="text-sm text-ink-muted",
            ),
            action=f"/openings/{c['id']}",
            method="post",
            cls="mt-6 space-y-4",
        ),
        DemoSignIn(opening_id=c["id"]),
        narrow=True,
    )


def _card(opening_id, point):
    """The opening's public card, or None once it is closed, full, past or hidden."""
    cards, _ = data.browse(*(point or LA_CENTER), only=opening_id)
    if not cards:
        return None
    if not point:  # nothing to measure a distance from
        cards[0]["travel_short"] = cards[0]["distance"] = None
    return cards[0]


@ar("/openings/{opening_id}", methods=["GET"])
def join_page(req, sess, opening_id: int):
    """One opening, for anyone: a nonprofit can send this address around (its Copy link).
    A signed-in volunteer gets its card in their deck; staff the page everyone sees."""
    me = data.get_profile(sess["uid"]) if sess.get("uid") else None
    if me and me.role == "volunteer":
        return Redirect(
            f"/deck?card={opening_id}&shared=1" if opening_id > 0 else "/deck"
        )
    if not _allowed(req):
        return security.too_many()
    zip_code, point = _near(sess)
    c = _card(opening_id, point)
    if not c:
        return Redirect("/openings?gone=1")
    students = query(req, "students") == "1" and teens_on()
    return JoinPage(c, {"zip": zip_code or ""}, bool(zip_code), students=students)


@ar("/openings/{opening_id}", methods=["POST"])
async def join(req, sess, opening_id: int):
    form = await str_form(req)
    if form is None:
        return bad_request()
    return await run_in_threadpool(_sync_join, req, sess, opening_id, form)


def _sync_join(req, sess, opening_id, form):
    """Checks the answers, then emails the link (auth.link_sent, under its limits) with
    them. The answer is the same whether or not the address has an account."""
    if not _allowed(req):
        return security.too_many()
    keys = (
        "first_name",
        "age",
        "parent_email",
        "email",
        "zip",
        "consent",
        "call_id",
        "books",
    )
    f = {k: form.get(k, "").strip()[:254] for k in keys}
    raw_email = form.get("email", "").strip()
    zip_known = _near(sess)[0] == f["zip"] and bool(f["zip"])
    students = form.get("students") == "1" and teens_on()
    c = _card(opening_id, zip_latlon(f["zip"]))
    if not c:
        return Redirect("/openings?gone=1")

    def fail(msg):
        return JoinPage(c, f, zip_known, msg, students)

    if not f["first_name"]:
        return fail("Please enter your first name.")
    if len(f["first_name"]) > LIMITS["first_name"]:
        return fail("One of your answers is too long. Please shorten it.")
    if hidden_chars(f["first_name"]):
        return fail(HIDDEN_CHARS_MESSAGE)
    if (
        len(raw_email) > 254
        or not raw_email.isascii()
        or not EMAIL.fullmatch(raw_email)
    ):
        return fail(BAD_EMAIL)
    email = raw_email.lower()
    age = f["age"] if teens_on() else "adult"
    if age == "under":
        return fail(TOO_YOUNG)
    if age not in dict(AGES):
        return fail("Please tell us how old you are.")
    # before the parent's email: there is none to give for an opening they can't join
    if not data.open_to_age(opening_id, age):
        said = f"This one is for {c['min_age']} and over."
        return JoinPage(c, f, zip_known, students=students, age_error=said)
    parent = ""
    if age != "adult":
        parent = f["parent_email"].lower()
        if not EMAIL.fullmatch(parent):
            return fail("Please give your parent's or guardian's email address.")
        if abuse_key(parent) == abuse_key(email):
            return fail("Your parent's or guardian's email has to be their own.")
    if error := zip_error(f["zip"]):
        zip_known = False
        return fail(error)
    if f["consent"] != "1":
        return fail(NO_CONSENT_TEENS if teens_on() else NO_CONSENT)
    sess[NEAR] = f["zip"]
    wish = {
        "opening_id": opening_id,
        "call_id": c["call_id"] if f["call_id"] == str(c["call_id"]) else None,
        "books": f["books"] == "1",
        "first_name": f["first_name"],
        "age": age,
        "parent_email": parent,
        "zip": f["zip"],
        # their deck reaches at least as far as the opening they liked; 0: any distance
        "minutes": next(
            (m for m, _ in MAX_MINUTES if m >= max(MINUTES, c["minutes"] or 0)), 0
        ),
    }
    # "Send it again" posts the same answers here
    again = {**f, "email": email, "consent": "1"}
    return link_sent(req, email, sess, wish, (f"/openings/{opening_id}", again))
