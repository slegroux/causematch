import re

from fasthtml.common import (
    H1,
    H2,
    H3,
    A,
    Details,
    Div,
    P,
    Redirect,
    Script,
    Span,
    Summary,
)
from fasthtml.common import Form as PlainForm
from monsterui.all import (
    Alert,
    AlertT,
    Button,
    ButtonT,
    TextPresets,
)
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from app import data, notify, security
from app.choices import ORIENTATION_SHORT
from app.forms import bad_request, query, str_form
from app.routes.deck import LIKE_SAVED, DeckArea, MatchSheet, MomentSlot, deck_view
from app.ui import (
    CALENDAR,
    CARD,
    CHAT,
    HEART,
    MATCH_STATUS,
    ORG_SECTION,
    PIN,
    SMALL_LINK,
    TITLE,
    AddToCalendar,
    EventLink,
    Fold,
    Icon,
    MatchesDot,
    MeetingPlace,
    Meta,
    NextShift,
    Notes,
    OrgFace,
    Pill,
    Refusal,
    Router,
    VolunteerShell,
    like_sent,
    status_pill,
    when,
)

ar = Router()

NOTICE = {
    "reported": "Thanks. We read every report.",
    "blocked": "Blocked. Their openings won't show up again.",
    "cancelled": "That shift is cancelled and the nonprofit knows. You're still matched.",
    "gave_up": "Your spot is given up and the nonprofit knows.",
    "confirmed": "Thanks! The nonprofit can see you're coming.",
    "unsaved": "Removed. The opening is back in your cards.",
}


@ar("/swipe", methods=["POST"])
async def swipe(req):
    form = await str_form(req)
    if form is None or form.get("liked") not in ("0", "1"):
        return bad_request()
    return await run_in_threadpool(_sync_swipe, req, form)


def tell_nonprofit(req, uid, m):
    """The email a new like sends: one line about a volunteer who is booked already, else
    that someone waits. The org never hears of a blind like; the volunteer can't tell. Past
    the volunteer's daily share of like notices the org sees the like in its inbox."""
    if m.status == "accepted":
        notify.after(req, notify.on_auto_accepted, m.id)
    elif not m.org_blind and security.allow((security.LIKE_NOTICES, uid)):
        notify.after(req, notify.on_new_like, m.id)


def in_the_chat(uid, m):
    """The chat a like that booked at once opens. It is the match's moment: no sheet too."""
    fresh = data.new_matches(uid)
    if [r["id"] for r in fresh] == [m.id]:
        data.saw_new_matches(uid, fresh)
    return f"/chat/{m.id}?notice=in"


def save_for_parent(uid, opening_id):
    """Keep a student's like until their parent answers: which notice says so (LIKE_SAVED)."""
    try:
        if data.save_like(uid, opening_id):
            return "yes"
        return "again" if data.may_like(uid) else "no"  # the yes came in between
    except ValueError:
        return "full"
    except LookupError:
        return "gone"


def like_chosen(req, uid, wish, parent=""):
    """The like someone sent before signing in, now that they have (auth._sync_verify).
    parent: the notice a new student's deck shows (onboarding.quick_sign_up)."""
    opening_id = wish["opening_id"]
    try:
        m = data.swipe_created(
            uid,
            opening_id,
            True,
            call_id=wish["call_id"],
            chosen=True,
            books=wish["books"],
        )
    except data.CallPosted:  # its time changed since: its card says so first
        return Redirect(f"/deck?card={opening_id}")
    except data.NeedsParent:
        saved = save_for_parent(uid, opening_id)
        return Redirect(
            f"/deck?saved={saved}" + (f"&parent={parent}" if parent else "")
        )
    except LookupError:
        return Redirect("/deck?like=gone")
    if m is None:  # liked before
        return Redirect("/matches")
    tell_nonprofit(req, uid, m)
    if m.status == "accepted":
        return Redirect(in_the_chat(uid, m))
    waits = "&waits=1" if data.meant_to_book(m, wish["books"]) else ""
    return Redirect(f"/deck?like={opening_id}{waits}")


def _sync_swipe(req, form):
    uid = req.scope["uid"]
    raw = form.get("opening_id", "")
    today = form.get("today") == "1"  # the deck's "Free in the next 48h" switch
    view = deck_view(req)
    notice = None
    try:
        if not re.fullmatch(r"[0-9]{1,19}", raw):
            raise LookupError("not an opening id")
        call = form.get("call_id", "")
        m = data.swipe_created(
            uid,
            int(raw),
            form["liked"] == "1",
            today,
            view,
            int(call) if re.fullmatch(r"[0-9]{1,18}", call) else None,
            books=form.get("books") == "1",
            chosen=form.get("chosen") == "1",
        )
    except data.CallPosted as e:
        # an urgent call went up since the card was drawn: show its card, record nothing
        if not req.headers.get("HX-Request"):
            return Redirect(f"/deck?card={e.call.opening_id}")
        return DeckArea(
            uid,
            today,
            view,
            f"This opening now needs people {data.urgent_when(e.call.starts_at)}. "
            "Have a look before you say yes.",
            first=e.call.opening_id,
        )
    except data.NeedsParent:
        saved = save_for_parent(uid, int(raw))
        if not req.headers.get("HX-Request"):
            return Redirect(f"/deck?saved={saved}" + "&today=1" * today)
        notice = LIKE_SAVED[saved]
    except LookupError:
        # closed or gone since the card was drawn: say so, and show what's next
        notice = "That opening isn't available any more."
    else:
        if m:
            tell_nonprofit(req, uid, m)
        if m and m.status == "accepted":  # booked at once: off to the chat
            chat = in_the_chat(uid, m)
            if req.headers.get("HX-Request"):
                return Response(headers={"HX-Redirect": chat})
            return Redirect(chat)
        if m:
            booking = data.meant_to_book(m, form.get("books") == "1")
            notice = like_sent(data.org_name_of(m.opening_id), uid, booking)
            if not req.headers.get(
                "HX-Request"
            ):  # without the script: the deck says it
                waits = "&waits=1" if booking else ""
                return Redirect(
                    f"/deck?like={m.opening_id}{waits}" + "&today=1" * today
                )
    if req.headers.get("HX-Request"):
        return DeckArea(uid, today, view, notice, sheet=MatchSheet(uid)), MatchesDot(
            data.match_news_count(uid), oob=True
        )
    return Redirect("/deck?today=1" if today else "/deck")


def MatchRow(m):
    accepted = m["status"] == "accepted"
    shift = m["shift"]
    extras = [
        x
        for x in (
            Notes(m["notes"]),
            # a later shift of a repeating opening; the first one is the line above
            NextShift(shift)
            if shift and shift["starts_at"] != m["starts_at"]
            else None,
        )
        if x is not None
    ]
    return Div(
        Div(
            status_pill(MATCH_STATUS, m["status"], "volunteer"),
            Pill("Blocked", "off") if m["blocked"] else None,
            cls="flex flex-wrap gap-1.5",
        ),
        Div(
            OrgFace(m["org"], m["logo"], m["photo"], m["slug"]),
            Div(
                H3(
                    m["title"],
                    cls="font-display text-lg font-extrabold leading-snug text-ink",
                ),
                P(m["org"], cls="text-sm font-semibold text-ink-muted"),
                cls="min-w-0",
            ),
            cls="flex min-h-12 items-center gap-3",
        ),
        # held for the nonprofit's own screening: no shift yet, so no time to show
        Div(
            P(
                f"Waiting for {m['org']} to confirm your screening",
                cls="text-sm font-semibold text-ink",
            ),
            ScreeningSteps(m["org"], m["screening_steps"]),
            Meta(PIN, m["neighborhood"]) if m["neighborhood"] else None,
            cls="space-y-1.5",
        )
        if m["screening_pending"]
        # matched but not booked: the last shift is over or was cancelled. The opening's
        # own date here would read as a promise to come
        else Div(
            P("No shift booked", cls="text-sm font-semibold text-ink"),
            P("Ask in the chat about another time.", cls=TextPresets.muted_sm),
        )
        if accepted and shift is None
        else Div(
            Meta(
                CALENDAR,
                f"{when(m['starts_at'], m['duration_minutes'])} · {m['neighborhood']}",
            ),
            cls="space-y-1.5",
        ),
        P(ORIENTATION_SHORT[m["orientation"]], cls="text-sm font-semibold text-ink")
        if m["status"] in ("pending", "accepted")
        and m["orientation"] in ORIENTATION_SHORT
        else None,
        MeetingPlace(shift),
        # the date's own line: add it without opening anything
        AddToCalendar(shift) if shift else None,
        A(  # the card's one job: right under the title block, before anything to read
            Icon(CHAT, size=18),
            "Chat",
            href=f"/chat/{m['id']}",
            cls="uk-btn uk-btn-primary mt-2 w-full gap-2",
        )
        if accepted
        else None,
        EventLink(m.get("event_url")),
        Div(*extras, cls="space-y-1.5") if extras else None,
        Details(  # the rarely wanted ways out, behind one tap (no script)
            Summary(
                "More …",
                cls="uk-btn uk-btn-default min-h-11 cursor-pointer list-none "
                "[&::-webkit-details-marker]:hidden",
            ),
            Div(
                A(
                    "Can't make this one",
                    href=f"/shifts/{shift['id']}/cancel",
                    cls=SMALL_LINK,
                )
                if shift
                else None,
                A("Withdraw", href=f"/matches/{m['id']}/withdraw", cls=SMALL_LINK)
                if m["status"] in ("pending", "accepted") and not m["held"]
                else None,
                A("Report", href=f"/matches/{m['id']}/report", cls=SMALL_LINK),
                None
                if m["blocked"]
                else A("Block", href=f"/matches/{m['id']}/block", cls=SMALL_LINK),
                cls="mt-1 flex flex-wrap items-center gap-x-5 text-sm",
            ),
        ),
        cls="w-full space-y-1.5 p-4 " + CARD,
    )


def ScreeningSteps(org, steps):
    """How a held volunteer does the nonprofit's own screening: its instructions and its
    link, or where to ask when it gave neither. The link names its site, so nobody is
    sent somewhere unexpected."""
    if not steps["url"] and not steps["note"]:
        return P("Ask in the chat how to do it.", cls=TextPresets.muted_sm)
    return Div(
        P(f"How to do your {steps['words']}", cls="text-sm font-bold text-ink"),
        P(steps["note"], cls="whitespace-pre-line break-words text-sm text-ink")
        if steps["note"]
        else None,
        EventLink(steps["url"], label="Start on"),
        P(
            f"{org} runs this, not Causematch. We never see your documents or results.",
            cls=TextPresets.muted_sm,
        ),
        cls="space-y-1.5 rounded-2xl bg-sand px-4 py-3",
    )


def NoMatches():
    return Div(
        Span(
            Icon(HEART, size=28),
            cls="mx-auto grid h-14 w-14 place-items-center rounded-full bg-brand-soft "
            "text-brand",
        ),
        P("No matches yet. Like an opening to start one.", cls="text-ink-muted"),
        A("Find openings", href="/deck", cls="uk-btn uk-btn-primary px-6"),
        cls="space-y-3 px-6 py-10 text-center " + CARD,
    )


def SavedLikes(saved):
    """A student's likes that wait for their parent's yes, each with a way to drop it."""
    return Div(
        H2("Waiting for your parent or guardian", cls=ORG_SECTION),
        P(
            "We send these likes when they say yes. The nonprofits don't see them yet.",
            cls=TextPresets.muted_sm,
        ),
        *[
            Div(
                H3(
                    s["title"],
                    cls="font-display text-lg font-extrabold leading-snug text-ink",
                ),
                P(s["org"], cls="text-sm font-semibold text-ink-muted"),
                Meta(
                    CALENDAR,
                    f"{when(s['starts_at'], s['duration_minutes'])} · {s['neighborhood']}",
                )
                if s["open"]
                else P(
                    "This one is full, closed or on a new date. We send your like only if "
                    "it opens again as you saw it.",
                    cls="text-sm font-semibold text-ink",
                ),
                PlainForm(
                    Button(
                        "Remove",
                        type="submit",
                        aria_label=f"Remove {s['title']}",
                        cls=SMALL_LINK + " min-h-11 text-sm",
                    ),
                    action=f"/matches/saved/{s['id']}/remove",
                    method="post",
                ),
                cls="w-full space-y-1.5 p-4 " + CARD,
            )
            for s in saved
        ],
        cls="mb-8 flex flex-col gap-4",
    )


@ar("/matches/saved/{opening_id}/remove", methods=["POST"])
def remove_saved(req, opening_id: int):
    data.remove_saved_like(req.scope["uid"], opening_id)
    return Redirect("/matches?notice=unsaved")


def MatchSections(rows, fresh=()):
    """Accepted matches, then the likes still waiting, then everything else folded away
    as "Past", open when a nonprofit's decision in it is new (fresh: their match ids).
    Nothing at all: NoMatches."""
    if not rows:
        return NoMatches()
    matches = [m for m in rows if m["status"] == "accepted"]
    likes = [m for m in rows if m["status"] == "pending"]
    past = [m for m in rows if m["status"] not in ("accepted", "pending")]
    new = sum(m["id"] in fresh for m in past)
    return Div(
        Div(
            H2("Matches", cls=ORG_SECTION),
            *(
                [MatchRow(m) for m in matches]
                or [
                    P(
                        "No matches yet. When a nonprofit says yes to one of your "
                        "likes, it shows up here.",
                        cls=TextPresets.muted_sm,
                    )
                ]
            ),
            cls="flex flex-col gap-4",
        ),
        Div(
            H2("Your likes", cls=ORG_SECTION),
            P(
                "A like becomes a match when the nonprofit says yes. We'll tell you here.",
                cls=TextPresets.muted_sm,
            ),
            *[MatchRow(m) for m in likes],
            cls="flex flex-col gap-4",
        )
        if likes
        else None,
        Fold(
            "Past" + (f" · {new} new" if new else ""),
            *[MatchRow(m) for m in past],
            open=bool(new),
        )
        if past
        else None,
        cls="flex flex-col gap-8 pb-8",
    )


@ar("/matches", methods=["GET"])
def matches_page(req):
    uid = req.scope["uid"]
    sheet = MatchSheet(uid, "Close")  # before saw_matches: it falls back on that look
    fresh = data.match_news_ids(uid)  # likewise: what the look is about to clear
    data.saw_matches(
        uid
    )  # before the tab bar draws: no dot on the page that shows it all
    rows, saved = data.my_matches(uid), data.saved_likes(uid)
    notice = query(req, "notice")
    return VolunteerShell(
        "matches",
        Div(
            H1("Your matches", cls=TITLE),
            A("Your shifts", href="/history", cls=SMALL_LINK + " text-sm"),
            cls="flex items-center justify-between gap-4",
        ),
        Alert(NOTICE[notice], cls=AlertT.info + " mb-4") if notice in NOTICE else None,
        MomentSlot(sheet, matches_page=True),
        Script(src="/static/sheet.js", defer=True),
        SavedLikes(saved) if saved else None,
        MatchSections(rows, fresh) if rows or not saved else None,
        uid=uid,
    )


@ar("/matches/{match_id}/withdraw", methods=["GET"])
def withdraw_confirm(req, match_id: int):
    try:
        m = data.my_match(req.scope["uid"], match_id)
    except PermissionError:
        return Refusal(403)
    if m["status"] not in ("pending", "accepted"):
        return Redirect("/matches")
    return VolunteerShell(
        "matches",
        Div(
            H1(
                f"Withdraw from {m['title']}?",
                cls="font-display text-xl font-extrabold leading-snug text-ink",
            ),
            P(
                "You won't be able to like this opening again.",
                cls=TextPresets.muted_sm,
            ),
            PlainForm(
                Button("Withdraw", cls=ButtonT.destructive),
                A("Keep it", href="/matches", cls=SMALL_LINK + " ml-4"),
                action=f"/matches/{m['id']}/withdraw",
                method="post",
                cls="flex items-center pt-2",
            ),
            cls="mt-4 space-y-3 p-5 " + CARD,
        ),
        uid=req.scope["uid"],
    )


@ar("/matches/{match_id}/withdraw", methods=["POST"])
def withdraw(req, match_id: int):
    try:
        was = data.withdraw(req.scope["uid"], match_id)
    except PermissionError:
        return Refusal(403)
    except ValueError:
        return Redirect("/matches")  # already withdrawn or declined: nothing to do
    notify.after(req, notify.on_withdrawn, match_id, was)
    notify.after(req, notify.on_student_shifts_all)
    return Redirect("/matches")
