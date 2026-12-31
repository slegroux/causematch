"""A student's parent or guardian: the page their emailed link opens, and the student's
own way to resend the link or correct the address (data.py's Teen holds the rules)."""

from fasthtml.common import (
    H2,
    A,
    Details,
    Div,
    FtResponse,
    Li,
    P,
    Redirect,
    Summary,
    Ul,
)
from fasthtml.common import Form as PlainForm
from monsterui.all import Button, LabelCheckboxX
from starlette.concurrency import run_in_threadpool

from app import data, notify, security
from app.choices import MAX_NAME
from app.config import teens_on
from app.forms import EMAIL, bad_request, hidden_chars, str_form
from app.ui import (
    CARD,
    SMALL_LINK,
    BigButton,
    Field,
    Router,
    SimplePage,
    TextInput,
)

ar = Router()

TITLE = "Your child and Causematch"


def ask_parent(req, uid):
    """Email the parent their link, within the limits; False when over them."""
    teen = data.teen_of(uid)
    if not teen or not security.allow(*security.parent_limits(uid, teen.parent_email)):
        return False
    data.parent_asked(uid)
    notify.after(req, notify.send_parent_link, uid)
    return True


def _bad_link():
    return FtResponse(
        SimplePage(
            TITLE,
            P(
                "This link isn't valid any more. If your child corrected your email "
                "address, use the newest email we sent.",
                cls="mt-2 text-ink",
            ),
        ),
        status_code=404,
    )


def ParentPage(key, v, error=None):
    name = v["name"] or "Your child"
    agreed = v["status"] == "agreed"
    said_no = v["status"] in ("refused", "withdrawn")
    stop = PlainForm(
        Button(
            "Withdraw my permission" if agreed else "No, I don't agree",
            name="answer",
            value="stop",
            type="submit",
            cls="uk-btn uk-btn-default w-full h-12",
        ),
        action=f"/parent/{key}",
        method="post",
    )
    if agreed:
        return SimplePage(
            TITLE,
            P(
                f"You agreed that {name} can volunteer through Causematch.",
                role="status",
                cls="mt-2 font-bold text-ink",
            ),
            P(
                "We email you when a shift is booked or cancelled. Withdrawing cancels upcoming shifts and stops new ones "
                "right away.",
                cls="mt-2 mb-4 text-ink",
            ),
            stop,
        )
    return SimplePage(
        TITLE,
        P(
            f"You said no, so {name} can't volunteer through Causematch. You can change "
            "your mind below."
            if said_no
            else f"{name} ({v['age']}) wants to volunteer with nonprofits in Los Angeles "
            "through Causematch, and needs your permission.",
            role="status" if said_no else None,
            cls="mt-2 text-ink",
        ),
        H2("What you're agreeing to", cls="mt-5 font-bold text-ink"),
        Ul(
            *[
                Li(f"When you agree, we ask {org} if {name} can join “{title}”.")
                for title, org in ([] if said_no else v["likes"])
            ],
            Li(f"{name} can ask to join openings that welcome their age. The nonprofit decides."),
            Li(
                "That nonprofit then sees their first name (the last name too once it accepts "
                "them), age group, photo and short bio if they add one, interests, "
                "neighborhood and when they're free. Never your email."
            ),
            Li("The nonprofit may ask you to sign its own permission form."),
            Li("We email you when a shift is booked or cancelled."),
            Li("The nonprofit runs the activity and supervises it. Causematch doesn't check its staff."),
            Li("You can withdraw at any time from any email we send you."),
            cls="mt-2 list-disc space-y-1.5 pl-5 text-ink",
        ),
        P(error, role="alert", cls="mt-4 font-bold text-red-700") if error else None,
        PlainForm(
            Field(
                "Your full name",
                TextInput(name="name", maxlength=str(MAX_NAME), autocomplete="name", required=True),
            ),
            LabelCheckboxX(
                f"I'm {name}'s parent or legal guardian, and I agree",
                name="guardian",
                value="1",
                required=True,
            ),
            P(
                "By agreeing you also accept the ",
                A("privacy policy", href="/privacy", cls="underline"),
                ".",
                cls="text-sm text-ink-muted",
            ),
            Button(
                "I agree", name="answer", value="agree", type="submit",
                cls="uk-btn uk-btn-primary w-full h-12 text-lg",
            ),
            action=f"/parent/{key}",
            method="post",
            cls="mt-5 space-y-4",
        ),
        None if said_no else Div(stop, cls="mt-3"),
    )  # fmt: skip


@ar("/parent/{key}", methods=["GET"])
def parent_page(key: str):
    """Only asks: a mail scanner that follows the link answers nothing."""
    v = data.parent_view(key)
    return ParentPage(key, v) if v else _bad_link()


@ar("/parent/{key}", methods=["POST"])
async def parent_answer(req, key: str):
    form = await str_form(req)
    if form is None or form.get("answer") not in ("agree", "stop"):
        return bad_request()
    return await run_in_threadpool(_sync_parent_answer, req, key, form)


def _sync_parent_answer(req, key, form):
    v = data.parent_view(key)
    if not v:
        return _bad_link()
    if form["answer"] == "stop":
        for match_id, was in data.parent_stop(key) or []:
            notify.after(req, notify.on_withdrawn, match_id, was)
        return Redirect(f"/parent/{key}")
    name = " ".join(form.get("name", "").split())
    if not name or len(name) > MAX_NAME or hidden_chars(name):
        return ParentPage(key, v, "Please enter your full name.")
    if form.get("guardian") != "1":
        return ParentPage(key, v, "Please confirm you're the parent or legal guardian.")
    news = data.parent_agree(key, name)
    if news is None:
        return ParentPage(key, v, "Students can't join Causematch right now.")
    from app.routes.matches import tell_nonprofit  # here: matches imports this module

    for m in news["sent"]:
        tell_nonprofit(req, v["uid"], m)
    notify.after(req, notify.on_parent_agreed, v["uid"], news["missed"])
    return Redirect(f"/parent/{key}")


def ParentNote(uid):
    """Above a student's deck until their parent has agreed; None for everyone else."""
    teen = data.teen_of(uid)
    if not teen or data.may_like(uid):
        return None
    if teen.status != "waiting" or not teens_on():
        said = (
            "Students can't join openings right now."
            if teen.status in ("agreed", "waiting")
            else "Your parent or guardian didn't agree, so you can't like openings. They "
            "can change their mind from the email we sent them."
        )
        return P(
            said, role="status", cls="mb-3 p-4 text-sm font-semibold text-ink " + CARD
        )
    saved = len(data.saved_likes(uid))
    return Div(
        P("Waiting for your parent or guardian", cls="font-bold text-ink"),
        P(
            f"We emailed {teen.parent_email}. Ask them to open it: it takes a minute, and it "
            "may be in spam. "
            + ("" if data.parent_reminded(uid) else "We remind them once if they don't answer. ")
            + "Like openings now, and we send your likes when they say yes.",
            role="status",
            cls="mt-1 text-sm text-ink",
        ),
        A(
            f"{saved} like{'' if saved == 1 else 's'} saved",
            href="/matches",
            cls=SMALL_LINK + " text-sm",
        )
        if saved
        else None,
        Details(
            Summary("Send it again or fix the address", cls=SMALL_LINK + " cursor-pointer py-2 text-sm"),
            PlainForm(
                Field(
                    "Parent's or guardian's email",
                    TextInput(name="parent_email", type="email", required=True, value=teen.parent_email),
                ),
                BigButton("Send the email"),
                action="/me/parent",
                method="post",
                cls="space-y-3 pt-1",
            ),
        ),
        cls="mb-3 p-4 " + CARD,
    )  # fmt: skip


@ar("/me/parent", methods=["POST"])
async def parent_resend(req):
    form = await str_form(req)
    if form is None:
        return bad_request()
    return await run_in_threadpool(_sync_resend, req, form)


def _sync_resend(req, form):
    uid = req.scope["uid"]
    teen = data.teen_of(uid)
    email = form.get("parent_email", "").strip().lower()
    if not teen or teen.status != "waiting":
        return Redirect("/deck")
    if not EMAIL.fullmatch(email) or len(email) > 254:
        return Redirect("/deck?parent=bad")
    # checked first, so an address past the limits isn't saved with no email sent
    if not security.allow(*security.parent_limits(uid, email), record=False):
        return Redirect("/deck?parent=wait")
    if email != teen.parent_email:
        try:
            data.correct_parent(uid, email)
        except ValueError:
            return Redirect("/deck?parent=own")
    return Redirect("/deck?parent=" + ("sent" if ask_parent(req, uid) else "wait"))


PARENT_NOTICES = {
    "sent": "Sent. Ask them to check their inbox, and spam.",
    "bad": "That email address doesn't look right.",
    "own": "Please give your parent's or guardian's email, not your own.",
    "wait": "We've sent a few already. Please try again tomorrow.",
}
