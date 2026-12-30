import json
import re
from datetime import UTC, datetime, timedelta

from fasthtml.common import (
    H1,
    H2,
    H3,
    A,
    Details,
    Div,
    Fieldset,
    Input,
    Legend,
    Li,
    Ol,
    P,
    Progress,
    Redirect,
    Script,
    Span,
    Summary,
    Textarea,
)
from fasthtml.common import Form as PlainForm
from monsterui.all import (
    Alert,
    AlertT,
    Button,
    ButtonT,
    Form,
    LabelCheckboxX,
    TextPresets,
)
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app import data, notify, prefs
from app.choices import (
    ADULT,
    AVAILABILITY,
    EFFORT,
    FREQUENCY,
    GROUP,
    LANGUAGES,
    MAX_OPENING_SKILLS,
    MIN_AGES,
    SCREENING_KINDS,
    SETTING,
    SHIFT_LENGTHS,
    SKILLS,
)
from app.config import public_base_url, teens_on
from app.forms import (
    HIDDEN_CHARS_MESSAGE,
    MAX_URL,
    hidden_chars,
    https_url,
    query,
    str_form,
)
from app.geo import zip_latlon, zip_neighborhood
from app.match import LA
from app.routes.deck import OpeningCard
from app.routes.prefs import Chip
from app.routes.safety import Shell
from app.routes.shifts import RepeatForm
from app.ui import (
    CALENDAR,
    CARD,
    MATCH_STATUS,
    NEXT,
    ORG_SECTION,
    ORG_TITLE,
    PIN,
    SMALL_LINK,
    Checks,
    Choice,
    Field,
    Icon,
    Meta,
    OrgShell,
    Pill,
    Refusal,
    Router,
    TextInput,
    VolunteerHeader,
    Wrong,
    show_error,
    status_pill,
    when,
)

ar = Router()

RECURRENCE = [
    ("one_time", "One-time"),
    ("weekly", "Weekly"),
    ("monthly", "Monthly"),
    ("flexible", "Flexible / ongoing"),
]
ORIENTATION = [
    ("no", "No"),
    ("same_day", "Yes, done the same day"),
    ("separate", "Yes, a separate session beforehand (describe below)"),
]
REPLY = [("email", "Email"), ("text", "Text"), ("either", "Either")]
MAX_AHEAD = timedelta(days=366)


def reply_options(has_phone):
    """Text needs a number to send to."""
    return REPLY if has_phone else REPLY[:1]


def DetailsForm(profile, error=None, back="/org"):
    return Form(
        Input(type="hidden", name="back", value=back),
        H2("Your details", cls=ORG_SECTION),
        P(
            "Volunteers see your name and role, and certificates of hours you confirm "
            "print them.",
            cls=TextPresets.muted_sm,
        ),
        Field(
            'Your name and role, e.g. "Maria Lopez, volunteer coordinator"',
            TextInput(
                name="name",
                value=profile.display_name or "",
                maxlength="80",
                required=True,
            ),
        ),
        Alert(error, cls=AlertT.error) if error else None,
        Button("Save details", cls=ButtonT.default),
        action="/org/details",
        method="post",
        id="details",
        cls="space-y-3 p-5 " + CARD,
    )


LIMITS = {
    "title": 100,
    "about": 1000,
    "neighborhood": 80,
    "notes": 500,
    "screening_note": 500,
    "meeting_place": 300,
}
ADULT_ONLY = (
    "I confirm this opening is for adults (18+) and involves no one-to-one contact "
    "with vulnerable people"
)
# the same box, when the opening needs the nonprofit's own screening
ADULT_SCREENED = (
    "I confirm this opening is for adults (18+); we run our own screening and confirm "
    "each volunteer before their first shift"
)
# ... and when it welcomes students: the second box says the rest
ADULT_STUDENTS = (
    "I confirm this opening involves no one-to-one contact with vulnerable people"
)
MINORS = (
    "I confirm an adult leads this opening, no student is ever alone with one adult, and "
    "our own rules, insurance, staff checks and parent permission forms cover volunteers "
    "under 18"
)
SCREENING_REQUIRED = "Volunteers must clear our screening before their first shift"


AGE_CHOICES = [(str(n), label) for n, label in MIN_AGES]


OPENING_STATUS = {
    "open": ("Open", "good"),
    "filled": ("Filled", "info"),
    "closed": ("Closed", "off"),
}


def urgent_possible(starts_at):
    """Whether a shift starting at this local time is within the urgent window."""
    now = datetime.now(LA)
    soon = now + timedelta(hours=data.URGENT_HOURS)
    return now.strftime("%Y-%m-%dT%H:%M") < starts_at <= soon.strftime("%Y-%m-%dT%H:%M")


def UrgentLine(o, urgent, accepted):
    """The opening's open urgent call and a way to stop it."""
    if urgent:
        call = urgent["call"]
        return Div(
            Pill(
                data.urgent_label(call.starts_at, call.needed - urgent["found"]), "wait"
            ),
            P(
                f"{urgent['found']} of {call.needed} found · "
                + (
                    "the first ones who say yes are in"
                    if call.auto_accept
                    else "you decide each one"
                ),
                cls="text-xs font-semibold text-ink-muted",
            ),
            PlainForm(
                Button("Stop last-minute call", cls=ButtonT.default),
                action=f"/org/openings/{o.id}/urgent/close",
                method="post",
            ),
            cls="space-y-2 rounded-2xl bg-cream p-3",
        )
    return None


def UrgentLink(o, urgent, accepted):
    """A link to post an urgent call, while one could still fill the opening."""
    if (
        not urgent
        and o.status == "open"
        and not o.screening_required  # data._call_refused
        and accepted < o.slots
        and urgent_possible(o.starts_at)
    ):
        return A(
            "Short of people? Post a last-minute call",
            href=f"/org/openings/{o.id}/urgent",
            cls=SMALL_LINK + " text-sm",
        )
    return None


def messages_to_answer(n):
    """The dashboard link and the inbox heading for the chats owed a reply."""
    return "1 message to answer" if n == 1 else f"{n} messages to answer"


def ahead(o):
    """Whether the opening's start is still to come (a weekly one's next)."""
    return datetime.now(LA).strftime("%Y-%m-%dT%H:%M") < data.next_start(
        o.starts_at, o.recurrence
    )


def reopenable(o):
    """A closed opening whose start is still ahead can take volunteers again."""
    return o.status == "closed" and ahead(o)


def CopyLink(opening_id):
    """Copies the opening's public page (app/routes/browse.py) to send to anyone.
    static/share.js shows it, and copies."""
    return Button(
        "Copy link",
        type="button",
        hidden=True,
        data_copy=f"{public_base_url()}/openings/{opening_id}",
        aria_live="polite",
        cls=ButtonT.default,
    )


def OpeningRow(o, counts, urgent=None, screening=0):
    status, tone = OPENING_STATUS.get(o.status, (o.status.title(), "off"))
    pending, accepted = counts.get("pending", 0), counts.get("accepted", 0)
    return Div(
        Div(
            Pill(status, tone),
            # a 44 px target around a small pill
            A(
                Span(
                    f"{pending} waiting for you",
                    cls="rounded-full bg-brand px-2.5 py-1 text-xs font-bold text-white "
                    "group-hover:bg-brand-strong",
                ),
                href="/org/inbox",
                cls="group -my-2 inline-flex min-h-11 items-center",
            )
            if pending
            else None,
            A(
                Pill(f"{screening} waiting for screening", "wait"),
                href="/org/inbox",
                cls="-my-2 inline-flex min-h-11 items-center",
            )
            if screening
            else None,
            cls="flex flex-wrap items-center gap-1.5",
        ),
        H3(o.title, cls="font-bold leading-snug text-ink"),
        Meta(CALENDAR, when(o.starts_at, o.duration_minutes)),
        Meta(PIN, o.neighborhood),
        Div(
            P(
                Span(f"{accepted} of {o.slots} spots filled"),
                cls="flex justify-between text-xs font-semibold text-ink-muted",
            ),
            # a <progress>: its width comes from value/max, as the CSP forbids a style
            Progress(
                value=str(min(accepted, o.slots)),
                max=str(o.slots),
                aria_label=f"{accepted} of {o.slots} spots filled",
                cls="cm-fill",
            ),
            cls="space-y-1 pt-1",
        )
        if o.slots
        else None,
        UrgentLine(o, urgent, accepted),
        Div(
            A(
                "Edit",
                href=f"/org/openings/{o.id}/edit",
                cls="uk-btn " + ButtonT.default,
            )
            if o.status in ("open", "filled")
            else None,
            CopyLink(o.id) if o.status == "open" and (urgent or ahead(o)) else None,
            PlainForm(
                Button("Reopen", cls=ButtonT.default),
                action=f"/org/openings/{o.id}/reopen",
                method="post",
            )
            if reopenable(o)
            else None,
            cls="flex flex-wrap items-center gap-2 pt-1",
        ),
        More(
            Div(
                A(
                    "Photo and event link",
                    href=f"/org/openings/{o.id}/media",
                    cls=SMALL_LINK + " text-sm",
                ),
                UrgentLink(o, urgent, accepted),
                A(  # a page that asks first (close_page)
                    "Close opening",
                    href=f"/org/openings/{o.id}/close",
                    cls="uk-btn " + ButtonT.default,
                )
                if o.status in ("open", "filled")
                else None,
                cls="flex flex-col items-start gap-1.5",
            ),
        ),
        cls="w-full space-y-2 p-4 " + CARD,
    )


def More(*content):
    """The rarely wanted parts of a card, behind one tap (no script)."""
    return Details(
        Summary(
            "More",
            Icon(NEXT, size=16, cls="rotate-90"),
            cls="inline-flex min-h-11 cursor-pointer list-none items-center gap-1 "
            "text-sm font-semibold text-ink-muted underline underline-offset-4 "
            "hover:text-ink [&::-webkit-details-marker]:hidden",
        ),
        *content,
    )


def NeedsYou(waiting, to_mark, screening=0):
    """The strip atop the dashboard: what waits for the coordinator, each part a link to
    where it is dealt with; each part hidden at 0, the strip when all are."""
    if not (waiting or to_mark or screening):
        return None
    link = (
        "inline-flex min-h-11 items-center gap-2 font-bold text-brand-ink underline "
        "underline-offset-4 hover:text-brand"
    )
    return Div(
        P("Needs you", cls="text-sm font-bold text-ink-muted"),
        Div(
            A(
                f"{waiting} volunteer{'' if waiting == 1 else 's'} waiting",
                Span("→", aria_hidden="true"),
                Span(" Inbox", cls="sr-only"),
                href="/org/inbox",
                cls=link,
            )
            if waiting
            else None,
            A(
                f"{screening} waiting for screening",
                Span("→", aria_hidden="true"),
                Span(" Inbox", cls="sr-only"),
                href="/org/inbox",
                cls=link,
            )
            if screening
            else None,
            A(
                f"{to_mark} shift{'' if to_mark == 1 else 's'} to mark",
                Span("→", aria_hidden="true"),
                Span(" Shifts", cls="sr-only"),
                href="/org/shifts",
                cls=link,
            )
            if to_mark
            else None,
            cls="flex flex-wrap items-center gap-x-6",
        ),
        cls="mb-4 rounded-2xl bg-cream px-4 py-2",
    )


def waiting_first(openings, counts):
    """An org's openings in dashboard order: the live ones (open or filled) with
    volunteers waiting, then the other live ones, each soonest start first; then the
    closed, newest first (as data.org_openings gives them)."""
    live = [o for o in openings if o.status in ("open", "filled")]
    live.sort(key=lambda o: (not counts.get(o.id, {}).get("pending"), o.starts_at))
    return live + [o for o in openings if o.status not in ("open", "filled")]


@ar("/org", methods=["GET"])
def org_page(req):
    return org_home(req)


POSTED = "Posted. We'll tell you when a volunteer likes it."


def JustPosted(uid, opening_id):
    """After posting: that it worked, and the card as volunteers see it. Nothing for an
    id that isn't one of the coordinator's openings."""
    if not (opening_id.isascii() and opening_id.isdigit()):
        return None
    try:
        card = data.opening_card(uid, int(opening_id))
    except PermissionError:
        return None
    return Div(
        Alert(POSTED, cls=AlertT.success),
        P("This is the card volunteers see:", cls="font-bold text-ink"),
        # inert: a picture of the card, whose buttons do nothing here
        Div(OpeningCard(card), inert=True, cls="max-w-sm"),
        P(
            "It's for 18 and over, so high school students don't see it. "
            if data.min_age(card["id"]) >= ADULT
            else f"High school students see it too, from {data.min_age(card['id'])}. ",
            A(
                "Change that",
                href=f"/org/openings/{card['id']}/edit",
                cls="font-bold text-brand-ink underline",
            ),
            cls="text-sm text-ink",
        )
        if teens_on()
        else None,
        P(
            "Send its link to people you know: they can sign up from it.",
            cls=TextPresets.muted_sm,
        ),
        Div(
            CopyLink(card["id"]),
            None
            if card["photo"]
            else A(
                "Add a photo",
                href=f"/org/openings/{card['id']}/media",
                cls="uk-btn " + ButtonT.default,
            ),
            cls="flex flex-wrap items-center gap-2",
        ),
        cls="space-y-3 pb-8",
    )


def FirstOpening():
    """What a nonprofit with no openings sees: how it works, in three lines."""
    return Div(
        P("No openings yet. Here is how it works:", cls="font-bold text-ink"),
        Ol(
            Li("Post an opening: what volunteers will do, where and when."),
            Li("Volunteers who like it show up in your Inbox. You choose who comes."),
            Li("After the shift, tap Attended to record their hours."),
            cls="cm-steps space-y-2 text-ink",
        ),
        cls="space-y-3 p-5 " + CARD,
    )


def org_home(req, error=""):
    uid = req.scope["uid"]
    profile = data.get_profile(uid)
    by_org = data.org_openings(uid)
    counts = data.opening_counts(uid)
    held = data.screening_waiting(uid)
    urgent = data.org_urgent_calls(uid)
    sections = []
    for org, _ in data.coordinator_orgs(uid):
        rows = [
            OpeningRow(o, counts.get(o.id, {}), urgent.get(o.id), held.get(o.id, 0))
            for o in waiting_first(by_org.get(org.id, []), counts)
        ]
        sections.append(
            Div(
                Div(
                    H2(org.name, cls=ORG_SECTION),
                    cls="flex flex-wrap items-center gap-2",
                ),
                *(rows or [FirstOpening()]),
                cls="flex flex-col gap-3",
            )
        )
    named = bool(profile.display_name)
    unanswered = len(data.org_unanswered(uid))
    pending = sum(c["pending"] for c in counts.values())
    to_mark = data.org_to_mark(uid)
    return OrgShell(
        "openings",
        # data.org_badges, without re-reading the counts
        {"inbox": pending + unanswered, "shifts": to_mark},
        JustPosted(uid, query(req, "posted")),
        NeedsYou(pending, to_mark, sum(held.values())) if named else None,
        Div(
            H1("Your openings", cls=ORG_TITLE),
            A(
                "Post an opening",
                href="/org/openings/new",
                cls="uk-btn " + ButtonT.primary,
            )
            if named
            else None,
            cls="flex flex-wrap items-center justify-between gap-3 pb-4",
        ),
        A(
            messages_to_answer(unanswered),
            href="/org/inbox",
            cls="mb-4 inline-flex min-h-11 items-center rounded-full bg-brand px-4 "
            "text-sm font-bold text-white hover:bg-brand-strong",
        )
        if unanswered
        else None,
        Alert(error, cls=AlertT.error + " mb-4") if error and named else None,
        None
        if named
        else P(
            "Add your name so volunteers know who you are.",
            cls="pb-3 font-semibold",
        ),
        None
        if named
        else Div(DetailsForm(profile, error or None), cls="max-w-md pb-8"),
        Div(*sections, cls="flex flex-col gap-8"),
        Script(src="/static/share.js", defer=True),
    )


def Group(title, *fields):
    """One card of the opening form: a heading and its fields."""
    return Div(
        H2(title, cls=ORG_SECTION),
        *fields,
        cls="space-y-4 p-5 " + CARD,
    )


FIRST_TIMERS = "Good for first-timers: no experience needed"


def KindOfWork(f):
    """The opening's optional kind-of-work fields; volunteers who want it rank it higher."""
    return (
        Field(
            "Indoors or outdoors? (optional)",
            Choice("setting", SETTING, f.get("setting", ""), "Not said"),
        ),
        Field(
            "How physically active? (optional)",
            Choice("effort", EFFORT, f.get("effort", ""), "Not said"),
        ),
        Field(
            "Group size (optional)",
            Choice("group_size", GROUP, f.get("group_size", ""), "Not said"),
        ),
        LabelCheckboxX(
            FIRST_TIMERS,
            name="first_timer_ok",
            value="1",
            checked=bool(f.get("first_timer_ok")),
        ),
        Field(
            "Languages that help (optional)",
            Checks("languages", LANGUAGES, f.get("languages", ())),
        ),
    )


def Locked(label, value, why):
    """A fact of the opening that the edit form shows but doesn't change, and why."""
    return Div(
        P(label, cls="text-sm font-bold text-ink"),
        P(value, cls="text-ink"),
        P(why, cls=TextPresets.muted_sm),
        cls="space-y-1",
    )


def opening_fields(o):
    """The post form's fields as a posted opening has them, to prefill the edit form."""
    causes = json.loads(o.causes or "[]")
    return {
        "org_id": str(o.org_id),
        "title": o.title,
        "about": o.about,
        "cause": causes[0] if len(causes) == 1 else "",
        "neighborhood": o.neighborhood or "",
        "starts_at": o.starts_at,
        "duration_minutes": str(o.duration_minutes or ""),
        "recurrence": o.recurrence or "",
        "slots": str(o.slots),
        "orientation_required": o.orientation_required or "",
        "notes": o.notes or "",
        "meeting_place": o.meeting_place or "",
        "auto_book": "1" if o.auto_book else "",
        "reply_channel": o.reply_channel or "",
        "adult_only_ok": "1",
        "min_age": str(data.min_age(o.id)),
        "minors_ok": "1" if data.min_age(o.id) < ADULT else "",
        "setting": o.setting or "",
        "effort": o.effort or "",
        "group_size": o.group_size or "",
        "first_timer_ok": o.first_timer_ok,
        "languages": json.loads(o.languages or "[]"),
        "skills": json.loads(o.skills or "[]"),
        "screening": "1" if o.screening_required else "",
        "screening_kind": o.screening_kind or "",
        "screening_url": o.screening_url or "",
        "screening_note": o.screening_note or "",
    }


def OpeningForm(uid, f=None, error=None, editing=None):
    """The post form, or with editing (an opening) the same form prefilled, which saves
    to that opening. There the org, the place and the repeat are shown, not asked; the
    date, time and cause only while data.opening_locks lets them change."""
    f = f or {}
    locks = data.opening_locks(editing.id) if editing else {}
    cause_fixed = bool(editing) and (
        locks["cause"] or len(json.loads(editing.causes or "[]")) != 1
    )
    my_orgs = data.coordinator_orgs(uid)
    org_id = f.get("org_id") or (str(my_orgs[0][0].id) if len(my_orgs) == 1 else "")
    reply_choices = reply_options(bool(data.get_profile(uid).contact_phone))
    reply_channel = (
        f.get("reply_channel")
        if f.get("reply_channel") in dict(reply_choices)
        else (reply_choices[0][0] if len(reply_choices) == 1 else "")
    )
    reply_field = (
        Input(type="hidden", name="reply_channel", value=reply_channel)
        if len(reply_choices) == 1
        else Group(
            "Reaching you",
            Field(
                "Best way to send you interested volunteers?",
                Choice("reply_channel", reply_choices, reply_channel),
            ),
        )
    )
    form = Form(
        Group(
            "The opening",
            Input(type="hidden", name="org_id", value=org_id)
            if len(my_orgs) == 1 or editing
            else Field(
                "Organization",
                Choice("org_id", [(str(o.id), o.name) for o, _ in my_orgs], org_id),
            ),
            Field(
                'Opening title, e.g. "Saturday pantry sorting"',
                TextInput(name="title", value=f.get("title", ""), required=True),
            ),
            Field(
                "What will volunteers do?",
                Textarea(
                    f.get("about", ""),
                    name="about",
                    rows=4,
                    cls="uk-textarea",
                    required=True,
                ),
            ),
            Locked(
                "Cause",
                ", ".join(data.cause_labels(json.loads(editing.causes or "[]"))),
                "It can't change once volunteers have liked this opening, because "
                "they were matched on it."
                if locks["cause"]
                else "This opening has more than one cause, which this form can't edit.",
            )
            if cause_fixed
            else Field(
                "Cause",
                Choice(
                    "cause",
                    [(c.slug, c.label) for c in data.active_causes()],
                    f.get("cause", ""),
                    required=True,
                ),
            ),
        ),
        Group(
            "Where and when",
            Locked(
                "Where",
                editing.neighborhood or "Los Angeles County",
                "The place can't change once posted. Post a new opening for another place.",
            )
            if editing
            else Div(
                Field(
                    "ZIP code",
                    TextInput(
                        name="zip",
                        value=f.get("zip", ""),
                        inputmode="numeric",
                        maxlength="5",
                        required=True,
                    ),
                ),
                Field(
                    "Neighborhood",
                    TextInput(
                        name="neighborhood",
                        value=f.get("neighborhood", ""),
                        placeholder="From the ZIP code",
                    ),
                ),
                cls="grid gap-4 sm:grid-cols-2",
            ),
            Field(
                "Where to meet: address, door, parking (optional)",
                Textarea(
                    f.get("meeting_place", ""),
                    name="meeting_place",
                    rows=2,
                    maxlength=str(LIMITS["meeting_place"]),
                    cls="uk-textarea",
                ),
                P(
                    "Your opening shows only the neighborhood. Volunteers see this once "
                    "their shift is booked, and so does a student's parent.",
                    cls=TextPresets.muted_sm,
                ),
            ),
            Locked(
                "Date and time",
                when(
                    data.next_start(
                        editing.starts_at, editing.recurrence, editing.status
                    ),
                    editing.duration_minutes,
                ),
                "It can't change once volunteers have liked this opening, because they "
                "chose it for that time. Close it and post a new one to move it.",
            )
            if editing and locks["when"]
            else Field(
                "Date and time of the next shift",
                TextInput(
                    name="starts_at",
                    type="datetime-local",
                    value=f.get("starts_at", ""),
                    # an edit may keep a start that has passed
                    min=None
                    if editing
                    else datetime.now(LA).strftime("%Y-%m-%dT%H:%M"),
                    required=True,
                ),
            ),
            None
            if editing and locks["when"]
            else Field(
                "How long is a shift?",
                Choice(
                    "duration_minutes",
                    SHIFT_LENGTHS,
                    f.get("duration_minutes", ""),
                    required=True,
                ),
            ),
            Locked(
                "Repeats",
                label_of(RECURRENCE, editing.recurrence) or "Not said",
                "It can't change once posted.",
            )
            if editing
            else Field(
                "Does it repeat?",
                # no preset: it decides who the opening fits (match.commitment_fits)
                Choice(
                    "recurrence", RECURRENCE, f.get("recurrence", ""), required=True
                ),
            ),
        ),
        Group(
            "Volunteers",
            Field(
                "How many volunteers do you need?",
                TextInput(
                    name="slots",
                    type="number",
                    min=str(max(1, locks.get("accepted", 0))),
                    max="200",
                    inputmode="numeric",
                    value=f.get("slots", ""),
                    required=True,
                ),
                P(
                    f"{locks['accepted']} accepted so far, so it can't go lower.",
                    cls=TextPresets.muted_sm,
                )
                if locks.get("accepted")
                else None,
            ),
            Field(
                "Is an orientation or training required before the first shift?",
                Choice(
                    "orientation_required",
                    ORIENTATION,
                    f.get("orientation_required", ""),
                    # an older opening may have no answer, which an edit may keep
                    required=not editing,
                ),
            ),
            Field(
                "Anything volunteers should know? Shoes, physical demands, parking. (optional)",
                Textarea(f.get("notes", ""), name="notes", rows=3, cls="uk-textarea"),
            ),
            # cm-adult-box (static/theme.css): the note is read with the checkbox
            # (aria-describedby) and shows once the cause is homelessness services (:has(),
            # or .cm-homeless on a form drawn with that cause)
            # cm-screening (static/theme.css): ticking screening shows its kinds and
            # the screened wording of the adults box, with :has() or once redrawn
            Div(
                P(
                    "Homelessness services: group shifts only, like meal service, "
                    "hygiene kits, donation sorting or events. Not case management, "
                    "mentoring or other one-to-one work, unless the opening requires "
                    "your screening.",
                    id="homeless-note",
                    cls="cm-homeless-note text-sm",
                ),
                LabelCheckboxX(
                    SCREENING_REQUIRED,
                    name="screening",
                    value="1",
                    checked=f.get("screening") == "1",
                ),
                P(
                    f"{locks['screening']} volunteer"
                    f"{' is' if locks['screening'] == 1 else 's are'} waiting for you to "
                    "confirm their screening, so this can't be turned off or changed yet.",
                    cls=TextPresets.muted_sm,
                )
                if locks.get("screening")
                else None,
                Fieldset(
                    Legend("Which screening?", cls="uk-form-label mb-1.5"),
                    Div(
                        *[
                            Chip(
                                "radio",
                                "screening_kind",
                                v,
                                label,
                                f.get("screening_kind") == v,
                            )
                            for v, label in SCREENING_KINDS
                        ],
                        cls="flex flex-wrap gap-2",
                    ),
                    cls="cm-screening-kinds",
                ),
                Div(
                    Field(
                        "Link where volunteers do it (optional)",
                        TextInput(
                            name="screening_url",
                            type="url",
                            inputmode="url",
                            maxlength=str(MAX_URL),
                            placeholder="https://",
                            value=f.get("screening_url", ""),
                        ),
                    ),
                    Field(
                        "What should they do? (optional)",
                        Textarea(
                            f.get("screening_note", ""),
                            name="screening_note",
                            rows=3,
                            maxlength=str(LIMITS["screening_note"]),
                            placeholder="Which form to fill in, who pays, how long it takes",
                            cls="uk-textarea",
                        ),
                    ),
                    P(
                        "Volunteers see these once you accept them. Results go to you, "
                        "never to Causematch. Please don't ask for documents or Social "
                        "Security numbers in the chat.",
                        cls=TextPresets.muted_sm,
                    ),
                    cls="cm-screening-kinds space-y-3",
                ),
                Field(
                    "Who can volunteer?",
                    Choice("min_age", AGE_CHOICES, f.get("min_age") or str(ADULT)),
                )
                if teens_on()
                else None,
                Div(
                    LabelCheckboxX(
                        MINORS,
                        name="minors_ok",
                        value="1",
                        checked=bool(f.get("minors_ok")),
                    ),
                    P(
                        "A parent or guardian agrees before a student can like an "
                        "opening. If you use your own permission form, collect it before the "
                        "first shift.",
                        cls=TextPresets.muted_sm,
                    ),
                    cls="cm-minors space-y-2",
                )
                if teens_on()
                else None,
                LabelCheckboxX(
                    Span(
                        Span(ADULT_ONLY, cls="cm-adult-plain"),
                        Span(ADULT_SCREENED, cls="cm-adult-screened"),
                        Span(ADULT_STUDENTS, cls="cm-adult-students")
                        if teens_on()
                        else None,
                    ),
                    name="adult_only_ok",
                    value="1",
                    checked=bool(f.get("adult_only_ok")),
                    required=True,
                    aria_describedby="homeless-note",
                ),
                # hidden by static/theme.css, and off (data._books_itself), when it needs
                # their screening or welcomes students
                Div(
                    LabelCheckboxX(
                        "Book volunteers automatically",
                        name="auto_book",
                        value="1",
                        checked=f.get("auto_book") == "1",
                    ),
                    P(
                        "Fastest for everyone: a Like books the shift, until your spots "
                        "are full. The volunteer sees where to meet, and we email you each "
                        "time. Leave it off to say yes to each person yourself.",
                        cls=TextPresets.muted_sm,
                    ),
                    cls="cm-auto-book space-y-1 border-t border-line pt-3",
                ),
                cls="cm-adult-box space-y-3 rounded-2xl border border-line p-4"
                + (" cm-screening" if f.get("screening") == "1" else ""),
            ),
        ),
        reply_field,
        Details(
            Summary(
                "More details (optional)",
                cls="cursor-pointer py-3 font-bold text-ink",  # a 44 px tap target
            ),
            Div(
                H2("Kind of work", cls=ORG_SECTION),
                *KindOfWork(f),
                Field(
                    f"Skills that help (optional, up to {MAX_OPENING_SKILLS})",
                    Checks("skills", SKILLS, f.get("skills", ())),
                ),
                cls="mt-4 space-y-4",
            ),
            open=bool(
                any(
                    f.get(k)
                    for k in ("setting", "effort", "group_size", "first_timer_ok")
                )
                or f.get("languages")
                or f.get("skills")
            ),
            cls="p-5 " + CARD,
        ),
        Button(
            "Save changes" if editing else "Post opening",
            cls=ButtonT.primary + " w-full h-12 text-lg",
        ),
        A("Cancel", href="/org", cls=SMALL_LINK + " block text-center"),
        action=f"/org/openings/{editing.id}/edit" if editing else "/org/openings/new",
        method="post",
        # without :has() (static/theme.css), a redrawn form still shows the note
        cls="space-y-4"
        + (" cm-homeless" if f.get("cause") == "homelessness-services" else ""),
    )
    return OrgShell(
        "openings",
        data.org_badges(uid),
        Div(
            H1("Edit opening" if editing else "Post an opening", cls=ORG_TITLE),
            P(
                "Volunteers already accepted are told in their chat what you change."
                if editing
                else "Volunteers who fit see it after you post it. You can close it any time.",
                cls=TextPresets.muted_sm + " mt-1 mb-4",
            ),
            Alert(error, cls=AlertT.error + " mb-4")
            if error and not show_error(form, error)
            else None,
            form,
            None
            if editing
            else Script(
                src="/static/zip.js", defer=True
            ),  # the neighborhood, from the ZIP
            cls="mx-auto max-w-2xl",
        ),
    )


@ar("/org/details", methods=["POST"])
async def save_details(req):
    form = await str_form(req)
    if form is None:
        return Refusal(400)
    return await run_in_threadpool(_sync_save_details, req, form)


def _sync_save_details(req, form):
    uid = req.scope["uid"]
    back = form.get("back")
    back = back if back in ("/org", "/org/organization") else "/org"
    name = form.get("name", "").strip()
    error = None
    if not name or len(name) > 80:
        error = "Enter your name and role (80 characters at most)."
    elif hidden_chars(name):
        error = HIDDEN_CHARS_MESSAGE
    if error:
        if back == "/org":
            return org_home(req, error)
        # here, not at the top: org_profile imports this module
        from app.routes.org_profile import OrganizationPage

        return OrganizationPage(uid, details_error=error)
    # no phone for now: the form has none, and a number already stored stays
    data.set_coordinator_details(uid, name, data.get_profile(uid).contact_phone or "")
    return Redirect(back)


@ar("/org/zip", methods=["GET"])
def zip_neighborhood_json(req):
    """{"neighborhood": ...} for the opening form's ZIP (static/zip.js), "" when unknown:
    a lookup in a local table, nothing stored."""
    zip_code = query(req, "zip")
    hood = zip_neighborhood(zip_code) if re.fullmatch(r"[0-9]{5}", zip_code) else None
    return JSONResponse({"neighborhood": hood or ""})


@ar("/org/openings/new", methods=["GET"])
def new_opening_page(req):
    if not data.get_profile(req.scope["uid"]).display_name:
        return Redirect("/org")  # volunteers see who is asking: name first
    return OpeningForm(req.scope["uid"])


@ar("/org/openings/new", methods=["POST"])
async def new_opening_save(req):
    form = await str_form(req)
    if form is None:
        return Refusal(400)
    return await run_in_threadpool(_sync_new_opening_save, req, form)


def opening_input(form):
    """The post form's answers, trimmed, by field name."""
    text = lambda k: form.get(k, "").strip()
    return {
        **{k: text(k) for k in LIMITS},
        "skills": form.getlist("skills"),
        "org_id": text("org_id"),
        "cause": text("cause"),
        "zip": text("zip"),
        "starts_at": text("starts_at"),
        "duration_minutes": text("duration_minutes"),
        "recurrence": text("recurrence"),
        "slots": text("slots"),
        "orientation_required": text("orientation_required"),
        "reply_channel": text("reply_channel"),
        "adult_only_ok": form.get("adult_only_ok"),
        "setting": text("setting"),
        "effort": text("effort"),
        "group_size": text("group_size"),
        "first_timer_ok": form.get("first_timer_ok"),
        "languages": form.getlist("languages"),
        "screening": form.get("screening"),
        "min_age": text("min_age"),
        "minors_ok": form.get("minors_ok"),
        "auto_book": form.get("auto_book"),
        "screening_kind": text("screening_kind"),
        "screening_url": text("screening_url"),
    }


def opening_error(f, profile, skip=()):
    """(the first thing wrong with the post form's answers as a message, else None; the
    ZIP's (lat, lon); the start as a datetime). skip: parts an edit leaves alone, of
    "cause", "where" (ZIP), "when" (start and length), "repeat", "orientation" and "reply", whose
    answers aren't checked (an edit keeps what the opening has, even a seed's blank)."""
    if not re.fullmatch(r"[0-9]{1,18}", f["org_id"]):
        return Wrong("org_id", "Please choose your organization."), None, None
    for k, n in LIMITS.items():
        if len(f[k]) > n:
            return Wrong(k, f"Too long: {n} characters at most."), None, None
        if hidden_chars(
            f[k], multiline=k in ("about", "notes", "screening_note", "meeting_place")
        ):
            return Wrong(k, HIDDEN_CHARS_MESSAGE), None, None
    if not f["title"]:
        return Wrong("title", "Give the opening a title."), None, None
    if not f["about"]:
        return Wrong("about", "Say what volunteers will do."), None, None
    if "cause" not in skip and f["cause"] not in {c.slug for c in data.active_causes()}:
        return Wrong("cause", "Please pick a cause from the list."), None, None
    latlon = start = None
    if "where" not in skip:
        if not re.fullmatch(r"[0-9]{5}", f["zip"]):
            return Wrong("zip", "Enter a five-digit ZIP code, like 90012."), None, None
        latlon = zip_latlon(f["zip"])
        if not latlon:
            return (
                Wrong(
                    "zip",
                    "Openings must be in Los Angeles County for now. Check the ZIP code.",
                ),
                None,
                None,
            )
        f["neighborhood"] = f["neighborhood"] or zip_neighborhood(f["zip"])
    if "when" not in skip:
        try:
            start = datetime.strptime(f["starts_at"], "%Y-%m-%dT%H:%M")
        except ValueError:
            return (
                Wrong("starts_at", "Please enter the date and time of the next shift."),
                None,
                None,
            )
        now = datetime.now(LA)
        local = start.replace(tzinfo=LA)
        if local.astimezone(UTC).astimezone(LA).replace(tzinfo=None) != start:
            return (
                Wrong(
                    "starts_at",
                    "That time doesn't exist (clocks skip it). Pick another time.",
                ),
                None,
                None,
            )
        if local <= now:
            return (
                Wrong("starts_at", "The next shift has to be in the future."),
                None,
                None,
            )
        if local > now + MAX_AHEAD:
            return (
                Wrong("starts_at", "The next shift must be within the next 12 months."),
                None,
                None,
            )
        if f["duration_minutes"] not in {v for v, _ in SHIFT_LENGTHS}:
            return (
                Wrong("duration_minutes", "Please say how long a shift is."),
                None,
                None,
            )
    if "repeat" not in skip and f["recurrence"] not in {v for v, _ in RECURRENCE}:
        return (
            Wrong("recurrence", "Please say whether the opening repeats."),
            None,
            None,
        )
    if not re.fullmatch(r"[0-9]{1,3}", f["slots"]) or not 1 <= int(f["slots"]) <= 200:
        return (
            Wrong("slots", "Volunteers needed must be a number from 1 to 200."),
            None,
            None,
        )
    if (
        not set(f["skills"]) <= {v for v, _ in SKILLS}
        or len(set(f["skills"])) > MAX_OPENING_SKILLS
    ):
        return prefs.UNRECOGNIZED, None, None
    if "orientation" not in skip and f["orientation_required"] not in {
        v for v, _ in ORIENTATION
    }:
        return (
            Wrong(
                "orientation_required", "Please say whether an orientation is required."
            ),
            None,
            None,
        )
    if (
        f["setting"] not in {v for v, _ in SETTING} | {""}
        or f["effort"] not in {v for v, _ in EFFORT} | {""}
        or f["group_size"] not in {v for v, _ in GROUP} | {""}
        or f["first_timer_ok"] not in (None, "1")
        or not set(f["languages"]) <= {v for v, _ in LANGUAGES}
        or f["screening"] not in (None, "", "1")
        or f["screening_kind"] not in {v for v, _ in SCREENING_KINDS} | {""}
    ):
        return prefs.UNRECOGNIZED, None, None
    screened = f["screening"] == "1"
    if screened and not f["screening_kind"]:
        return (
            Wrong("screening", "Please say which screening volunteers go through."),
            None,
            None,
        )
    if screened and f["screening_url"]:
        url = https_url(f["screening_url"])
        if not url:
            return (
                Wrong(
                    "screening_url",
                    "The link must be a full web address starting with https://.",
                ),
                None,
                None,
            )
        f["screening_url"] = url
    if "reply" not in skip and f["reply_channel"] not in {
        v for v, _ in reply_options(bool(profile.contact_phone))
    }:
        return (
            Wrong(
                "reply_channel",
                "Please choose how we should send you interested volunteers.",
            ),
            None,
            None,
        )
    if f["min_age"] and (
        f["min_age"] not in dict(AGE_CHOICES)
        or (f["min_age"] != str(ADULT) and not teens_on() and "age" not in skip)
    ):
        return prefs.UNRECOGNIZED, None, None
    if (f["min_age"] or str(ADULT)) != str(ADULT) and f["minors_ok"] != "1":
        return (
            Wrong("minors_ok", "Please confirm how students are looked after."),
            None,
            None,
        )
    if f["adult_only_ok"] != "1":
        return (
            Wrong(
                "adult_only_ok",
                "Please confirm the opening is for adults and that you run your own "
                "screening."
                if screened
                else "Please confirm the opening is for adults with no one-to-one contact.",
            ),
            None,
            None,
        )
    return None, latlon, start


def _sync_new_opening_save(req, form):
    uid = req.scope["uid"]
    profile = data.get_profile(uid)
    if not profile.display_name:
        return Redirect("/org")
    f = opening_input(form)
    error, latlon, start = opening_error(f, profile)
    if error:
        return OpeningForm(uid, f, error)
    try:
        opening_id = data.create_opening(
            uid,
            int(f["org_id"]),
            title=f["title"],
            about=f["about"],
            cause=f["cause"],
            lat=latlon[0],
            lon=latlon[1],
            neighborhood=f["neighborhood"],
            starts_at=start.isoformat(timespec="minutes"),
            duration_minutes=int(f["duration_minutes"]),
            recurrence=f["recurrence"],
            slots=int(f["slots"]),
            orientation_required=f["orientation_required"],
            skills=f["skills"],
            notes=f["notes"],
            meeting_place=f["meeting_place"],
            auto_book=f["auto_book"] == "1",
            reply_channel=f["reply_channel"],
            setting=f["setting"],
            effort=f["effort"],
            group_size=f["group_size"],
            first_timer_ok=f["first_timer_ok"] == "1",
            languages=f["languages"],
            screening_required=f["screening"] == "1",
            screening_kind=f["screening_kind"] or None,
            screening_url=f["screening_url"],
            screening_note=f["screening_note"],
            min_age=int(f["min_age"] or ADULT),
        )
    except PermissionError:
        return Refusal(403)
    return Redirect(f"/org?posted={opening_id}")


@ar("/org/openings/{opening_id}/edit", methods=["GET"])
def edit_opening_page(req, opening_id: int):
    uid = req.scope["uid"]
    try:
        o = data.coordinator_opening(uid, opening_id)
    except PermissionError:
        return Refusal(403)
    if o.status == "closed":  # reopen it first
        return Redirect("/org")
    return OpeningForm(uid, opening_fields(o), editing=o)


@ar("/org/openings/{opening_id}/edit", methods=["POST"])
async def edit_opening_save(req, opening_id: int):
    form = await str_form(req)
    if form is None:
        return Refusal(400)
    return await run_in_threadpool(_sync_edit_opening_save, req, opening_id, form)


def _sync_edit_opening_save(req, opening_id, form):
    uid = req.scope["uid"]
    try:
        o = data.coordinator_opening(uid, opening_id)
        locks = data.opening_locks(o.id)
        fixed = opening_fields(o)
        f = opening_input(form)
        # what the form doesn't ask or may not change is the opening's own, unchecked
        skip = {"where", "repeat"}
        if f["orientation_required"] == fixed["orientation_required"]:
            skip.add("orientation")
        if f["reply_channel"] == fixed["reply_channel"]:
            skip.add("reply")
        f["org_id"], f["recurrence"] = fixed["org_id"], fixed["recurrence"]
        if not teens_on() or not f["min_age"]:  # not asked: the opening keeps its own
            f["min_age"], f["minors_ok"] = fixed["min_age"], fixed["minors_ok"]
            skip.add("age")
        if locks["cause"] or not fixed["cause"]:
            skip.add("cause")
        if locks["when"]:
            f["starts_at"], f["duration_minutes"] = (
                fixed["starts_at"],
                fixed["duration_minutes"],
            )
        if (f["starts_at"], f["duration_minutes"]) == (
            fixed["starts_at"],
            fixed["duration_minutes"],
        ):
            skip.add("when")  # unchanged: it may even have started by now
        error, _, start = opening_error(f, data.get_profile(uid), skip)
        if error:
            return OpeningForm(uid, {**fixed, **f}, error, editing=o)
        changes = {
            "title": f["title"],
            "about": f["about"],
            "notes": f["notes"],
            "meeting_place": f["meeting_place"],
            "auto_book": f["auto_book"] == "1",
            "slots": int(f["slots"]),
            "orientation_required": f["orientation_required"],
            "reply_channel": f["reply_channel"],
            "skills": f["skills"],
            "setting": f["setting"],
            "effort": f["effort"],
            "group_size": f["group_size"],
            "first_timer_ok": f["first_timer_ok"] == "1",
            "languages": f["languages"],
            "screening_required": f["screening"] == "1",
            "screening_kind": (f["screening_kind"] or None)
            if f["screening"] == "1"
            else None,
            "screening_url": f["screening_url"] if f["screening"] == "1" else None,
            "screening_note": f["screening_note"] if f["screening"] == "1" else None,
        }
        if "age" not in skip:
            changes["min_age"] = int(f["min_age"])
        if "cause" not in skip:
            changes["cause"] = f["cause"]
        if "when" not in skip:
            changes["starts_at"] = start.isoformat(timespec="minutes")
            changes["duration_minutes"] = int(f["duration_minutes"])
        try:
            told = data.update_opening(uid, o.id, **changes)
        except ValueError as e:
            return OpeningForm(uid, {**fixed, **f}, str(e), editing=o)
        # going to the wrong door is worse than one more email
        if "where to meet" in told:
            for match_id in data.booked_matches(uid, o.id):
                notify.after(req, notify.on_place_changed, match_id)
    except PermissionError:
        return Refusal(403)
    return Redirect("/org")


@ar("/org/openings/{opening_id}/reopen", methods=["POST"])
def reopen(req, opening_id: int):
    try:
        data.reopen_opening(req.scope["uid"], opening_id)
    except PermissionError:
        return Refusal(403)
    except ValueError:  # not closed, or started: the dashboard shows it as it is
        pass
    return Redirect("/org")


@ar("/org/openings/{opening_id}/close", methods=["GET"])
def close_page(req, opening_id: int):
    """Asks before close_opening: it cancels the booked volunteers' upcoming shifts."""
    uid = req.scope["uid"]
    try:
        o = data.opening_to_close(uid, opening_id)
    except PermissionError:
        return Refusal(403)
    except ValueError:  # closed already: the dashboard shows it as it is
        return Redirect("/org")
    names = o["booked"]
    who = (
        ", ".join(names[:-1]) + f" and {names[-1]}"
        if len(names) > 1
        else "".join(names)
    )
    return OrgShell(
        "openings",
        data.org_badges(uid),
        Div(
            H1(f"Close {o['title']}?", cls=ORG_TITLE + " pb-4"),
            Div(
                P(
                    f"{who} {'has' if len(names) == 1 else 'have'} an upcoming shift. "
                    "Closing cancels their upcoming shifts, and each of them gets a "
                    "message in their chat and a notice of it."
                    if names
                    else "Nobody has an upcoming shift on it.",
                    cls="text-ink",
                ),
                P(
                    "It leaves volunteers' decks. Past shifts and their hours stay.",
                    cls=TextPresets.muted_sm,
                ),
                PlainForm(
                    Button("Close opening", cls=ButtonT.primary),
                    A("Back", href="/org", cls=SMALL_LINK),
                    action=f"/org/openings/{opening_id}/close",
                    method="post",
                    cls="flex items-center gap-4 pt-2",
                ),
                cls="space-y-3 p-5 " + CARD,
            ),
            cls="max-w-md",
        ),
    )


@ar("/org/openings/{opening_id}/close", methods=["POST"])
def close(req, opening_id: int):
    try:
        told = data.close_opening(req.scope["uid"], opening_id)
    except PermissionError:
        return Refusal(403)
    for match_id in told:
        notify.after(req, notify.on_ended, match_id)
    notify.after(req, notify.on_student_shifts_all)
    return Redirect("/org")


URGENT_ERRORS = {
    "not open": "This opening is filled or closed, so it can't take a last-minute call.",
    "screening": "Volunteers must clear your screening before their first shift, so "
    "this opening can't take a last-minute call.",
    "already": "This opening already has a last-minute call. Stop it first to post another.",
    "time": "Pick a time in the next 48 hours.",
    "limit": f"You can post {data.URGENT_PER_DAY} last-minute calls a day. Try again tomorrow.",
}
AUTO_ACCEPT = (
    "Accept the first ones who say yes, up to that number, without asking me "
    "(they go straight on the schedule)"
)


def UrgentPage(uid, opening_id, f=None, error=None):
    """Post "need N more for <time within 48 hours>" on an open opening."""
    o = data.coordinator_opening(uid, opening_id)
    spots = data.open_spots(uid, opening_id)
    f = f or {}
    # the opening's own start when it is soon enough
    start = data.next_start(o.starts_at, o.recurrence, o.status)
    default = start if urgent_possible(start) else ""
    return OrgShell(
        "openings",
        data.org_badges(uid),
        A("Back to your openings", href="/org", cls=SMALL_LINK + " mb-2 text-sm"),
        H1("Last-minute call", cls=ORG_TITLE),
        P(o.title, cls="pb-4 font-semibold text-ink-muted"),
        Form(
            P(
                "Short of people in the next 48 hours? Volunteers nearby who are free "
                "and turned on last-minute calls see this opening first, and get "
                + ("a text or email" if notify.texts_on() else "an email")
                + f". You can post {data.URGENT_PER_DAY} a day.",
                cls=TextPresets.muted_sm,
            ),
            Field(
                "When do you need them? (within 48 hours)",
                TextInput(
                    name="starts_at",
                    type="datetime-local",
                    value=f.get("starts_at", default),
                    required=True,
                ),
            ),
            Field(
                f"How many more people? (up to {spots}, the open spots)",
                TextInput(
                    name="needed",
                    type="number",
                    inputmode="numeric",
                    min="1",
                    max=str(max(spots, 1)),
                    value=f.get("needed", "1"),
                    required=True,
                ),
            ),
            LabelCheckboxX(
                AUTO_ACCEPT,
                name="auto_accept",
                value="1",
                checked=f.get("auto_accept") == "1",
            ),
            Alert(error, cls=AlertT.error) if error else None,
            Button("Post last-minute call", cls=ButtonT.primary),
            action=f"/org/openings/{o.id}/urgent",
            method="post",
            cls="max-w-md space-y-4 p-5 " + CARD,
        ),
    )


@ar("/org/openings/{opening_id}/urgent", methods=["GET"])
def urgent_page(req, opening_id: int):
    try:
        return UrgentPage(req.scope["uid"], opening_id)
    except PermissionError:
        return Refusal(403)


@ar("/org/openings/{opening_id}/urgent", methods=["POST"])
async def urgent_save(req, opening_id: int):
    form = await str_form(req)
    if form is None:
        return Refusal(400)
    return await run_in_threadpool(_sync_urgent_save, req, opening_id, form)


def _sync_urgent_save(req, opening_id, form):
    uid = req.scope["uid"]
    f = {
        "starts_at": form.get("starts_at", "").strip(),
        "needed": form.get("needed", "").strip(),
        "auto_accept": form.get("auto_accept"),
    }
    try:
        spots = data.open_spots(uid, opening_id)

        def fail(msg):
            return UrgentPage(uid, opening_id, f, msg)

        try:
            start = datetime.strptime(f["starts_at"], "%Y-%m-%dT%H:%M")
        except ValueError:
            return fail(URGENT_ERRORS["time"])
        local = start.replace(tzinfo=LA)
        if local.astimezone(UTC).astimezone(LA).replace(tzinfo=None) != start:
            return fail("That time doesn't exist (clocks skip it). Pick another time.")
        needs = f"How many more people: a number from 1 to {spots}."
        if not re.fullmatch(r"[0-9]{1,3}", f["needed"]):
            return fail(needs)
        if f["auto_accept"] not in (None, "1"):
            return fail(prefs.UNRECOGNIZED)
        try:
            data.post_urgent_call(
                uid,
                opening_id,
                start.isoformat(timespec="minutes"),
                int(f["needed"]),
                f["auto_accept"] == "1",
            )
        except ValueError as e:
            return fail(URGENT_ERRORS.get(str(e), needs))
    except PermissionError:
        return Refusal(403)
    return Redirect("/org")


@ar("/org/openings/{opening_id}/urgent/close", methods=["POST"])
def urgent_close(req, opening_id: int):
    try:
        data.close_urgent_call(req.scope["uid"], opening_id)
    except PermissionError:
        return Refusal(403)
    return Redirect("/org")


def label_of(options, value):
    return dict(options).get(value, "")


INBOX_NOTICE = {
    "decided": "Someone already decided that one.",
    "full": "That opening is full. You can decline instead, or post another opening.",
    "closed": "That opening is closed. Reopen it to accept, or decline instead.",
    "full_screening": "That opening is full, counting the volunteers waiting for your "
    "screening. Raise the spots or decline this like.",
    "reported": "Thanks. A Causematch admin will review the report.",
    "blocked": "Blocked.",
    "late": "Too late to undo that one.",
    "screened": "Confirmed. The volunteer will find a note in the chat.",
    "screening_full": "That opening is full, so there is no spot to book.",
}


def Fact(term, value):
    return P(Span(f"{term}: ", cls="font-bold"), value, cls="text-sm text-ink")


def ShiftFacts(m):
    """What the like is for: the shift's date and time, the spots left, and whether it
    falls in the volunteer's usual times (nothing under a block)."""
    return Div(
        P(
            when(m["starts_at"], m["duration_minutes"]),
            f" · {m['spots_left']} of {m['slots']} spot{'' if m['slots'] == 1 else 's'} left",
            cls="text-sm font-semibold text-ink",
        ),
        P(
            "Fits their usual times" if m["fits"] else "Outside their usual times",
            cls="text-sm text-ink-muted",
        )
        if m["fits"] is not None
        else None,
        cls="mt-1",
    )


def Declined(m):
    """The note after a Decline, until the undo window closes: nothing was sent yet."""
    return Div(
        P(
            f"Declined. {m['name']} hasn't been told yet.",
            cls="text-sm font-semibold text-ink",
        ),
        PlainForm(
            Button(
                "Undo",
                cls="min-h-11 px-2 text-sm font-semibold text-brand-ink underline "
                "underline-offset-4 hover:text-brand",
            ),
            action=f"/org/matches/{m['id']}/undo",
            method="post",
        ),
        cls="flex flex-wrap items-center justify-between gap-x-3 p-4 " + CARD,
    )


def VolunteerFacts(m):
    """What the volunteer agreed to share: their words, then the facts."""
    return Div(
        P(m["bio"], cls="whitespace-pre-line text-sm text-ink") if m["bio"] else None,
        Div(
            Fact(
                "Age",
                f"{m['age']}. "
                + ("Parent agreed" if m["parent_agreed"] else "No parent's permission"),
            )
            if m["age"]
            else None,
            Fact("Interests", ", ".join(m["interests"])) if m["interests"] else None,
            Fact("Causes", ", ".join(m["causes"]) or "none given"),
            Fact(
                "Available",
                ", ".join(label_of(AVAILABILITY, a) for a in m["availability"])
                or "any",
            ),
            Fact("Speaks", ", ".join(m["languages"])) if m["languages"] else None,
            Fact("Neighborhood", m["neighborhood"] or "not given"),
            Fact("Wants to help", label_of(FREQUENCY, m["frequency"]) or "not given"),
            cls="space-y-1 rounded-2xl bg-cream p-3",
        ),
        cls="space-y-3",
    )


def ReportBlock(m, *first):
    # links in a flex row with a gap: never run together ("shiftReport")
    return Div(
        *first,
        A("Report", href=f"/org/matches/{m['id']}/report", cls=SMALL_LINK),
        A("Block", href=f"/org/matches/{m['id']}/block", cls=SMALL_LINK),
        cls="flex flex-wrap gap-x-5 text-sm",
    )


def WaitingRow(m):
    """A like to answer: who, for what, what they shared, Accept or Decline."""
    accept = (
        P(
            "This opening is closed. Reopen it to accept."
            if m["reopenable"]
            else "This opening is closed.",
            cls="text-sm text-ink-muted",
        )
        if m["closed"]
        else Pill("Full", "off")
        if m["full"]
        else Button("Accept", name="decision", value="accept", cls=ButtonT.primary)
    )
    return Div(
        Div(
            VolunteerHeader(m["name"], m["photo_key"], m["pronouns"]),
            P(f"Interested in: {m['opening']}", cls=TextPresets.muted_sm + " mt-1"),
            ShiftFacts(m),
        ),
        VolunteerFacts(m),
        PlainForm(
            accept,
            # plain text, apart from Accept: a mis-tap costs one Undo, not a lost volunteer
            Button(
                "Decline",
                name="decision",
                value="decline",
                cls="ml-auto min-h-11 px-3 text-sm font-semibold text-ink-muted "
                "underline underline-offset-4 hover:text-ink",
            ),
            action=f"/org/matches/{m['id']}/decide",
            method="post",
            cls="flex flex-wrap items-center gap-3",
        ),
        More(ReportBlock(m)),
        cls="w-full space-y-3 p-4 " + CARD,
    )


def DecidedRow(m):
    """An answered like, kept short: who, for what, the chat. The rest is under More."""
    going = m["status"] == "accepted" and not m["screening_pending"]
    return Div(
        Div(
            Div(
                VolunteerHeader(m["name"], m["photo_key"], m["pronouns"]),
                P(m["opening"], cls=TextPresets.muted_sm + " mt-1"),
                cls="min-w-0 flex-1",
            ),
            Div(
                status_pill(MATCH_STATUS, m["status"], "org"),
                Pill("Screening pending", "wait") if m["screening_pending"] else None,
                cls="flex flex-col items-end gap-1.5",
            ),
            cls="flex items-start gap-3",
        ),
        # the first shift waits for this: the nonprofit ran its own screening off the app;
        # the page it opens asks first (screening_page)
        A(
            "Confirm screening",
            href=f"/org/matches/{m['id']}/screening",
            cls="uk-btn uk-btn-primary",
        )
        if m["screening_pending"]
        else None,
        Div(
            A("Chat", href=f"/org/chat/{m['id']}", cls=SMALL_LINK + " text-sm")
            if m["status"] in ("accepted", "withdrawn")
            else None,
            More(
                Div(
                    VolunteerFacts(m),
                    RepeatForm(m["id"]) if going and m["weekly"] else None,
                    ReportBlock(
                        m,
                        A(
                            "Schedule another shift",
                            href=f"/org/matches/{m['id']}/shifts/new",
                            cls=SMALL_LINK,
                        )
                        if going
                        else None,
                    ),
                    cls="space-y-3",
                )
            ),
            cls="flex flex-wrap items-start gap-x-5",
        ),
        cls="w-full space-y-1 p-4 " + CARD,
    )


def UnansweredRow(c):
    """A chat whose latest message is the volunteer's: who, for what, what they said."""
    return A(
        VolunteerHeader(c["name"], c["photo_key"]),
        P(f"About: {c['opening']}", cls=TextPresets.muted_sm),
        P(c["body"], cls="line-clamp-2 whitespace-pre-line text-ink"),
        Span("Reply", cls="text-sm font-bold text-brand underline"),
        href=f"/org/chat/{c['id']}",
        cls="block space-y-2 p-4 hover:border-brand " + CARD,
    )


def InboxSection(title, rows, empty=None):
    if not rows and empty is None:
        return None
    return Div(
        H2(title, cls=ORG_SECTION),
        *(rows or [P(empty, cls=TextPresets.muted_sm)]),
        cls="flex flex-col gap-3",
    )


@ar("/org/inbox", methods=["GET"])
def inbox(req):
    notice = query(req, "notice")
    chat_id = query(req, "match")
    chat_id = chat_id if chat_id.isascii() and chat_id.isdigit() else ""
    declined = query(req, "declined")
    uid = req.scope["uid"]
    box = data.org_inbox(uid)
    # the decline just made, while the volunteer has still been told nothing of it
    undo = [m for m in box["decided"] if m["undoable"] and str(m["id"]) == declined]
    unanswered = data.org_unanswered(uid)
    return OrgShell(
        "inbox",
        data.org_badges(uid),
        H1("Volunteer inbox", cls=ORG_TITLE + " pb-4"),
        Alert(
            INBOX_NOTICE[notice],
            cls=(AlertT.success if notice == "screened" else AlertT.warning) + " mb-4",
        )
        if notice in INBOX_NOTICE
        else None,
        Alert(
            "Accepted · ",
            A("Say hi", href=f"/org/chat/{chat_id}", cls=SMALL_LINK),
            cls=AlertT.success + " mb-4",
        )
        if notice == "accepted" and chat_id
        else None,
        Div(
            InboxSection(
                messages_to_answer(len(unanswered)),
                [UnansweredRow(c) for c in unanswered],
            ),
            cls="pb-8 lg:max-w-[calc(50%-1rem)]",
        )
        if unanswered
        else None,
        Div(
            InboxSection(
                "Waiting for you",
                [*map(Declined, undo), *map(WaitingRow, box["pending"])],
                "No one is waiting.",
            ),
            Div(
                InboxSection(
                    "Decided", [DecidedRow(m) for m in box["decided"]], "Nothing yet."
                ),
                InboxSection("Past matches", [DecidedRow(m) for m in box["past"]]),
                cls="flex flex-col gap-8",
            ),
            cls="grid items-start gap-8 lg:grid-cols-2",
        ),
    )


@ar("/org/matches/{match_id}/decide", methods=["POST"])
async def decide(req, match_id: int):
    form = await str_form(req)
    decision = form.get("decision") if form else None
    if decision not in ("accept", "decline"):
        return Refusal(400)
    return await run_in_threadpool(_sync_decide, req, decision, match_id)


def _sync_decide(req, decision, match_id: int):
    try:
        data.decide(req.scope["uid"], match_id, decision == "accept", undoable=True)
    except PermissionError:
        return Refusal(403)
    except ValueError as e:
        notice = (
            "closed"
            if str(e) == "opening closed"
            else "full_screening"
            if "screening" in str(e)
            else "full"
            if "slots" in str(e)
            else "decided"
        )
        return Redirect(f"/org/inbox?notice={notice}")
    if decision == "accept":
        notify.after(req, notify.on_accepted, match_id)
        notify.after(req, notify.on_student_shifts_all)
        return Redirect(f"/org/inbox?notice=accepted&match={match_id}")
    return Redirect(f"/org/inbox?declined={match_id}")


@ar("/org/matches/{match_id}/screening", methods=["GET"])
def screening_page(req, match_id: int):
    """Asks before confirm_screening: it books a shift and is remembered for the org."""
    try:
        hold = data.screening_to_confirm(req.scope["uid"], match_id)
    except PermissionError:
        return Refusal(403)
    except ValueError:
        return Redirect("/org/inbox?notice=decided")
    books = (
        f"This books their shift on {when(hold['starts_at'])}"
        if hold["starts_at"]
        else "The opening has started, so no shift is booked"
    )
    return Shell(
        req.scope["uid"],
        "/org/inbox",
        f"Confirm that {hold['name']} cleared your {hold['screening']}?",
        P(
            f"{books} and we'll remember the clearance for your nonprofit.",
            cls="text-ink",
        ),
        PlainForm(
            Button("Confirm", cls=ButtonT.primary),
            A("Back", href="/org/inbox", cls=SMALL_LINK),
            action=f"/org/matches/{match_id}/screening",
            method="post",
            cls="flex items-center gap-4 pt-2",
        ),
    )


@ar("/org/matches/{match_id}/screening", methods=["POST"])
async def confirm_screening(req, match_id: int):
    return await run_in_threadpool(_sync_confirm_screening, req, match_id)


def _sync_confirm_screening(req, match_id: int):
    try:
        cleared = data.confirm_screening(req.scope["uid"], match_id)
    except PermissionError:
        return Refusal(403)
    except ValueError as e:
        notice = "screening_full" if str(e) == "no slots left" else "decided"
        return Redirect(f"/org/inbox?notice={notice}")
    for mid, shift_id in cleared:
        if shift_id:
            notify.after(req, notify.on_shift_added, shift_id)
        else:  # no shift: only the app's chat line says so
            notify.after(req, notify.on_new_message, mid, data.SYSTEM_SENDER)
    notify.after(req, notify.on_student_shifts_all)
    return Redirect("/org/inbox?notice=screened")


@ar("/org/matches/{match_id}/undo", methods=["POST"])
async def undo_decline(req, match_id: int):
    return await run_in_threadpool(_sync_undo, req, match_id)


def _sync_undo(req, match_id: int):
    try:
        data.undo_decline(req.scope["uid"], match_id)
    except PermissionError:
        return Refusal(403)
    except ValueError:
        return Redirect("/org/inbox?notice=late")
    return Redirect("/org/inbox")
