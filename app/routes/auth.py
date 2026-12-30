import hashlib
import hmac
import logging
import re
import time

from fasthtml.common import (
    H1,
    H2,
    H3,
    A,
    Button,
    Div,
    Form,
    Hidden,
    HttpHeader,
    Img,
    P,
    Redirect,
    Span,
    Title,
)
from fasthtml.common import Meta as HeadMeta
from monsterui.all import Alert, AlertT, TextPresets
from starlette.concurrency import run_in_threadpool

from app import data, notify, oauth, security
from app.auth import sign_in
from app.choices import AGES, CHANNELS
from app.config import (
    DEMO_PHONE,
    demo_address,
    demo_matches,
    is_preview,
    phone_hash_key,
    teens_on,
)
from app.forms import EMAIL, abuse_key, bad_request, query, str_form
from app.routes.matches import like_chosen
from app.routes.onboarding import quick_sign_up
from app.ui import (
    CALENDAR,
    CROSS,
    HEART,
    PEOPLE,
    PIN,
    Avatar,
    BigButton,
    CauseChip,
    DemoSignIn,
    Field,
    Icon,
    Meta,
    PrivacyFooter,
    Refusal,
    Router,
    SignInPage,
    TextInput,
    Wordmark,
    ZipForm,
    when,
)

ar = Router()
log = logging.getLogger("causematch")
# The demo seed's demo_volunteer, set by main.py (no route imports the demo seed): with
# config.demo_matches on, "Try it as a volunteer" signs in as a fresh copy of it
demo_volunteer = None

INTRO = "Causematch connects you with Los Angeles nonprofits that need a hand."
SUSPENDED = "This account can't sign in. Contact us if that is a mistake."
# Me's add-a-number on a preview: the fake code goes to the demo's fictional numbers only
# (config.demo_number)
PREVIEW_PHONES = "This preview uses demo numbers only, like (310) 555-0100."
# The same answer for every address: it never says whether an account holds it
SENT = "If we can sign you in or up with that address, a link is on its way."
BAD_EMAIL = "Enter your email address."
BAD_LINK = "That sign-in link has expired or was already used. Ask for a new one."
TOKEN_KEY = "volunteer_token"  # the link's token, between its GET and the button's POST
# The mailbox this browser last asked for a link to (both pages), as [keyed digest, unix
# time]: the session is signed, not encrypted, so the address itself is never kept in it
LINK_FOR = "link_for"
# Where this browser's visitor came from: the last valid /login?from= (choices.CHANNELS)
CHANNEL = "from"
NOT_ASKED = (
    "Did you ask for this link on another device? Then carry on. If someone sent it "
    "to you, don't."
)
SIGNED_IN = "This browser is signed in to another account. Continuing signs it out."


def _mailbox_digest(email):
    key = phone_hash_key().encode()
    return hmac.new(key, abuse_key(email).encode(), hashlib.sha256).hexdigest()[:32]


def asked_for(sess, email):
    """Remember that this browser asked for a link to this address (ConfirmPage), as a
    keyed digest of its mailbox and when."""
    sess[LINK_FOR] = [_mailbox_digest(email), int(time.time())]


def _asked(sess, email):
    """Whether this browser asked for a link to this address within a link's lifetime."""
    found = sess.get(LINK_FOR)
    if not (isinstance(found, list) and len(found) == 2):
        return False
    digest, at = found
    fresh = isinstance(at, int) and 0 <= time.time() - at <= data.TOKEN_MINUTES * 60
    return fresh and hmac.compare_digest(str(digest), _mailbox_digest(email))


def WishLines(wish, new):
    """(what the button of a like's link does, line by line, and its words). new: it also
    signs up, with what was typed, which is named here: whoever opens the link may not be
    who typed it."""
    cards, _ = data.browse(0, 0, only=wish["opening_id"])
    c = cards[0] if cards else None
    student = new and wish["age"] != "adult"
    # a demo hides a tester's like from its nonprofits (data._hidden_in_demo): never booked
    books = bool(c and c["booked"]) and not student and not demo_matches()
    if c and not c["call_id"]:
        books = books and wish["books"]
    what = (
        "That opening isn't available any more, but there are others."
        if not c
        else f"{c['title']}, {c['org']}, {when(c['starts_at'])}."
    )
    lines = [
        P(what, cls="font-bold text-ink"),
        P(c["booked"], cls="text-ink") if books else None,
        P(
            f"You're signing up as {wish['first_name']}, {dict(AGES)[wish['age']]}, "
            f"near {wish['zip']}. "
            "You agreed to the ",
            A("privacy policy", href="/privacy", cls="underline"),
            ".",
            cls="text-ink",
        )
        if new
        else None,
        P(
            f"We'll ask {wish['parent_email']} to say yes. After that you can like "
            "openings.",
            cls="text-ink",
        )
        if student
        else None,
    ]
    start = "Sign up" if new else "Sign in"
    end = "" if student or not c else " and book it" if books else " and like it"
    return [x for x in lines if x is not None], start + end


def ConfirmPage(action, email, sess, owner, wish=None):
    """An emailed link's confirm page (both sign-ins): the account it signs in to by
    address, and a warning when this browser didn't ask for the link or is signed in as
    someone else, since pressing the button on a link someone sent you would sign you in
    as them (login CSRF). owner: the profile id the link signs in to, None for a new one.
    Referrer-Policy same-origin, not no-referrer: under no-referrer a browser sends
    `Origin: null` with the button's POST, which security.Guard refuses."""
    warnings = [
        None if _asked(sess, email) else NOT_ASKED,
        SIGNED_IN if sess.get("uid") and sess.get("uid") != owner else None,
    ]
    profile = data.get_profile(owner) if owner else None
    new = not (profile and profile.onboarded_at)
    lines, button = WishLines(wish, new) if wish else ((), "Sign in")
    return HttpHeader("Referrer-Policy", "same-origin"), SignInPage(
        "One last tap" if wish else "Sign in to Causematch",
        *[Alert(w, cls=AlertT.warning) for w in warnings if w],
        *lines,
        Form(BigButton(button), action=action, method="post"),
        intro=email if wish else f"Sign in as {email}",
    )


def ProviderSignIn(for_org=False):
    """Continue with Apple, then Google: each when a provider serves it (app/oauth.py
    enabled_providers), under the emailed link, the page's one main action. for_org: the nonprofit sign-in's,
    for coordinators and admins."""
    providers = oauth.enabled_providers()
    if not providers:
        return None
    return Div(
        P("or", cls="text-center text-ink-muted"),
        *[
            A(
                f"Continue with {label}",
                href=f"/auth/{name}/start" + ("?for=org" if for_org else ""),
                cls="uk-btn uk-btn-default h-12 w-full",
            )
            for name, label in providers
        ],
        cls="flex flex-col gap-3",  # one button per line, apart: they never run together
    )


def LoginPage(email="", error=None):
    """/login: the emailed link, which signs a volunteer in or, for a new address, up;
    then Google and Apple when configured. A demo's shortcut sits apart, below."""
    return SignInPage(
        "Sign in",
        Form(
            Field(
                "Email",
                TextInput(
                    name="email",
                    value=email,
                    type="email",
                    inputmode="email",
                    autocomplete="email",
                    placeholder="you@example.com",
                    aria_label="Email",
                    required=True,
                ),
            ),
            BigButton("Email me a link"),
            P(
                "We email you a link to sign in, or to sign up if you're new. "
                "No password.",
                cls=TextPresets.muted_sm,
            ),
            action="/login/send",
            method="post",
            cls="space-y-4",
        ),
        ProviderSignIn(),
        error=error,
        intro=INTRO,
        aside=Div(
            Div(
                *[CauseChip(c.slug, c.label) for c in data.active_causes()],
                cls="flex flex-wrap justify-center gap-2",
            ),
            P(
                "Signing in for a nonprofit? ",
                A("Nonprofit sign in", href="/org/login", cls="text-brand font-bold"),
                cls="text-ink-muted",
            ),
            DemoSignIn(),
            cls="mt-8 space-y-6 text-center",
        ),
    )


STAGING_LINK = "Staging only: no email is sent here. Your sign-in link:"


def StagingLink(link):
    """The sign-in link on the page, on a preview with the fake emailer only
    (notify.staging_links); /org/login shows it too."""
    if not link:
        return None
    return P(
        STAGING_LINK + " ",
        A("Open your sign-in link", href=link, cls="text-brand font-bold"),
    )


def SentPage(email, link=None, form="/login", intro=None, aside=None, again=None):
    """ "Check your email", after the form (the same page for every address, so it never
    says whether an account holds it): the address it went to, a button that sends the link
    again to it (the same route, so the same limits), and the way back to the form. `form`:
    the sign-in page it came from, /org/login for nonprofits. again: (action, fields) of a
    form that sends more than the address (a like's, app/routes/browse.py)."""
    action, fields = again or (f"{form}/send", {"email": email})
    return SignInPage(
        "Check your email",
        P(email, cls="break-all text-center text-lg font-bold text-ink"),
        StagingLink(link),
        Form(
            *[Hidden(name=k, value=v) for k, v in fields.items()],
            Button(
                "Send it again",
                type="submit",
                cls="uk-btn uk-btn-default w-full h-12 text-lg",
            ),
            action=action,
            method="post",
        ),
        P(
            A(
                "Use another address",
                href=again[0] if again else form,
                cls="text-brand font-bold",
            ),
            cls="text-center",
        ),
        P(
            "Not there in a minute? Look in spam. "
            f"The link works once and expires in {data.TOKEN_MINUTES} minutes.",
            cls=TextPresets.muted_sm + " text-center",
        ),
        intro=intro or SENT,
        aside=aside,
    )


def PhonePicture():
    """A volunteer's phone on an opening, drawn with the deck card's own art and parts. No
    date, so it never looks out of date."""

    def round_mark(icon, cls):
        return Span(icon, cls="grid place-items-center rounded-full shadow-warm " + cls)

    return Div(
        Div(Wordmark(small=True), cls="origin-left scale-75 pb-1"),
        Div(
            Img(
                src="/static/img/causes/environment-parks.svg",
                alt="",
                cls="h-28 w-full object-cover",
            ),
            Div(
                CauseChip("environment-parks", "Environment & parks"),
                P(
                    "Garden planting day",
                    cls="font-display text-lg font-extrabold leading-snug text-ink",
                ),
                Meta(CALENDAR, "Saturday, 10 AM to 2 PM"),
                Meta(PIN, "18 min by car"),
                Meta(PEOPLE, "8 spots"),
                cls="space-y-2 p-4",
            ),
            cls="overflow-hidden rounded-3xl border border-line bg-white",
        ),
        Div(
            round_mark(Icon(CROSS, size=24), "h-14 w-14 bg-white text-ink-muted"),
            round_mark(
                Icon(HEART, size=28, filled=True), "h-16 w-16 bg-brand text-white"
            ),
            cls="flex items-center justify-center gap-8 pt-4",
        ),
        cls="absolute left-0 top-0 h-[33rem] w-72 overflow-hidden rounded-[2.5rem] "
        "border-8 border-ink bg-cream p-3 shadow-warm sm:left-14",
    )


def AnswerPicture():
    """The nonprofit's side of the same day: a volunteer waiting for an answer."""
    return Div(
        P("Waiting for you", cls="text-sm font-extrabold text-brand"),
        Div(
            Avatar("Jordan", None, "sm"),
            Div(
                P("Jordan R.", cls="font-bold leading-tight text-ink"),
                P("Garden planting day", cls="text-sm text-ink-muted"),
            ),
            cls="flex items-center gap-3",
        ),
        P("Retired teacher. Happy to drive and to garden.", cls="text-sm text-ink"),
        Div(
            Span(
                "Accept",
                cls="rounded-full bg-brand px-5 py-2 font-extrabold text-white",
            ),
            Span(
                "Decline",
                cls="text-sm font-semibold text-ink-muted underline underline-offset-4",
            ),
            cls="flex items-center justify-between pt-1",
        ),
        cls="absolute bottom-0 right-0 w-72 space-y-2 rounded-3xl border border-line "
        "bg-white p-5 shadow-warm",
    )


# what a nonprofit does here, in order
FOR_NONPROFITS = (
    (
        "Post what you need",
        "Say what, where and when. You see the card volunteers will see.",
    ),
    (
        "Choose who comes",
        "Read a short profile, then accept or decline. Chat once you've said yes.",
    ),
    (
        "Confirm their hours",
        "One tap after the shift. Volunteers can get a certificate for school or work.",
    ),
)


# What search results and shared links show; the only page meant for them.
FRONT_PAGE_TITLE = "Causematch: volunteer near you in Los Angeles County"
FRONT_PAGE_TEXT = (
    "Find volunteer openings close to home in Los Angeles County. Nonprofits choose who "
    "comes and confirm their hours. Look by ZIP code, no account needed."
)
FRONT_PAGE_HEAD = (
    Title(FRONT_PAGE_TITLE),
    HeadMeta(name="description", content=FRONT_PAGE_TEXT),
    HeadMeta(property="og:type", content="website"),
    HeadMeta(property="og:site_name", content="Causematch"),
    HeadMeta(property="og:title", content=FRONT_PAGE_TITLE),
    HeadMeta(property="og:description", content=FRONT_PAGE_TEXT),
    HeadMeta(
        property="og:image",
        content="https://slegroux.github.io/causematch/assets/hero.png",
    ),
    HeadMeta(name="twitter:card", content="summary_large_image"),
)


@ar("/welcome", methods=["GET"])
def welcome():
    """The front page, where "/" sends a signed-out visitor: what Causematch is, the
    volunteer's ZIP code or the nonprofit's sign-in, and a picture of both sides of a match (made
    up, and only a picture: nothing in it can be tapped or is read out)."""
    return *FRONT_PAGE_HEAD, Div(
        Div(Wordmark(), cls="py-5"),
        Div(
            Div(
                H1(
                    "Where LA's volunteers and nonprofits ",
                    Span("meet.", cls="text-brand"),
                    cls="cm-headline font-display font-black text-ink",
                ),
                P(
                    "Volunteers find openings close to home. Nonprofits choose who "
                    "comes, and confirm their hours.",
                    cls="mt-4 max-w-md text-lg text-ink-muted sm:text-xl",
                ),
                Div(
                    ZipForm(ask_students=teens_on()),
                    P(
                        "No account needed to look. Signed up already? ",
                        A("Sign in", href="/login", cls="font-bold text-brand-ink"),
                        cls="text-ink-muted",
                    ),
                    A(
                        "I'm with a nonprofit",
                        href="/org/login",
                        cls="uk-btn uk-btn-default h-14 w-full border-2 border-ink px-7 "
                        "text-lg sm:w-auto",
                    ),
                    cls="mt-7 space-y-4",
                ),
            ),
            Div(
                Div(
                    cls="absolute inset-x-0 bottom-6 top-10 rounded-[2.5rem] bg-brand-soft"
                ),
                PhonePicture(),
                AnswerPicture(),
                aria_hidden="true",
                cls="relative mx-auto h-[41rem] w-full max-w-md",
            ),
            cls="grid items-center gap-10 pb-12 pt-2 lg:grid-cols-2",
        ),
        Div(
            H2("For nonprofits", cls="font-display text-2xl font-extrabold text-ink"),
            Div(
                *[
                    Div(
                        H3(title, cls="text-lg font-extrabold text-ink"),
                        P(text, cls="mt-1 text-ink-muted"),
                    )
                    for title, text in FOR_NONPROFITS
                ],
                cls="mt-5 grid gap-6 sm:grid-cols-3",
            ),
            A(
                "Add your nonprofit",
                href="/org/claim",
                cls="uk-btn uk-btn-primary mt-6 h-12 px-7 text-lg",
            ),
            cls="border-t border-line pt-10",
        ),
        PrivacyFooter(),
        cls="mx-auto max-w-6xl px-5 pb-10",
    )


@ar("/login", methods=["GET"])
def login_page(req, sess):
    if (channel := query(req, "from")) in CHANNELS:
        sess[CHANNEL] = channel
    return LoginPage()


def _send_link(email, channel="", wish=None):
    """After the response (notify.after), so every address takes the same time to answer
    (data.volunteer_link_kind decides what is sent). (link, whether a preview may show
    it: not a staff address's, which /org/login shows), or (None, False) when nothing was
    sent."""
    kind = data.volunteer_link_kind(email)
    if kind == "sign-up" and not security.allow((security.SIGNUP_ALL, "all")):
        return None, False  # past the app-wide ceiling (logged by name): nothing sent
    try:
        if kind == "staff":  # the nonprofit sign-in's own link, as /org/login sends
            profile, _ = data.staff_by_email(email)
            token = data.create_login_token(profile.id)
            return notify.send_login_link(email, token), False
        if kind:
            token = data.create_email_token(email, channel, wish)
            return notify.send_volunteer_link(email, token, kind == "sign-up"), True
    except Exception as e:  # noqa: BLE001  nothing here may reach the user: it would reveal the account
        log.warning("sending a sign-in link failed: %s", type(e).__name__)
    return None, False


@ar("/login/send", methods=["POST"])
async def send(req, sess):
    form = await str_form(req)
    if form is None:
        return bad_request()
    return await run_in_threadpool(_sync_send, req, form, sess)


def _sync_send(req, form, sess):
    raw = form.get("email", "").strip()
    # not ASCII is refused before lowercasing, which would turn the Kelvin sign into a "k"
    if len(raw) > 254 or not raw.isascii() or not EMAIL.fullmatch(raw):
        return LoginPage(raw[:254], BAD_EMAIL)
    return link_sent(req, raw.lower(), sess)


def link_sent(req, email, sess, wish=None, again=None):
    """What a request for a volunteer's link to this (lowercased, valid) address answers:
    the "check your email" page, the link sent after the response (notify.after), under the
    link limits. Also a volunteer's Google or Apple sign-in's answer when its address is
    staff's (app/routes/oauth.py), and to a signed-out visitor's like (app/routes/browse.py:
    wish, again as create_email_token and SentPage take them). A page or the 429 response."""
    # every valid-shape address is counted, in the nonprofit link's own buckets, so a
    # refusal says nothing about the account and the two pages share one budget
    if not security.allow(*security.link_limits(req, email, notify.smtp_for(email))):
        return security.too_many()
    # with SMTP, a preview emails a real address's link (notify.StagingEmailer)
    staging = notify.staging_links() and not notify.real_mail_to(email)
    if is_preview() and not notify.staging_links() and not demo_address(email):
        # A preview with a real emailer for everyone stays demo-only, as /org/login
        # there: any other address gets the same answer and nothing is sent or shown
        return SentPage(email, again=again)
    asked_for(sess, email)
    channel = sess.get(CHANNEL, "")
    if staging:
        # Staging: nothing is emailed to this address, so the page shows the link, as
        # /org/login does (org_auth.link_sent). A staff address's goes to the fake
        # emailer only: one address, one role, so /login shows it no staff link.
        link, shown = _send_link(email, channel, wish)
        return SentPage(email, link if shown else None, again=again)
    notify.after(req, _send_link, email, channel, wish, limiter=notify.LINK_LIMITER)
    return SentPage(email, again=again)


@ar("/login/verify", methods=["GET"])
def confirm(req, sess):
    """Consumes nothing, so a mail scanner that fetches the link can't use it up: the
    token moves into the session and the browser comes back here without it, as on
    /org/login/verify, to ConfirmPage, which only peeks at it."""
    token = query(req, "token")
    if token:
        sess[TOKEN_KEY] = token[:200]
        return Redirect("/login/verify")
    _, email = data.peek_login_token(sess.get(TOKEN_KEY, ""))
    if not email:
        return HttpHeader("Referrer-Policy", "same-origin"), LoginPage(error=BAD_LINK)
    owner = data.email_sign_in_owner(email)
    wish = data.peek_wish(sess.get(TOKEN_KEY, ""))
    return ConfirmPage("/login/verify", email, sess, owner, wish)


@ar("/login/verify", methods=["POST"])
async def verify(req, sess):
    form = await str_form(req)
    if form is None:
        return bad_request()
    return await run_in_threadpool(_sync_verify, req, form, sess)


def _sync_verify(req, form, sess):
    """Uses the token up, then signs in the volunteer who signed up with its address, or
    creates them (data.volunteer_for_identity, as a first Google sign-in does): a deleted
    account's suspension and org blocks on the address come back. A link that carries a
    like then signs up with what was typed there, and sends the like."""
    token = sess.pop(TOKEN_KEY, "") or form.get("token", "")
    wish = data.peek_wish(token)
    email, channel = (
        data.consume_email_token(token) if 0 < len(token) <= 200 else (None, "")
    )
    # checked again: the address may have become staff's, or suspended, since it was sent
    if not email or data.volunteer_link_kind(email) not in ("sign-in", "sign-up"):
        return LoginPage(error=BAD_LINK)
    claims = oauth.Claims(
        provider=data.EMAIL_SIGN_IN,
        subject=email,
        email=email,
        email_verified=True,  # the link reached this mailbox
        given_name="",
        family_name="",
        picture_url="",
    )
    profile = data.get_profile(data.volunteer_for_identity(claims, channel=channel))
    if profile is None or profile.role != "volunteer":  # suspended by an admin
        sess.clear()
        return LoginPage(error=SUSPENDED)
    notify.prove(email, profile.id)  # the link reached this inbox (staging's real mail)
    signed_in = sign_in(sess, profile)
    if not wish:
        return signed_in
    parent = ""
    if not profile.onboarded_at:
        parent = quick_sign_up(req, profile.id, wish)
        if parent is None:
            return signed_in  # the whole form then says what is wrong
    return like_chosen(req, profile.id, wish, parent)


@ar("/login/demo", methods=["POST"])
async def demo_sign_in(req, sess):
    form = await str_form(req)
    student = form is not None and form.get("student") == "1"
    liked = form.get("opening_id", "") if form is not None else ""
    return await run_in_threadpool(_sync_demo_sign_in, req, sess, student, liked)


def _sync_demo_sign_in(req, sess, student, liked=""):
    """ "Try it as a volunteer" (config.demo_matches only; production answers 403): a fresh
    copy of the demo volunteer. Counted against the address's sign-in link limit, as the
    nonprofit's demo is, so it can't make copies in a loop. liked: the opening whose page
    (app/routes/browse.py) they came from, liked as they arrive."""
    if not (demo_matches() and demo_volunteer):
        return Refusal(403)
    if not security.allow(
        (security.DEMO_PER_IP, security.ip_subject(req)),
        (security.LINK_PER_IP, security.ip_subject(req)),
    ):
        return security.too_many()
    uid = demo_volunteer(DEMO_PHONE, student=student and teens_on())
    signed_in = sign_in(sess, data.get_profile(uid))
    if re.fullmatch(r"[0-9]{1,18}", liked):
        return like_chosen(
            req, uid, {"opening_id": int(liked), "call_id": None, "books": True}
        )
    return signed_in


@ar("/logout", methods=["POST"])
def logout(sess):
    profile = data.get_profile(sess["uid"]) if sess.get("uid") else None
    if profile:
        data.sign_out_everywhere(profile.id)  # open chat sockets and other tabs end too
    sess.clear()
    return Redirect(
        "/org/login"
        if profile and profile.role in ("coordinator", "admin")
        else "/login"
    )
