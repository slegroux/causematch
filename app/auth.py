import hmac
import logging
import os
import re
import time

from fasthtml.common import Beforeware, Redirect, Response

from app import data
from app.config import (
    demo_matches,
    is_dev,
    is_preview,
    is_production,
    strong_secret,
)

log = logging.getLogger("causematch")

# Used only when CAUSEMATCH_ENV is explicitly development or test and SESSION_SECRET is unset.
DEV_SECRET = "dev-only-secret-do-not-use-in-production"
SESSION_MAX_AGE = 30 * 24 * 3600
# Seconds from sign-in (the session's "at") a staff session lasts, checked on every request.
# A volunteer's has the cookie's SESSION_MAX_AGE alone.
STAFF_MAX_AGE = {"admin": 12 * 3600, "coordinator": 7 * 24 * 3600}
# Where an admin confirms the authenticator code after the emailed link, Google or Apple
SECOND_STEP = "/admin/second-step"
SECOND_STEP_TTL = 15 * 60  # seconds from sign-in to do it
PENDING_TTL = 15 * 60  # seconds Me's add-a-number keeps the number a code went to

PUBLIC = [
    r"/welcome",  # the front page: no data of anyone's
    r"/openings",  # what is near a ZIP code (data.browse), rate-limited
    r"/openings/[^/]+",  # one of them, and a like's short form
    r"/login",
    r"/login/send",  # the emailed link (app/routes/auth.py), rate-limited
    r"/login/verify",  # GET shows a button, POST uses the link up
    r"/login/demo",  # a demo's one-tap sign-in (config.demo_matches; 403 elsewhere)
    r"/auth/.*",  # Google and Apple sign-in (app/routes/oauth.py): 404 when not set
    r"/org/login",
    r"/org/login/send",
    r"/org/login/verify",
    r"/org/login/demo",
    r"/org/login/demo-admin",
    r"/org/claim",
    r"/org/claim/search",  # IRS records only (ProPublica), rate-limited
    r"/privacy",
    r"/tasks/reminders",  # not signed in: the scheduler's bearer token guards it
    r"/tasks/urgent",  # the same
    r"/urgent/off/[^/]+",  # an urgent email's unsubscribe link: signed, works signed out
    r"/parent/[^/]+",  # a parent's emailed link: signed, works signed out
    r"/check/[^/]+",  # a certificate's check link: anyone holding the id may ask, rate-limited
    r"/favicon\.ico",
    r"/static/.*",
]
# Signed in but not yet onboarded: these stay reachable.
ONBOARDING_OK = ("/onboarding", "/logout")

BAD_PHONE = "Enter a US mobile number, like (310) 555-0123."


def session_secret(env):
    secret = env.get("SESSION_SECRET")
    if secret:
        return strong_secret("SESSION_SECRET", secret, env)
    if not is_dev(env):
        raise RuntimeError(
            "SESSION_SECRET must be set (or CAUSEMATCH_ENV=development for local work)"
        )
    log.warning("SESSION_SECRET is not set: using an insecure development secret")
    return DEV_SECRET


def session_cookie(env=os.environ):
    """The session cookie's name. In production the __Host- prefix makes browsers accept it
    only Secure, from this host, for path /, so a sibling subdomain can't plant one (cookie
    tossing). Development runs over plain http, where a __Host- cookie would be refused."""
    return "__Host-cm_session" if is_production(env) else "cm_session"


def normalize_phone(raw):
    """E.164 for a US number given as 10 digits, 1 and 10 digits, or +1 and 10 digits."""
    digits = re.sub(r"[\s().-]", "", (raw or "").strip())
    m = re.fullmatch(r"(?:\+?1)?([0-9]{10})", digits)
    if not m:
        return None
    digits = m.group(1)
    if (
        digits[0] in "01" or digits[3] in "01"
    ):  # NANP: area and exchange codes start 2-9
        return None
    return f"+1{digits}"


def is_org_path(path):
    return path == "/org" or path.startswith("/org/")


def is_admin_path(path):
    return path == "/admin" or path.startswith("/admin/")


def set_pending(sess, phone, key):
    """Remember the number a code was just sent to, with when, under `key`'s session keys
    (Me's add-a-number, app/routes/profile.py ME_PENDING)."""
    sess[f"{key}_phone"] = phone
    sess[f"{key}_at"] = int(time.time())


def pending_phone(sess, key):
    """The number a code was sent to in the last 15 minutes, else None. An older one is
    dropped from the session: it is signed, not encrypted, and lives 30 days."""
    phone, at = sess.get(f"{key}_phone"), sess.get(f"{key}_at")
    if phone and isinstance(at, int) and 0 <= time.time() - at <= PENDING_TTL:
        return phone
    sess.pop(f"{key}_phone", None)
    sess.pop(f"{key}_at", None)
    return None


def _fresh_session(sess, profile):
    sess.clear()
    sess["uid"] = profile.id
    sess["sv"] = profile.session_version or 1
    sess["at"] = int(time.time())
    sess["ep"] = data.session_epoch()
    sess["pc"] = profile.created_at


def same_database(sess):
    """Whether the session was made on this database (its "ep", data.session_epoch). A
    preview's database is built afresh at each cold start, redeploy and reset, and its
    profile ids are taken again: a cookie from before would sign its holder in as whoever
    has its uid now. A session from before epochs were kept has none: refused on a
    preview, kept elsewhere (check_session adds it), where the database persists."""
    ep = sess.get("ep")
    if ep is None:
        return not is_preview()
    return this_epoch(ep)


def this_epoch(ep):
    """Whether ep is this database's epoch; nothing else, None included, is."""
    return isinstance(ep, str) and hmac.compare_digest(
        ep.encode(), data.session_epoch().encode()
    )


def same_profile(sess, profile):
    """Whether the session was made for this very profile: its "pc", the profile's
    created_at when it signed in, is the profile's. Production can take an id again
    while its epoch stays: a sign-up lost in a deploy overlap or a point-in-time restore
    leaves a cookie naming an id that the next sign-up gets. A session from before "pc"
    was kept has none and passes (check_session adds it)."""
    return "pc" not in sess or sess["pc"] == profile.created_at


def _too_old(sess, profile):
    """A coordinator's or admin's session past its STAFF_MAX_AGE. One from before sign-in
    times were kept has none and counts as too old: its age is unknown."""
    limit = STAFF_MAX_AGE.get(profile.role)
    at = sess.get("at")
    return limit is not None and (not isinstance(at, int) or time.time() - at > limit)


def needs_second_step(sess, profile):
    """An admin whose session hasn't confirmed the authenticator code (its "s2"). Not in a
    demo or a preview with the demo's one-tap sign-ins on (config.demo_matches): anyone is
    an admin there, and its database, authenticators included, is made anew."""
    return profile.role == "admin" and not sess.get("s2") and not demo_matches()


def sign_in(sess, profile):
    """Every volunteer sign-in method (the emailed link, Google, Apple, the demo's button)
    ends here, with a live profile: a fresh session for it, then the deck, or onboarding
    when it hasn't been done."""
    _fresh_session(sess, profile)
    return Redirect("/deck" if profile.onboarded_at else "/onboarding")


def sign_in_staff(sess, profile, is_coordinator):
    """A coordinator's or admin's sign-in (the emailed link, Google or Apple), with a live
    profile: a fresh session, then /org or /admin."""
    _fresh_session(sess, profile)
    return Redirect("/org" if is_coordinator else "/admin")


def check_session(req, sess):
    """Sign-in, then role: volunteers get the volunteer pages, coordinators /org/*, admins
    /admin/*; nobody more than one."""
    path = req.url.path
    if "me_pending_phone" in sess:
        pending_phone(sess, "me_pending")  # drops an expired one on any page
    live = sess.get("uid") and same_database(sess)
    profile = data.get_profile(sess["uid"]) if live else None
    if (
        not profile
        or sess.get("sv") != (profile.session_version or 1)
        or not same_profile(sess, profile)
    ):
        sess.pop("uid", None)
        staff = is_org_path(path) or is_admin_path(path)
        if path == "/":
            return Redirect("/welcome")  # a first visit: what this is, then who you are
        return Redirect("/org/login" if staff else "/login")
    if _too_old(sess, profile):
        sess.clear()
        return Redirect("/org/login")
    sess.setdefault("ep", data.session_epoch())  # one from before epochs had none
    sess.setdefault("pc", profile.created_at)  # and from before "pc" none
    req.scope["uid"] = profile.id
    if path == "/logout":
        return
    if needs_second_step(sess, profile):
        if time.time() - sess["at"] > SECOND_STEP_TTL:
            sess.clear()
            return Redirect("/org/login")
        if path == SECOND_STEP:
            return
        if is_admin_path(path):
            return Redirect(SECOND_STEP)
        return Response("Forbidden", status_code=403)
    if path.startswith("/photos/"):
        return  # every role: data.photo_for decides who sees which photo
    if is_admin_path(path):
        if profile.role != "admin":
            # a coordinator is sent home; anyone else has no business here
            if profile.role == "coordinator":
                return Redirect("/org")
            return Response("Forbidden", status_code=403)
        return
    if is_org_path(path):
        # Membership is checked on every request: removing a coordinator takes effect at once.
        if profile.role != "coordinator" or not data.coordinator_org_ids(profile.id):
            return Response("Forbidden", status_code=403)
    elif profile.role == "coordinator":
        return Redirect("/org")
    elif profile.role != "volunteer":
        return Response("Forbidden", status_code=403)
    elif not profile.onboarded_at and path not in ONBOARDING_OK:
        return Redirect("/onboarding")


def ws_session_user(ws, role):
    """The signed-in profile for this websocket when it has `role`, else None.

    Beforeware does not run for websockets, so every ws handler (connect and each
    message) must call this itself and, on None, close the socket:
        if (user := ws_session_user(ws, "volunteer")) is None:
            return await ws.close(code=1008)
    Same rules as check_session: this database's session, live profile, the same
    profile it signed in (same_profile), matching session version, a staff session within STAFF_MAX_AGE, and for coordinators a
    current org membership. One from before epochs or "pc" isn't given them here: a
    websocket sends no cookie back.
    """
    sess = ws.scope.get("session") or {}
    live = sess.get("uid") and same_database(sess)
    profile = data.get_profile(sess["uid"]) if live else None
    if (
        not profile
        or sess.get("sv") != (profile.session_version or 1)
        or not same_profile(sess, profile)
    ):
        return None
    if _too_old(sess, profile) or profile.role != role:
        return None
    if needs_second_step(sess, profile):
        return None
    if role == "coordinator" and not data.coordinator_org_ids(profile.id):
        return None
    if role == "volunteer" and not profile.onboarded_at:
        return None
    return profile


beforeware = Beforeware(check_session, skip=PUBLIC)
