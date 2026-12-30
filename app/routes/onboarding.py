import logging
import re

import httpx
from fasthtml.common import (
    H1,
    A,
    Datalist,
    Div,
    Form,
    Option,
    P,
    Redirect,
    Script,
    Span,
)
from monsterui.all import AT, Alert, AlertT, Button, ButtonT, Container, LabelCheckboxX
from starlette.concurrency import run_in_threadpool

from app import data, match, oauth, photos, prefs
from app.choices import AGES, ANY_DISTANCE_KM
from app.config import teens_on
from app.forms import (
    EMAIL,
    HIDDEN_CHARS_MESSAGE,
    bad_request,
    hidden_chars,
    query,
    str_form,
)
from app.geo import neighborhoods, shown_point, zip_latlon, zip_neighborhood
from app.routes.prefs import (
    CauseRow,
    PlaceFields,
    ProofOfHours,
    Section,
    last_name_error,
)
from app.routes.teens import ask_parent
from app.ui import (
    TITLE,
    BigButton,
    Choice,
    Field,
    Router,
    TextInput,
    VolunteerShell,
    like_sent,
)

ar = Router()
log = logging.getLogger("causematch")

NO_CONSENT = (
    "Please confirm you're 18 or older and agree to the privacy policy to continue."
)
NO_CONSENT_TEENS = "Please agree to the privacy policy to continue."
TOO_YOUNG = (
    "Causematch is for ages 14 and up. Your school, library or a parent can help you find "
    "volunteering for your age."
)
LA_ONLY = "Causematch is only in Los Angeles County for now"
NO_PLACE = (
    "Tell us where you'll help from: a neighborhood, a ZIP code or your location."
)

VOLUNTEERED = [("yes", "Yes"), ("no", "No")]
# Longest accepted value per free-text field.
LIMITS = {"first_name": 80}
INTRO = (
    "Tell us what you care about, where and when, then swipe through openings near "
    "you. When you like one and the nonprofit says yes too, you're matched. Your free "
    "times, email and the rest you can set later in Me."
)
# The Home place as onboarding starts it: by car, within 30 minutes
HOME = {
    "label": "Home",
    "where": "",
    "lat": "",
    "lon": "",
    "mode": "car",
    "minutes": "30",
}


def OnboardingForm(f=None, error=None, google_photo=False):
    """google_photo: the sign-in brought a Google picture, offered here unticked."""
    f = f or {}
    return Container(
        H1("Welcome to Causematch", cls=TITLE),
        P(INTRO, cls="-mt-2 mb-4 text-sm text-ink-muted"),
        Alert(error, cls=AlertT.error + " mb-4") if error else None,
        Form(
            Section(
                "About you",
                None,
                Field(
                    "First name",
                    TextInput(
                        name="first_name",
                        value=f.get("first_name", ""),
                        autocomplete="given-name",
                        autofocus=True,  # typing starts at once: no tap to focus it
                        required=True,
                    ),
                ),
                LabelCheckboxX(
                    "Use my Google photo",
                    name="google_photo",
                    value="1",
                    checked=bool(f.get("google_photo")),
                )
                if google_photo
                else None,
                Field("How old are you?", Choice("age", AGES, f.get("age", "")))
                if teens_on()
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
                        "We'll ask them to say yes before you can join anything. They also "
                        "hear when a shift is booked or cancelled.",
                        cls="text-sm text-ink-muted",
                    ),
                    cls="cm-parent space-y-2",
                )
                if teens_on()
                else None,
            ),
            Section(
                "Where",
                "Where you'll help from, and how far you'd go. Nonprofits you like see only the neighborhood.",
                PlaceFields(0, f.get("place", HOME), named=False),
                Datalist(*[Option(value=n) for n in neighborhoods()], id="la-areas"),
            ),
            Section(
                "What",
                "Love ranks first. Not for me hides every opening for that cause.",
                *[
                    CauseRow(c, f.get("causes", {}).get(c.slug, prefs.OPEN))
                    for c in data.active_causes()
                ],
                *ProofOfHours(
                    {
                        "verified_hours": f.get("verified_hours", ""),
                        "last_name": f.get("last_name", ""),
                    }
                ),
            ),
            # the consent and the button share the sticky bar: both are always in reach
            Div(
                LabelCheckboxX(
                    Span(
                        "I agree to the "
                        if teens_on()
                        else "I'm 18 or older and I agree to the ",
                        A("privacy policy", href="/privacy", cls=AT.muted),
                    ),
                    name="consent",
                    value="1",
                    checked=bool(f.get("consent")),
                ),
                P(error, cls="text-sm font-bold text-brand-ink") if error else None,
                BigButton("Start swiping"),
                cls="cm-savebar z-20 -mx-1 space-y-2 bg-cream px-1 py-3",
            ),
            action="/onboarding",
            method="post",
            cls="space-y-4",
        ),
        Script(src="/static/geo.js", defer=True),
        cls="max-w-md pb-8",
    )


@ar("/onboarding", methods=["GET"])
def onboarding_page(req, sess):
    p = data.get_profile(req.scope["uid"])
    if p.onboarded_at:
        return Redirect("/deck")
    # a Google sign-in's given name
    return OnboardingForm(
        {"first_name": p.display_name or ""},
        google_photo=bool(sess.get("oauth_picture")),
    )


@ar("/onboarding", methods=["POST"])
async def onboarding_save(req, sess):
    form = await str_form(req)
    if form is None:
        return bad_request()
    return await run_in_threadpool(_sync_onboarding_save, req, form, sess)


def _import_google_photo(uid, url):
    """Onboarding's "Use my Google photo": fetched, then re-encoded and stored as an upload
    is. A failure only means no photo yet: Me can add one."""
    try:
        data.set_volunteer_photo(uid, photos.process(oauth.fetch_picture(url)))
    except (photos.BadPhoto, photos.Busy, httpx.HTTPError) as e:
        log.warning("importing a Google photo failed: %s", type(e).__name__)


def _sync_onboarding_save(req, form, sess):
    me = data.get_profile(req.scope["uid"])
    if me.onboarded_at:
        return Redirect("/deck")  # later edits go through /me/preferences, /me/profile
    picture = sess.get("oauth_picture")
    text = lambda k: form.get(k, "").strip()
    active = [c.slug for c in data.active_causes()]
    posted = {k: form.get(f"place1_{k}", v) for k, v in HOME.items() if k != "label"}
    shown_lat, shown_lon = shown_point(posted["lat"], posted["lon"])
    f = {
        **{k: text(k) for k in LIMITS},
        "place": {**HOME, **posted, "lat": shown_lat, "lon": shown_lon},
        "causes": {s: form.get(f"cause_{s}") for s in active if form.get(f"cause_{s}")},
        "last_name": text("last_name"),
        "verified_hours": "only" if form.get("verified_hours") == "only" else "",
        "consent": form.get("consent"),
        "google_photo": form.get("google_photo"),
        "age": text("age"),
        "parent_email": text("parent_email").lower(),
    }

    def fail(msg):
        return OnboardingForm(f, msg, google_photo=bool(picture))

    if f["consent"] != "1":  # one box records both: 18 or older, and the privacy policy
        return fail(NO_CONSENT_TEENS if teens_on() else NO_CONSENT)
    teen = None
    if not teens_on() and f["age"] not in ("", "adult"):
        # a page opened before students were turned off: never an adult by default
        return fail(NO_CONSENT)
    if teens_on():
        if f["age"] == "under":
            return fail(TOO_YOUNG)
        if f["age"] not in dict(AGES):
            return fail("Please tell us how old you are.")
        if f["age"] != "adult":
            if not EMAIL.fullmatch(f["parent_email"]) or len(f["parent_email"]) > 254:
                return fail("Please give your parent's or guardian's email address.")
            teen = (f["age"], f["parent_email"])
    if any(len(f[k]) > n for k, n in LIMITS.items()):
        return fail("One of your answers is too long. Please shorten it.")
    if any(hidden_chars(f[k]) for k in LIMITS):
        return fail(HIDDEN_CHARS_MESSAGE)
    if not f["first_name"]:
        return fail("Please enter your first name.")
    if error := last_name_error(f["last_name"], f["verified_hours"] == "only"):
        return fail(error)
    where = " ".join(posted["where"].split())
    if not where:
        return fail(NO_PLACE)
    typed_zip = prefs.as_zip(where)
    if typed_zip == "":
        return fail(prefs.FIVE_DIGITS)
    if typed_zip and not zip_latlon(typed_zip):
        return fail(LA_ONLY)
    place, error = prefs.resolve_place({**posted, "label": "Home"}, None, 0)
    if error:
        return fail(error)
    if not set(f["causes"].values()) <= {v for v, _ in prefs.CAUSE_STATES}:
        return fail(prefs.UNRECOGNIZED)
    if not {prefs.LOVE, prefs.OPEN} & set(f["causes"].values()):
        return fail("Please pick at least one cause you love or are open to.")
    reach = match.reach_km(place["mode"], place["max_minutes"])
    if typed_zip:
        area = zip_neighborhood(typed_zip) or ""
    else:  # a listed neighborhood as listed; a device location names none
        area = "" if where == prefs.MY_LOCATION else place["area"]
    try:
        data.save_onboarding(
            req.scope["uid"],
            display_name=f["first_name"],
            email=me.email or "",  # a Google sign-in's verified address
            neighborhood=me.neighborhood
            or area,  # what nonprofits see; never overwritten
            # the Home place, also as the profile's point and radius (metrics, old readers)
            lat=place["lat"],
            lon=place["lon"],
            radius_km=round(reach) if reach else ANY_DISTANCE_KM,
            causes=prefs.picked(f["causes"]),
            cause_prefs=f["causes"],
            place=place,
            last_name=f["last_name"],
            verified_hours=f["verified_hours"],
            teen=teen,
        )
    except ValueError as e:  # the student's own address as the parent's
        return fail(str(e))
    asked = not teen or ask_parent(req, req.scope["uid"])
    if picture and f["google_photo"] == "1":
        _import_google_photo(req.scope["uid"], picture)
    sess.pop("oauth_picture", None)
    return Redirect("/deck" if asked else "/deck?parent=wait")


def quick_sign_up(req, uid, wish):
    """The sign-up a like's link carries (app/routes/browse.py checked the answers): a name,
    an age and a ZIP code. The rest starts as this form's own defaults, and Me changes it:
    every cause open, 30 minutes by car (more when the opening is farther). None when it
    can't be saved, else the deck's parent notice to show ("" for none)."""
    place, error = prefs.resolve_place(
        {**HOME, "where": wish["zip"], "minutes": str(wish["minutes"])}, None, 0
    )
    if error or not place:
        return None
    causes = {c.slug: prefs.OPEN for c in data.active_causes()}
    teen = None if wish["age"] == "adult" else (wish["age"], wish["parent_email"])
    try:
        data.save_onboarding(
            uid,
            display_name=wish["first_name"],
            email=data.get_profile(uid).email or "",
            neighborhood=zip_neighborhood(wish["zip"]) or "",
            lat=place["lat"],
            lon=place["lon"],
            radius_km=round(match.reach_km(place["mode"], place["max_minutes"]) or 0)
            or ANY_DISTANCE_KM,
            causes=prefs.picked(causes),
            cause_prefs=causes,
            place=place,
            teen=teen,
        )
    except ValueError:  # students are off now, or this parent already said no
        return None
    return "" if not teen or ask_parent(req, uid) else "wait"


# --- the one optional card after the first Like ---------------------------------------------

# Written to volunteered_last_year once the card has been shown, so it isn't asked twice.
# Nothing reads that column, and heard_from is left untouched.
SKIPPED = "skipped"


def MoreCard(uid, org=None, error=None, booking=False):
    """org: the nonprofit the first like went to, confirmed at the top. booking: as
    like_sent takes it."""
    return VolunteerShell(
        "openings",
        Alert(like_sent(org, uid, booking), cls=AlertT.success + " mb-4")
        if org
        else None,
        H1("One quick question", cls=TITLE),
        P(
            "Optional. It helps us see who Causematch reaches.",
            cls="-mt-2 text-sm text-ink-muted",
        ),
        Alert(error, cls=AlertT.error + " mb-4") if error else None,
        Form(
            Field(
                "Have you volunteered in the last 12 months?",
                Choice("volunteered_last_year", VOLUNTEERED),
            ),
            BigButton("Save"),
            Button("Skip", name="skip", value="1", cls=ButtonT.ghost + " w-full"),
            action="/onboarding/more",
            method="post",
            cls="space-y-4",
        ),
        uid=uid,
    )


@ar("/onboarding/more", methods=["GET"])
def more_page(req):
    uid = req.scope["uid"]
    if data.about_asked(uid):
        return Redirect("/deck")
    liked = query(req, "liked")
    org = (
        data.liked_org(uid, int(liked)) if re.fullmatch(r"[0-9]{1,18}", liked) else None
    )
    # asked once: shown is enough, so leaving it unanswered never holds up a later like
    # (Save still records the answers)
    data.save_about(uid, SKIPPED)
    return MoreCard(uid, org, booking=query(req, "waits") == "1")


@ar("/onboarding/more", methods=["POST"])
async def more_save(req):
    form = await str_form(req)
    if form is None:
        return bad_request()
    return await run_in_threadpool(_sync_more_save, req.scope["uid"], form)


def _sync_more_save(uid, form):
    volunteered = "" if form.get("skip") else form.get("volunteered_last_year", "")
    if volunteered not in {v for v, _ in VOLUNTEERED} | {""}:
        return MoreCard(uid, error=prefs.UNRECOGNIZED)
    data.save_about(uid, volunteered or SKIPPED)
    return Redirect("/deck")
