import re

from fasthtml.common import (
    H1,
    H2,
    A,
    Button,
    Details,
    Dialog,
    Div,
    Fieldset,
    Hidden,
    HttpHeader,
    Img,
    Legend,
    P,
    Redirect,
    Script,
    Span,
    Summary,
)
from fasthtml.common import Form as PlainForm
from monsterui.all import Container
from starlette.concurrency import run_in_threadpool

from app import data, prefs
from app.choices import MAX_MINUTES, ORIENTATION_SHORT, PROGRAMS
from app.forms import bad_request, query, str_form
from app.routes.prefs import Chip
from app.routes.teens import PARENT_NOTICES, ParentNote
from app.ui import (
    BOOK,
    CALENDAR,
    CARD,
    CAUSE_CHIP,
    CROSS,
    HEART,
    ORG_SECTION,
    PEOPLE,
    PIN,
    SMALL_LINK,
    AddToHomeScreen,
    Avatar,
    CauseChip,
    EventLink,
    Icon,
    LogoBadge,
    MatchesDot,
    Meta,
    OrgFace,
    Router,
    VolunteerNav,
    like_sent,
    when,
)

ar = Router()

# what the deck says after a student's like that waits for their parent
# (matches.save_for_parent)
LIKE_SAVED = {
    "yes": "Saved! We send your like when your parent or guardian says yes.",
    "full": "You've saved 5 likes. Remove one under Matches to save another.",
    "gone": "That opening isn't available any more.",
    "again": "Your parent or guardian just said yes. Tap Like again to send it.",
    "no": "You can't like openings right now.",
}


def place_line(c):
    """ "7 min by car · Palms"; without a travel time, "Palms · about 3 mi away"."""
    if c["remote"]:
        return "Remote"
    if c.get("travel_short"):
        return f"{c['travel_short']} · {c['neighborhood']}"
    if c["distance"]:
        return f"{c['neighborhood']} · about {c['distance']} away"
    return c["neighborhood"]


def CauseArt(slug):
    """The card's header: static/img/causes/<slug>.svg, for the causes that have one."""
    if slug not in CAUSE_CHIP:
        return None
    return Img(
        src=f"/static/img/causes/{slug}.svg",
        alt="",
        draggable="false",  # a mouse drag moves the card, not a ghost of the image
        # shorter on a short phone, so the buttons stay above the tab bar
        cls="cm-pic pointer-events-none block h-36 w-full object-cover "
        "[@media(max-height:740px)]:h-24",
    )


def WhyChip(w):
    """One reason the card is shown: a cause in its color (♥ when loved), else a sand chip."""
    if w["slug"]:
        return CauseChip(w["slug"], w["text"])
    tone = (
        "bg-brand-soft text-brand-ink"
        if w["text"] == "Surprise pick"
        else "bg-sand text-ink"
    )
    return Span(
        w["text"],
        cls=f"inline-flex items-center rounded-full px-2.5 py-1 text-xs font-bold {tone}",
    )


def CardImage(c):
    """The opening's photo, else the org's, with the org's logo as a round badge on it;
    with no photo the logo alone on the cause's tint; with neither, the cause art."""
    slug = c["slugs"][0] if c["slugs"] else None
    if c.get("photo"):
        return Div(
            Img(
                src=f"/photos/{c['photo']}.jpg",
                alt="",
                draggable="false",
                # short enough that Pass and Like stay above the tab bar on a small phone
                cls="cm-pic pointer-events-none block h-36 w-full object-cover "
                "[@media(max-height:740px)]:h-28",
            ),
            LogoBadge(c["logo"], "cm-logo absolute bottom-3 left-3 h-16 w-16")
            if c.get("logo")
            else None,
            cls="relative",
        )
    if c.get("logo"):
        return Div(
            LogoBadge(c["logo"], "cm-logo h-24 w-24"),
            cls="cm-pic grid h-36 place-items-center [@media(max-height:740px)]:h-24 "
            + CAUSE_CHIP.get(slug, "bg-sand text-ink"),
        )
    return CauseArt(slug) if slug else None


def OpeningCard(c):
    orientation = ORIENTATION_SHORT.get(c.get("orientation"))
    # an urgent card is full: there the orientation takes one reason's place
    why = c["why"][:1] if orientation and c.get("urgent") else c["why"]
    return Div(
        CardImage(c),
        Div(
            # a last-minute call: "Last-minute · today 9 am · needs 2"
            P(
                c["urgent"],
                cls="inline-flex rounded-full bg-red-700 px-3 py-1 text-xs "
                "font-extrabold text-white",
            )
            if c.get("urgent")
            else None,
            P(
                c["booked"],
                cls="text-sm font-bold "
                + ("text-red-800" if c.get("urgent") else "text-brand-ink"),
            )
            if c.get("booked")
            else None,
            # screening and orientation are never cut with the why-chips: volunteers need to know
            Div(
                *[WhyChip(w) for w in why],
                WhyChip(SCREENING_CHIP) if c.get("screening") else None,
                WhyChip({"text": orientation, "slug": None}) if orientation else None,
                cls="flex flex-wrap gap-1.5",
            ),
            H2(
                c["title"],
                cls="font-display text-xl font-extrabold leading-tight text-ink",
            ),
            P(c["org"], cls="font-semibold text-ink-muted"),
            # a tap anywhere on the card opens the sheet (static/swipe.js); this button is
            # the same thing for a keyboard or a screen reader
            # Its padding makes a 44 px target and the equal negative margin takes the
            # height back (inside a flow-root Div, which keeps space-y's margin); the clamp
            # is on the span, so the padding shows no third line.
            Div(
                Button(
                    Span(c["about"], cls="cm-about line-clamp-2 min-w-0 flex-1"),
                    # beside the clamp's last line, so it takes no height; it says a tap
                    # shows the rest
                    Span("More", cls="shrink-0 text-sm font-bold text-brand-ink"),
                    type="button",
                    data_open_sheet="1",
                    aria_haspopup="dialog",
                    cls="-my-3 flex w-full items-end gap-2 py-3 text-left text-sm leading-snug "
                    "text-ink",
                ),
                cls="flow-root",
            )
            if c.get("about")
            else None,
            Div(
                Meta(
                    CALENDAR, when(c["starts_at"], c.get("duration_minutes"), sep=" · ")
                ),
                Meta(PIN, place_line(c)),
                Div(
                    Meta(PEOPLE, f"{c['slots']} spots"),
                    # a 44 px target that takes no more height than the line beside it
                    EventLink(c.get("event_url"), "-my-3"),
                    cls="flex flex-wrap items-center justify-between gap-x-4",
                ),
                cls="space-y-1 pt-1",
            ),
            cls="space-y-1.5 px-5 pt-3 pb-4",
        ),
        # classes, not style attributes: the CSP forbids them (static/swipe.js sets styles
        # from script, which it allows)
        # cm-urgent (static/theme.css): an urgent call's lines take the picture's room
        cls="w-full select-none touch-pan-y overflow-hidden "
        + CARD
        + (" cm-urgent" if c.get("urgent") else ""),
        data_swipe_card="1",
    )


SCREENING_CHIP = {"text": "Screening required", "slug": None}
# the sheet's line: the nonprofit asks and confirms; the app checks nothing
SCREENING_WORDS = {
    "background_check": "The nonprofit asks volunteers to complete a background check first.",
    "live_scan": "The nonprofit asks volunteers to complete Live Scan fingerprinting first.",
    "training": "The nonprofit asks volunteers to complete its training first.",
    "other": "The nonprofit asks volunteers to complete its own screening first.",
}
ORIENTATION_WORDS = {
    "same_day": "Orientation: done the same day, before the first shift.",
    "separate": "Orientation: a separate session beforehand.",
}


def DetailsSheet(c):
    """What the card clamps, whole: about, notes and the orientation, in a modal <dialog>
    that static/swipe.js opens on a tap of the card. Pass and Like press the card's own
    buttons (data-sheet-vote), so a vote has one code path."""

    def vote(label, liked, icon, cls):
        return Button(
            icon,
            Span(label),
            type="button",
            data_sheet_vote=liked,
            cls="uk-btn h-12 flex-1 gap-2 " + cls,
        )

    return Dialog(
        Div(
            H2("What you'll do", cls=ORG_SECTION),
            Button(
                Icon(CROSS, size=20),
                Span("Close", cls="sr-only"),
                type="button",
                data_close_sheet="1",
                cls="-mr-2 grid h-11 w-11 shrink-0 place-items-center rounded-full "
                "text-ink-muted hover:bg-sand hover:text-ink",
            ),
            cls="flex items-start justify-between gap-2",
        ),
        P(c["about"] or "The nonprofit hasn't described it yet.", cls="text-ink"),
        Div(
            P("Good to know", cls="text-sm font-bold text-ink"),
            P(c["notes"], cls="text-ink"),
        )
        if c.get("notes")
        else None,
        P(ORIENTATION_WORDS[c["orientation"]], cls="text-sm font-semibold text-ink")
        if c.get("orientation") in ORIENTATION_WORDS
        else None,
        P(SCREENING_WORDS[c["screening"]], cls="text-sm font-semibold text-ink")
        if c.get("screening") in SCREENING_WORDS
        else None,
        Div(
            vote("Pass", "0", Icon(CROSS, size=20), "uk-btn-default"),
            vote(BOOK, "1", Icon(CALENDAR, size=20), "uk-btn-primary")
            if c.get("booked")
            else vote("Like", "1", Icon(HEART, size=20, filled=True), "uk-btn-primary"),
            cls="flex gap-2 pt-2",
        ),
        # cm-sheet (static/theme.css): fixed above the tab bar, scrolls on a short screen
        cls="cm-sheet space-y-2 " + CARD,
        aria_label=f"About {c['title']}",
    )


def RoundButton(label, liked, icon, cls, shown=False):
    """shown: the label is on screen too, not only for a screen reader."""
    return Button(
        icon,
        Span(label, cls="w-20 text-left" if shown else "sr-only"),
        type="submit",
        name="liked",
        value=liked,
        cls="pointer-events-auto grid place-items-center rounded-full shadow-warm "
        "transition "
        "active:scale-95 disabled:opacity-60 focus-visible:outline "
        "focus-visible:outline-4 focus-visible:outline-offset-2 "
        "focus-visible:outline-brand/40 " + cls,
    )


def SwipeButtons(c, today=False):
    """call_id: the urgent call the card shows, so a like just after it fills still
    counts toward it. books: the card says a like books it, and the button says so in
    words, not a heart. chosen: opened from its public link (data.deck_and_count)."""
    return PlainForm(
        Hidden(name="opening_id", value=str(c["id"])),
        Hidden(name="today", value="1") if today else None,
        Hidden(name="call_id", value=str(c["call_id"])) if c["call_id"] else None,
        Hidden(name="books", value="1") if c["booked"] and not c["call_id"] else None,
        Hidden(name="chosen", value="1") if c["chosen"] else None,
        RoundButton(
            "Pass",
            "0",
            Icon(CROSS, size=28, cls="stroke-[2.5]"),
            "h-16 w-16 border border-line bg-white text-ink-muted hover:text-ink",
        ),
        RoundButton(
            BOOK,
            "1",
            # no room for it beside Filters and Pass on the smallest phones
            Icon(CALENDAR, size=24, cls="[@media(max-width:359px)]:hidden"),
            "h-16 grid-flow-col gap-2 bg-brand px-4 text-base font-extrabold leading-tight "
            "text-white hover:bg-brand-strong",
            shown=True,
        )
        if c["booked"]
        else RoundButton(
            "Like",
            "1",
            Icon(HEART, size=32, filled=True),
            "h-[4.5rem] w-[4.5rem] bg-brand text-white hover:bg-brand-strong",
        ),
        action="/swipe",
        method="post",
        hx_post="/swipe",
        hx_target="#deck-area",
        hx_swap="outerHTML",
        hx_disabled_elt="find button",
        cls="flex items-center justify-center "
        + ("gap-3" if c["booked"] else "gap-12"),
    )


def EmptyDeck(today=False, relax=None, hours=False):
    """Nothing to swipe. relax: data.relaxations(), the one change that adds most cards.
    hours: the need for proof of hours is what leaves it empty (data.hours_need_empties_deck)."""
    hours = hours and not today
    return Div(
        Img(src="/static/img/empty-deck.svg", alt="", cls="mx-auto h-40 w-40"),
        H2(
            "No openings in the next 48 hours"
            if today
            else "No nonprofit near you confirms hours yet"
            if hours
            else "You're all caught up",
            cls="font-display text-xl font-extrabold text-ink",
        ),
        P(
            "None of the openings you could reach start that soon."
            if today
            else "New openings from nonprofits that do will show up here."
            if hours
            else "You have seen every opening for now. Check back soon.",
            cls="mx-auto max-w-xs text-ink-muted",
        ),
        PlainForm(
            Hidden(name="key", value=relax["key"]),
            Hidden(name="today", value="1") if today else None,
            Button(
                f"{relax['label']} ({relax['more']})"
                if relax["key"] == "only_verified"
                else f"{relax['label']}: {relax['more']} more",
                type="submit",
                cls="uk-btn uk-btn-primary mt-2 px-6",
            ),
            P(
                "This turns off “I need proof of my volunteer hours” in your "
                "preferences. Your hours with them won't go on a certificate.",
                cls="mx-auto mt-2 max-w-xs text-sm text-ink-muted",
            )
            if relax["key"] == "only_verified"
            else None,
            action="/deck/relax",
            method="post",
        )
        if relax
        else None,
        A(
            "Show everything",
            href="/deck",
            cls="uk-btn mt-2 px-6 " + ("uk-btn-default" if relax else "uk-btn-primary"),
        )
        if today
        else None,
        A(
            "See your matches",
            href="/matches",
            cls="uk-btn mt-2 px-6 "
            + ("uk-btn-default" if relax or today else "uk-btn-primary"),
        ),
        cls="space-y-3 px-6 py-10 text-center " + CARD,
    )


def TodaySwitch(today):
    """ "Next 48h": only openings starting in the next 48 hours, soonest first. A plain
    GET form, so it works without script; the button says whether it is on."""
    return PlainForm(
        Hidden(name="today", value="0" if today else "1"),
        Button(
            Span(
                Span(
                    cls="block h-5 w-5 rounded-full bg-white shadow transition "
                    + ("translate-x-5" if today else "translate-x-0"),
                ),
                cls="flex h-6 w-11 items-center rounded-full p-0.5 transition "
                + ("bg-brand" if today else "bg-gray-500"),
                aria_hidden="true",
            ),
            Span("Next 48h", aria_hidden="true"),
            Span("Only openings starting within 48 hours", cls="sr-only"),
            type="submit",
            aria_pressed="true" if today else "false",
            cls="flex min-h-11 items-center gap-2.5 rounded-full px-1 text-sm font-bold "
            "text-ink focus-visible:outline focus-visible:outline-2 "
            "focus-visible:outline-brand",
        ),
        action="/deck",
        method="get",
        # up into the header row, beside the wordmark, so the card and its buttons still
        # fit above the tab bar on a phone
        cls="relative z-10 -mt-12 mb-1 flex justify-end",
    )


LEGEND = "mb-1.5 text-sm font-bold text-ink"
SLIDERS = (
    "M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1",
    "M15 4v4M9 10v4M17 16v4",
)


# beside each filter by program: the nonprofit's word, never a promise
PROGRAM_NOTE = (
    "Shows nonprofits that say their hours can be used for it. The county decides each "
    "case. We don't save your choice to your account."
)

VIEW = "deck_view"  # the session key of the filter sheet's choices (data._viewed)


def deck_view(req):
    """The filter sheet's choices for this visit, or None."""
    return req.session.get(VIEW)


def FilterSheet(uid, today, count, view):
    """The deck's quick filters, in a <details> (no script) whose round button sits left of
    Pass and Like, or under the empty deck. Open, the sheet is fixed just above the tab
    bar, whatever the card's height, so all of it is on screen:
    the main place's travel time, which causes show, and this week only. They hold until
    cleared and change no saved preference. Its button says how many cards the deck
    holds, in words for a screen reader."""
    view = view or {}
    f = data.preferences(uid)
    main = f["places"][0] if f["places"] else None
    minutes = view.get("max_minutes", main and main["max_minutes"])
    allowed = [c for c in data.active_causes() if f["causes"].get(c.slug) != prefs.NO]
    shown = [c.slug for c in allowed if c.slug not in view.get("hidden", [])]
    return Details(
        Summary(
            Icon(SLIDERS, size=20),
            Span("Filters", cls="text-sm font-semibold"),
            # the count is under Pass and Like (DeckArea); its words here for a screen reader
            Span(", ", cls="sr-only"),
            Span(f"{count} opening{'' if count == 1 else 's'}", cls="sr-only"),
            Span(" (Filtered)", cls="sr-only") if view else None,
            cls="flex h-12 cursor-pointer list-none items-center gap-2 px-4 "
            "rounded-full border bg-white text-ink shadow-warm "
            "[&::-webkit-details-marker]:hidden "
            + ("border-2 border-brand text-brand-ink" if view else "border-line"),
        ),
        PlainForm(
            Hidden(name="today", value="1") if today else None,
            Div(
                H2("Filters", cls=ORG_SECTION),
                # static/swipe.js closes the <details>; without script, Show closes it
                Button(
                    Icon(CROSS, size=20),
                    Span("Close filters", cls="sr-only"),
                    type="button",
                    data_close_sheet="1",
                    cls="-mr-2 grid h-11 w-11 place-items-center rounded-full "
                    "text-ink-muted hover:bg-sand hover:text-ink",
                ),
                cls="flex items-center justify-between",
            ),
            P(
                "These hold until you clear them. To keep a change, edit ",
                A(
                    "your preferences",
                    href="/me/preferences",
                    cls="font-bold text-brand-ink underline",
                ),
                ".",
                cls="text-sm text-ink-muted",
            ),
            # minutes only limit the deck while distance is "Only show"
            Fieldset(
                Legend(f"Travel from {main['label']}, up to (minutes)", cls=LEGEND),
                Div(
                    *[
                        Chip("radio", "max_minutes", str(v), label, minutes == v)
                        for v, label in MAX_MINUTES
                    ],
                    cls="grid grid-cols-5 gap-1.5",
                ),
            )
            if main and "distance" in f["dealbreakers"]
            else None,
            Fieldset(
                Legend("Causes", cls=LEGEND),
                Div(
                    *[
                        Chip("checkbox", "causes", c.slug, c.label, c.slug in shown)
                        for c in allowed
                    ],
                    cls="flex flex-wrap gap-2",
                ),
            ),
            Chip(
                "checkbox",
                "this_week",
                "1",
                "Only this week",
                bool(view.get("this_week")) or f["horizon_days"] == 7,
            ),
            Fieldset(
                Legend("Hours for a benefit", cls=LEGEND),
                Div(
                    *[
                        Chip(
                            "radio",
                            "program",
                            slug,
                            name,
                            view.get("program", "") == slug,
                        )
                        for slug, name in [("", "Any"), *PROGRAMS]
                    ],
                    cls="flex flex-wrap gap-2",
                ),
                P(PROGRAM_NOTE, cls="mt-1.5 text-sm text-ink-muted"),
            ),
            Div(
                Button(
                    "Show openings",
                    type="submit",
                    cls="uk-btn uk-btn-primary h-11 flex-1",
                ),
                Button(
                    "Clear",
                    type="submit",
                    name="clear",
                    value="1",
                    cls="uk-btn uk-btn-default h-11",
                )
                if view
                else None,
                # stays in view at the bottom when a short screen scrolls the sheet
                cls="sticky -bottom-5 -mx-5 -mb-5 flex gap-2 bg-white px-5 pt-2 pb-5",
            ),
            action="/deck/filters",
            method="post",
            # fixed above the tab bar (cm-filter-sheet in static/theme.css), never
            # taller than the screen above it; a short screen scrolls it
            cls="cm-filter-sheet fixed inset-x-4 z-40 mx-auto max-w-[22rem] "
            "space-y-4 overflow-y-auto p-5 " + CARD,
        ),
        cls="relative z-20",
    )


def MatchSheet(uid, close="Keep swiping"):
    """The "It's a match!" takeover: the first nonprofit that said yes since the volunteer
    last saw it (data.new_matches; the demo's auto-accepts land first) with both faces,
    a heart and Say hi, any others as short rows below; None when nothing is new.
    Drawing it marks them seen (one request wins that: the other gets None). close: the
    second button's words. An open <dialog>, closed by its own method=dialog form: no
    script."""
    data.demo_accept_due(uid)
    rows = data.new_matches(uid)
    if not rows:
        return None
    if not data.saw_new_matches(uid, rows):
        return None  # another request is showing them
    first, *others = rows
    me = data.get_profile(uid)
    return Dialog(
        Div(
            Div(
                Span(
                    OrgFace(
                        first["org"],
                        first["logo"],
                        first["photo"],
                        first["slug"],
                        size="lg",
                    ),
                    cls="rounded-full ring-4 ring-white",
                ),
                Span(
                    Avatar(me.display_name, me.photo_key, "moment"),
                    cls="-ml-6 rounded-full ring-4 ring-white",
                ),
                Span(
                    Span(Icon(HEART, size=22, filled=True), cls="cm-heart flex"),
                    cls="absolute -bottom-3 left-1/2 grid h-10 w-10 -translate-x-1/2 "
                    "place-items-center rounded-full bg-brand text-white "
                    "ring-4 ring-white",
                ),
                cls="relative flex items-center justify-center pb-3",
            ),
            H2(
                "It's a match!",
                cls="font-display text-4xl font-extrabold leading-tight text-brand-ink",
            ),
            Div(
                P(f"{first['org']} said yes", cls="font-semibold text-ink"),
                P(first["title"], cls="text-sm leading-snug text-ink-muted"),
                cls="space-y-1",
            ),
            A(
                "Say hi",
                href=f"/chat/{first['id']}",
                cls="uk-btn uk-btn-primary h-12 w-full",
            ),
            PlainForm(
                Button(
                    close,
                    data_close_sheet="1",
                    cls="uk-btn uk-btn-default h-12 w-full",
                ),
                method="dialog",
            ),
            *[
                Div(
                    OrgFace(r["org"], r["logo"], r["photo"], r["slug"]),
                    Div(
                        P(r["org"], cls="font-semibold leading-snug text-ink"),
                        P(r["title"], cls="text-sm leading-snug text-ink-muted"),
                        cls="min-w-0 flex-1 text-left",
                    ),
                    A(
                        "Say hi",
                        href=f"/chat/{r['id']}",
                        cls="uk-btn uk-btn-default h-11 shrink-0 px-4",
                    ),
                    cls="flex items-center gap-3",
                )
                for r in others
            ],
            cls="space-y-4",
        ),
        open=True,
        cls="cm-moment z-50 " + CARD,
        aria_label="It's a match!",
    )


def MomentSlot(sheet=None, matches_page=False):
    """Where a match that lands while the page is open arrives: it asks /deck/news every
    10 seconds (static/sheet.js skips a hidden tab) and the sheet drawn into it. Outside
    #deck-area, so a swipe leaves it alone."""
    return Div(
        sheet,
        id="moment-slot",
        hx_get="/deck/news?on=matches" if matches_page else "/deck/news",
        hx_trigger="every 10s, visibilitychange from:document",
        hx_swap="innerHTML",
    )


@ar("/deck/news", methods=["GET"])
def deck_news(req):
    """The poll's answer: a new match's sheet, into the slot. With nothing new the Matches
    dot alone, and HX-Reswap: none so the slot, and a sheet the volunteer has open in it,
    stays as it is (an empty 200 would swap it away). Like GET /deck and /matches it writes
    on a GET (the demo's accepts, the seen mark); the worst a forged request costs is a
    takeover the volunteer then finds on Matches."""
    uid = req.scope["uid"]
    sheet = MatchSheet(
        uid, "Close" if query(req, "on") == "matches" else "Keep swiping"
    )
    dot = MatchesDot(data.match_news_count(uid), oob=True)
    if sheet is None:
        return dot, HttpHeader("HX-Reswap", "none")
    return sheet, dot


def DeckArea(
    uid, today=False, view=None, notice=None, first=None, sheet=None, shared=False
):
    """The top card with its buttons, or the empty state; the unit /swipe swaps. The
    filter sheet's round button sits left of Pass and Like, clear of the picture and
    adding no height (swipe.js finds the swipe form by its action). notice: a line above
    the card (a swipe that didn't count). sheet: MatchSheet(uid), the new-match dialog, or None. first: the opening an
    urgent call's text links to, on top while the deck holds it. shared: first came from
    an opening's public link."""
    cards, count = data.deck_and_count(
        uid, limit=1, today=today, view=view, first=first, shared=shared
    )
    if first and (not cards or cards[0]["id"] != first):
        notice = notice or (
            "That opening isn't open to you now: it may be full or over, or you've "
            "already answered it."
            if shared
            else "That last-minute call has filled or ended."
        )
    note = (
        P(notice, role="status", cls="mb-2 text-center text-sm font-semibold text-ink")
        if notice
        else None
    )
    if not cards:
        data.record_empty_deck(uid, today)
        relax = data.relaxations(uid, today, view)
        return Div(
            note,
            sheet,
            EmptyDeck(
                today, relax, not view and data.hours_need_empties_deck(uid, relax)
            ),
            Div(FilterSheet(uid, today, count, view), cls="mt-3 flex justify-center"),
            id="deck-area",
            cls="relative",
        )
    c = cards[0]
    return Div(
        note,
        sheet,
        P(
            f"{count} opening{'' if count == 1 else 's'} in the next 48 hours",
            cls="mb-2 text-center text-sm font-semibold text-ink-muted",
        )
        if today
        else None,
        OpeningCard(c),
        DetailsSheet(c),
        # cm-swipe-buttons (static/theme.css): a tall card scrolls under this row, so Pass
        # and Like stay in reach above the tab bar; the gaps between them still drag
        Div(
            Div(
                Div(
                    FilterSheet(uid, today, count, view),
                    cls="pointer-events-auto",
                ),
                SwipeButtons(c, today),
                # keeps Pass and Like centred; the wider "Book this shift" needs the room
                None if c["booked"] else Span(cls="w-12", aria_hidden="true"),
                cls="flex items-center justify-center "
                + ("gap-3" if c["booked"] else "gap-6"),
            ),
            # with the 48-hour switch on, the line above the card says it
            None
            if today
            else P(
                f"{count} opening{'' if count == 1 else 's'}"
                + (" · filtered" if view else ""),
                cls="text-center text-xs font-semibold text-ink-muted",
            ),
            cls="cm-swipe-buttons pointer-events-none mt-2",
        ),
        P(
            "Couldn't save that. Try again.",
            id="swipe-error",
            role="alert",
            hidden=True,
            cls="mt-3 text-center text-sm font-semibold text-red-700",
        ),
        id="deck-area",
        cls="relative",
    )


@ar("/")
def index():
    return Redirect("/deck")


def PhotoNudge():
    """Below the deck, until the volunteer adds a photo or says "Not now"."""
    return Div(
        P(
            "Add a photo so nonprofits know who's coming. They see it only after "
            "you like one of their openings.",
            cls="text-sm font-semibold text-ink",
        ),
        Div(
            A("Add a photo", href="/me/profile", cls="uk-btn uk-btn-primary px-5"),
            PlainForm(
                Button(
                    "Not now",
                    type="submit",
                    cls=SMALL_LINK + " px-2 text-sm",
                ),
                action="/deck/photo-nudge/dismiss",
                method="post",
            ),
            cls="flex items-center gap-4",
        ),
        cls="mt-6 space-y-3 p-4 " + CARD,
    )


@ar("/deck/photo-nudge/dismiss", methods=["POST"])
def dismiss_photo_nudge(req):
    data.dismiss_photo_nudge(req.scope["uid"])
    return Redirect("/deck")


@ar("/deck")
def deck(req):
    today = query(req, "today") == "1"
    card = query(req, "card")
    first = int(card) if card and re.fullmatch(r"[0-9]{1,18}", card) else None
    uid = req.scope["uid"]
    me = data.get_profile(uid)
    nudge = not (me.photo_key or me.photo_nudge_dismissed_at)
    # back from a like sent before signing in (matches.like_chosen)
    like, said = query(req, "like"), None
    if query(req, "saved") in LIKE_SAVED:
        said = LIKE_SAVED[query(req, "saved")]
    elif like == "gone":
        said = "That opening isn't available any more."
    elif like and re.fullmatch(r"[0-9]{1,18}", like):
        org = data.liked_org(uid, int(like))
        said = org and like_sent(org, uid, query(req, "waits") == "1")
    return Container(
        VolunteerNav("openings", uid),
        H1("Openings near you", cls="sr-only"),  # the Openings tab says it on screen
        TodaySwitch(today),
        P(
            PARENT_NOTICES[query(req, "parent")],
            role="status",
            cls="mb-2 text-sm font-bold text-ink",
        )
        if query(req, "parent") in PARENT_NOTICES
        else None,
        ParentNote(uid),
        # one nudge at a time: the photo prompt first, the Home Screen tip after it. On the
        # deck only: elsewhere it would push the page's content
        None if nudge else AddToHomeScreen(),
        DeckArea(
            uid,
            today,
            deck_view(req),
            said,
            first=first,
            sheet=MatchSheet(uid),
            shared=query(req, "shared") == "1",
        ),
        MomentSlot(),
        PhotoNudge() if nudge else None,
        Script(src="/static/swipe.js", defer=True),
        Script(src="/static/sheet.js", defer=True),
        cls="max-w-md pb-6",
    )


@ar("/deck/filters", methods=["POST"])
async def filters_save(req):
    form = await str_form(req)
    if form is None:
        return bad_request()
    return await run_in_threadpool(_sync_filters, req, form)


def _sync_filters(req, form):
    minutes = form.get("max_minutes")
    shown = form.getlist("causes")
    program = form.get("program", "")
    if (
        minutes is not None and minutes not in {str(m) for m, _ in MAX_MINUTES}
    ) or not (
        set(shown) <= {c.slug for c in data.active_causes()}
        and program in ("", *dict(PROGRAMS))
    ):
        return bad_request()
    saved = data.preferences(req.scope["uid"])
    main = saved["places"][0] if saved["places"] else None
    # only what differs from the saved preferences, so the view pins nothing else
    view = {}
    if minutes is not None and main and int(minutes) != main["max_minutes"]:
        view["max_minutes"] = int(minutes)
    hidden = sorted(
        c.slug
        for c in data.active_causes()
        if c.slug not in shown and saved["causes"].get(c.slug) != prefs.NO
    )
    if hidden:
        view["hidden"] = hidden
    if form.get("this_week") == "1" and not 0 < saved["horizon_days"] <= 7:
        view["this_week"] = True
    if program:
        view["program"] = program
    if form.get("clear") == "1" or not view:
        req.session.pop(VIEW, None)
    else:  # the session, never the saved preferences
        req.session[VIEW] = view
    return Redirect("/deck?today=1" if form.get("today") == "1" else "/deck")


@ar("/deck/relax", methods=["POST"])
async def relax(req):
    form = await str_form(req)
    if form is None:
        return bad_request()
    return await run_in_threadpool(_sync_relax, req, form)


def _sync_relax(req, form):
    if form.get("key") == "clear_view":
        req.session.pop(VIEW, None)
    else:
        try:
            data.apply_relaxation(req.scope["uid"], form.get("key", ""))
        except ValueError:
            pass  # no longer on offer (the deck changed since): it shows again, as is
    return Redirect("/deck?today=1" if form.get("today") == "1" else "/deck")
