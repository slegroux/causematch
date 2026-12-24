"""An admin's second step after the emailed link: a code from an authenticator app
(app/totp.py), set up at the first sign-in. auth.check_session sends an admin's session
here until it has passed; /admin/admins resets a lost one."""

import segno
from fasthtml.common import A, Code, Div, Form, Img, Li, P, Redirect, Response, Ul
from monsterui.all import Button, ButtonT, TextPresets
from starlette.concurrency import run_in_threadpool

from app import data, notify, security, totp
from app.auth import SECOND_STEP, needs_second_step
from app.forms import str_form
from app.routes.admin import BOX, AdminPage
from app.ui import BigButton, Field, Refusal, Router, SignInPage, TextInput

ar = Router()
WRONG = "That code didn't work. Wait for the next one, then try again."


def CodeForm(button):
    return Form(
        Field(
            "Code",
            TextInput(
                name="code",
                autocomplete="one-time-code",
                autocapitalize="characters",
                spellcheck="false",
                maxlength="40",
                required=True,
                autofocus=True,
            ),
        ),
        BigButton(button),
        action=SECOND_STEP,
        method="post",
        cls="space-y-4",
    )


def SignOut():
    return Form(
        Button("Sign out", type="submit", cls=ButtonT.link),
        action="/logout",
        method="post",
        cls="mt-6 text-center",
    )


def SecondStepPage(sess, profile, error=None):
    if data.has_second_step(profile.id):
        return SignInPage(
            "Enter your code",
            CodeForm("Continue"),
            P(
                "Lost your phone? Type one of your recovery codes instead, or ask "
                "another admin to reset your second step.",
                cls=TextPresets.muted_sm,
            ),
            error=error,
            intro="Open your authenticator app and type the 6-digit code for Causematch.",
            aside=SignOut(),
        )
    # the new secret stays in this browser's session until a code proves the app holds it,
    # so nobody else who opened this page can have seen the one that gets kept
    secret = sess.setdefault("s2_new", totp.new_secret())
    qr = segno.make(totp.uri(secret, profile.email), error="m", micro=False)
    return SignInPage(
        "Set up your second step",
        Img(
            src=qr.svg_data_uri(scale=5, border=4, light="#fff"),
            alt="QR code for your authenticator app",
            cls="mx-auto",
        ),
        P("Can't scan it? Type this key into the app:", cls=TextPresets.muted_sm),
        Code(
            " ".join(secret[i : i + 4] for i in range(0, len(secret), 4)),
            cls="block break-words text-ink",
        ),
        CodeForm("Turn it on"),
        error=error,
        intro="Admins confirm each sign-in with a code from an authenticator app, such as "
        "Google Authenticator or a password manager. Scan this, then type the code it "
        "shows.",
        aside=SignOut(),
    )


def _tell_admins(req, whose, reset):
    """Every admin, not only `whose`: someone else in that inbox would delete the notice."""
    for p, _ in data.admins():
        notify.after(req, notify.send_second_step_notice, p.email, whose, reset)


def RecoveryCodes(codes):
    return SignInPage(
        "Save your recovery codes",
        Ul(*[Li(Code(c)) for c in codes], cls="space-y-1 text-ink"),
        A(
            "I've saved them",
            href="/admin",
            cls="uk-btn uk-btn-primary w-full h-12 text-lg shadow-warm",
        ),
        intro="Each one signs you in once if you lose your phone. Keep them somewhere "
        "safe, such as your password manager: this page won't show them again.",
    )


@ar(SECOND_STEP, methods=["GET"])
def second_step_page(req, sess):
    profile = data.get_profile(req.scope["uid"])
    if not needs_second_step(sess, profile):
        return Redirect("/admin")
    return SecondStepPage(sess, profile)


@ar(SECOND_STEP, methods=["POST"])
async def second_step(req, sess):
    form = await str_form(req)
    if form is None:
        return Response("Bad request", status_code=400)
    return await run_in_threadpool(_sync_second_step, req, form, sess)


def _sync_second_step(req, form, sess):
    profile = data.get_profile(req.scope["uid"])
    if not needs_second_step(sess, profile):
        return Redirect("/admin")
    code = form.get("code", "")
    limit = (security.SECOND_STEP, profile.id)
    if totp.is_recovery_code(code):
        limit = (security.RECOVERY_PER_IP, security.ip_subject(req))
    if not security.allow(limit):
        return security.too_many(retry_after=900)
    secret = sess.get("s2_new")
    codes = secret and data.set_up_second_step(profile.id, secret, code)
    if not codes and data.has_second_step(profile.id):
        if not data.pass_second_step(profile.id, code):
            return SecondStepPage(sess, profile, WRONG)
        sess.pop("s2_new", None)
        sess["s2"] = 1
        return Redirect("/admin")
    if not codes:
        return SecondStepPage(sess, profile, WRONG)
    sess.pop("s2_new", None)
    sess["s2"] = 1
    _tell_admins(req, profile.email, False)
    return RecoveryCodes(codes)


@ar("/admin/admins", methods=["GET"])
def admins_page(req):
    me = req.scope["uid"]
    return AdminPage(
        "admin",
        "Admins",
        P(
            "Reset someone's second step when they lost their phone and their recovery "
            "codes. Check that it is really them asking. It signs them out, and their next "
            "sign-in sets up a new one.",
            cls=TextPresets.muted_sm + " mb-4",
        ),
        Div(
            *[
                Div(
                    Div(
                        P(p.email, " (you)" if p.id == me else "", cls="font-bold"),
                        P(
                            "Second step on" if on else "Second step not set up yet",
                            cls=TextPresets.muted_sm,
                        ),
                        cls="min-w-0 break-words",
                    ),
                    Form(
                        Button("Reset second step", type="submit", cls=ButtonT.default),
                        action=f"/admin/admins/{p.id}/reset",
                        method="post",
                    )
                    if on
                    else None,
                    cls="flex flex-wrap items-center justify-between gap-3 " + BOX,
                )
                for p, on in data.admins()
            ],
            cls="space-y-3",
        ),
    )


@ar("/admin/admins/{uid}/reset", methods=["POST"])
def reset_admin(req, uid: int):
    if not data.reset_second_step(uid):
        return Refusal(403)
    security.forget(security.SECOND_STEP, uid)
    _tell_admins(req, data.get_profile(uid).email, True)
    return Redirect("/admin/admins")
