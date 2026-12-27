import re
from datetime import datetime
from urllib.parse import quote

from fasthtml.common import (
    H1,
    H2,
    A,
    Div,
    FtResponse,
    Li,
    Meta,
    Ol,
    P,
    Redirect,
    Response,
    Script,
    Span,
    Ul,
)
from fasthtml.common import Form as PlainForm
from monsterui.all import Alert, AlertT, Button, ButtonT, TextPresets
from starlette.concurrency import run_in_threadpool

from app import data, security
from app.certificate import (
    SIGN_HERE,
    build_pdf,
    ein_label,
    long_date,
    month_name,
    month_totals,
    org_lines,
    pdf_filename,
)
from app.choices import MAX_NAME, SHIFT_HOURS, minutes_label
from app.config import public_base_url
from app.forms import query, str_form
from app.routes.prefs import last_name_error
from app.ui import (
    CARD,
    ORG_SECTION,
    SMALL_LINK,
    TITLE,
    BackLink,
    BigButton,
    Choice,
    Field,
    Router,
    SimplePage,
    TextInput,
    VolunteerShell,
    when,
)

ar = Router()

NOT_FOUND = "Not found"

NOTICE = {
    "limit": (
        f"You can issue {data.CERTIFICATES_PER_DAY} certificates a day. "
        "Try again tomorrow."
    ),
    "period": "Pick a month, or all your hours there.",
    "renamed": (
        "Hours confirmed before you changed your name can't go on a certificate. "
        "Pick a later month."
    ),
    "name": "Add your last name: a certificate carries your full name.",
    "badname": (
        f"Keep your last name to {MAX_NAME} characters, without hidden or special ones."
    ),
    "withdrawn": "Certificate withdrawn. Its check link now says so.",
    "sent": "Hours sent. They count once the nonprofit confirms them.",
    "unsent": (
        "Those hours weren't sent. Pick them from the list, after the shift has ended "
        "and before the nonprofit marks it."
    ),
    "toomany": "That's more hours than have passed since the shift began.",
}


def MonthCard(m):
    month = datetime.strptime(m["month"], "%Y-%m").strftime("%B %Y")
    return Div(
        Div(
            H2(month, cls=ORG_SECTION),
            Span(minutes_label(m["minutes"]), cls="font-bold text-ink"),
            cls="flex items-baseline justify-between gap-3",
        ),
        Ul(
            *(
                Li(
                    P(
                        f"{s['title']} · {minutes_label(s['minutes'])}",
                        cls="font-bold leading-snug text-ink",
                    ),
                    P(
                        f"{when(s['starts_at'], s['duration_minutes'])} · {s['org']}",
                        cls=TextPresets.muted_sm,
                    ),
                    P(f"Confirmed by {s['by']}", cls=TextPresets.muted_sm),
                    cls="space-y-1 py-3",
                )
                for s in m["shifts"]
            ),
            cls="divide-y divide-line",
        ),
        cls="w-full space-y-2 p-4 " + CARD,
    )


def certificate_anchor(org_id):
    """The id of a nonprofit's certificate block: the Attended cards link to it."""
    return f"certificate-{org_id}"


def CertificateForm(o, last_name):
    """A period to choose (the latest month with hours is preselected) and the button that
    issues the certificate. Without a last name on the profile, the box that adds it."""
    period = Choice(
        "period",
        [
            *((m["period"], month_name(m["period"])) for m in o["months"]),
            ("all", "All my hours here"),
        ],
        selected=o["months"][0]["period"],
        placeholder="Which hours?",
        required=True,
    )
    period.attrs["aria-label"] = f"Hours to certify at {o['org']}"
    name = (
        []
        if last_name
        else [
            Field(
                "Last name",
                TextInput(
                    name="last_name",
                    id=f"last-name-{o['org_id']}",
                    maxlength=str(MAX_NAME),
                    autocomplete="family-name",
                    required=True,
                ),
            ),
            P(
                "A certificate carries your full name. It is saved on your profile, and "
                "nonprofits you match with see it.",
                cls=TextPresets.muted_sm,
            ),
        ]
    )
    return PlainForm(
        period,
        *name,
        BigButton("Get a certificate" if last_name else "Save and get the certificate"),
        action=f"/hours/orgs/{o['org_id']}/certificate",
        method="post",
        cls="space-y-3",
    )


def ShareHours(org, minutes):
    """A button whose text static/share.js hands to the phone's share sheet, or copies. It
    names the nonprofit and the hours, never the volunteer, a shift or a certificate."""
    return Button(
        "Share",
        type="button",
        hidden=True,
        data_share=f"I volunteered {minutes_label(minutes)} with {org} through "
        f"Causematch. {public_base_url()}/login?from=share",
        cls=ButtonT.default,
    )


def OrgHoursCard(o, issued, last_name):
    """One nonprofit: the hours it confirmed, the certificates already issued for it, and
    the form for another (none when it no longer confirms any hours)."""
    return Div(
        Div(
            H2(o["org"], cls=ORG_SECTION),
            Span(minutes_label(o["minutes"]), cls="font-bold text-ink")
            if o["minutes"]
            else None,
            cls="flex items-baseline justify-between gap-3",
        ),
        CertificateForm(o, last_name) if o["months"] else None,
        ShareHours(o["org"], o["minutes"]) if o["minutes"] else None,
        Div(
            P("Your certificates", cls="text-sm font-bold text-ink"),
            *(
                A(
                    ("All hours" if c["period"] == "all" else month_name(c["period"]))
                    + f" · {minutes_label(c['minutes'])}, issued {long_date(c['issued'])}",
                    href=f"/hours/certificate/{c['id']}",
                    cls=SMALL_LINK + " flex min-h-11 items-center",
                )
                for c in issued
            ),
        )
        if issued
        else None,
        id=certificate_anchor(o["org_id"]),
        cls="w-full scroll-mt-4 space-y-3 p-4 " + CARD,
    )


def SendHoursForm(s):
    """On an ended shift the nonprofit hasn't marked: the volunteer's own hours, the
    shift's length preselected, changeable until it is marked."""
    sent = s["claimed_minutes"]
    select = Choice(
        "minutes",
        SHIFT_HOURS,
        str(sent or s["duration_minutes"] or ""),
        placeholder="Hours?",
        required=True,
    )
    select.attrs["aria-label"] = f"Hours at {s['title']}, {when(s['starts_at'])}"
    return Div(
        P(
            f"Sent: {minutes_label(sent)}, waiting for {s['org']}",
            cls="text-sm font-bold text-ink",
        )
        if sent
        else None,
        PlainForm(
            Div(select, cls="w-36"),
            Button(
                "Change" if sent else "Send my hours",
                cls=ButtonT.default if sent else ButtonT.primary,
            ),
            action=f"/shifts/{s['id']}/hours",
            method="post",
            cls="flex flex-wrap items-center gap-3",
        ),
        cls="space-y-2",
    )


def ToSendCard(rows):
    return Div(
        H2("Hours to send", cls=ORG_SECTION),
        P(
            "Say how long you stayed. They count once the nonprofit confirms them.",
            cls=TextPresets.muted_sm,
        ),
        *(
            Div(
                P(s["title"], cls="font-bold leading-snug text-ink"),
                P(
                    f"{when(s['starts_at'], s['duration_minutes'])} · {s['org']}",
                    cls=TextPresets.muted_sm,
                ),
                SendHoursForm(s),
                cls="space-y-2 border-t border-line pt-3",
            )
            for s in rows
        ),
        cls="w-full space-y-3 p-4 " + CARD,
    )


def ProofLine(on):
    return Div(
        Span(
            "Proof of hours is on: you only see nonprofits that confirm hours."
            if on
            else "Proof of hours is off: you also see nonprofits that don't confirm hours."
        ),
        A(
            "Change",
            href="/me/preferences",
            aria_label="Change proof of hours",
            cls=SMALL_LINK + " inline-flex min-h-11 shrink-0 items-center",
        ),
        cls="flex items-center justify-between gap-3 " + TextPresets.muted_sm,
    )


@ar("/me/hours", methods=["GET"])
def my_hours_page(req):
    """Total confirmed hours, one card per nonprofit with its certificates, the hours by
    month, then earlier shifts with none."""
    uid = req.scope["uid"]
    notice = query(req, "notice")
    mine = data.my_hours(uid)
    cards = data.certificate_options(uid)
    issued = {}
    for c in data.my_certificates(uid):
        issued.setdefault(c["org_id"], []).append(c)
    # a certificate outlives its hours: a nonprofit that corrected them all still has a card
    listed = {o["org_id"] for o in cards}
    cards += [
        {"org_id": k, "org": v[0]["org"], "minutes": 0, "months": []}
        for k, v in issued.items()
        if k not in listed
    ]
    p = data.get_profile(uid)
    left = mine["unconfirmed"]
    to_send = [s for s in data.my_shifts(uid)["past"] if s["can_send"]]
    total = sum(m["minutes"] for m in mine["months"])
    return VolunteerShell(
        "me",
        H1("Hours", cls=TITLE),
        Div(
            Alert(
                NOTICE[notice],
                cls=AlertT.success if notice == "sent" else AlertT.warning,
            )
            if notice in NOTICE
            else None,
            Div(
                P(
                    minutes_label(total) if total else "No confirmed hours yet",
                    cls="font-display text-3xl font-extrabold text-ink",
                ),
                P(
                    "Hours a nonprofit confirmed when it marked you as attended. They "
                    "stay saved here. Get a certificate only when someone asks for proof.",
                    cls=TextPresets.muted_sm,
                ),
                ProofLine(p.verified_hours == "only"),
                cls="space-y-1 p-4 " + CARD,
            ),
            ToSendCard(to_send) if to_send else None,
            *(
                OrgHoursCard(
                    o, issued.get(o["org_id"], []), (p.last_name or "").strip()
                )
                for o in cards
            ),
            P(
                "A certificate lists the hours one nonprofit confirmed. Its check link "
                "shows your full name, the nonprofit and its EIN, the period, the total "
                "hours and the issue date. It works until you withdraw the certificate or "
                "get a new one for the same period. You choose whether to share it.",
                cls=TextPresets.muted_sm,
            )
            if cards
            else None,
            H2("By month", cls=ORG_SECTION + " pt-3") if mine["months"] else None,
            *(MonthCard(m) for m in mine["months"]),
            Div(
                H2("Hours not confirmed", cls=ORG_SECTION),
                P(
                    f"{len(left)} earlier shift{' has' if len(left) == 1 else 's have'} no "
                    "confirmed hours, so they count toward nothing:",
                    cls=TextPresets.muted_sm,
                ),
                Ul(
                    *(
                        Li(f"{s['title']} · {s['org']}, {when(s['starts_at'])}")
                        for s in left
                    ),
                    cls="uk-list uk-list-disc text-sm text-ink-muted",
                ),
                cls="space-y-2 pt-3",
            )
            if left
            else None,
            BackLink("/history", "Upcoming and past shifts"),
            Script(src="/static/share.js", defer=True),
            cls="flex flex-col gap-3 pb-6",
        ),
        uid=uid,
    )


@ar("/hours", methods=["GET"])
def hours_page(req):
    """Old links and texted links."""
    return Redirect("/me/hours")


@ar("/hours/orgs/{org_id}/certificate", methods=["POST"])
async def issue_certificate(req, org_id: int):
    form = await str_form(req)
    period = form.get("period", "") if form else ""
    last_name = form.get("last_name", "").strip() if form else ""
    if not re.fullmatch(r"all|\d{4}-\d{2}", period):
        return Redirect("/me/hours?notice=period")
    if last_name_error(last_name, needed=False):
        return Redirect("/me/hours?notice=badname")
    return await run_in_threadpool(
        _sync_issue, req.scope["uid"], org_id, period, last_name
    )


def _sync_issue(uid, org_id, period, last_name):
    try:
        done = data.issue_certificate(uid, org_id, period, last_name)
    except data.CertificateLimit:
        return Redirect("/me/hours?notice=limit")
    except data.NameChanged:
        return Redirect("/me/hours?notice=renamed")
    except data.NameRequired:
        return Redirect("/me/hours?notice=name")
    except ValueError:
        return Redirect("/me/hours?notice=period")
    except (LookupError, PermissionError):
        return Response(NOT_FOUND, status_code=404)
    return Redirect(f"/hours/certificate/{done['id']}")


def Certificate(c):
    """The printable record, from the snapshot frozen when it was issued."""
    snap = c["snapshot"]
    org = snap["org"]
    period = "All hours" if snap["period"] == "all" else month_name(snap["period"])
    return Div(
        P("Causematch", cls="text-sm font-semibold text-ink-muted"),
        H1("Volunteer hours certificate", cls=TITLE + " mt-1"),
        P(
            Span(snap["volunteer"], cls="font-bold"),
            " volunteered with ",
            Span(org["name"], cls="font-bold"),
            ". The nonprofit confirmed these hours.",
            cls="text-ink",
        ),
        *[
            P(text, cls=TextPresets.muted_sm + " break-words")
            for text in org_lines(snap)
        ],
        P(period, cls="pt-2 font-bold text-ink"),
        P(f"Type of volunteering: {snap['kind']}", cls="text-sm text-ink")
        if snap.get("kind")
        else None,
        Ul(
            *(
                Li(
                    Div(
                        Span(long_date(s["date"]), cls="text-ink"),
                        Span(minutes_label(s["minutes"]), cls="font-bold text-ink"),
                        cls="flex items-baseline justify-between gap-3",
                    ),
                    P(s["role"], cls=TextPresets.muted_sm),
                    cls="py-2",
                )
                for s in snap["shifts"]
            ),
            cls="divide-y divide-line",
        ),
        *[
            Div(
                Span(month, cls="text-ink"),
                Span(minutes_label(minutes), cls="font-bold text-ink"),
                cls="flex items-baseline justify-between gap-3 text-sm",
            )
            for month, minutes in month_totals(snap)
        ],
        Div(
            Span("Total", cls="font-bold text-ink"),
            Span(minutes_label(snap["minutes"]), cls="text-lg font-extrabold text-ink"),
            cls="flex items-baseline justify-between gap-3 border-t border-line pt-3",
        ),
        P(
            "Hours confirmed by " + ", ".join(snap["coordinators"]) + ".",
            cls=TextPresets.muted_sm + " pt-3",
        ),
        P(f"Issued {long_date(snap['issued'])}", cls=TextPresets.muted_sm),
        P(
            "Signature code: ",
            Span(c["code"], cls="font-mono font-bold tracking-wide text-ink"),
            cls="pt-3 text-ink",
        ),
        # on paper only: some offices ask for a signature by hand
        Div(
            P(SIGN_HERE, cls="flex-1 border-t border-ink pt-1"),
            P("Date", cls="w-32 border-t border-ink pt-1"),
            cls="cm-print-only gap-6 pt-14 text-xs text-ink-muted",
        ),
        cls="w-full space-y-2 p-5 " + CARD,
    )


def signature_request(c):
    """The message a volunteer can send to ask the nonprofit to sign this certificate."""
    snap = c["snapshot"]
    period = "" if snap["period"] == "all" else f" in {month_name(snap['period'])}"
    return (
        f"Hi! Could you sign and date the certificate for my "
        f"{minutes_label(snap['minutes'])} with {snap['org']['name']}{period}? "
        "I can bring it printed or send you the PDF. You can check it here: "
        f"{public_base_url()}/check/{c['id']}"
    )


def month_across_nonprofits(uid, period):
    """(minutes, nonprofits) confirmed in one month everywhere, or None when the period is
    not one month or a single nonprofit confirmed it all (the certificate says it)."""
    there = [
        m["minutes"]
        for o in data.certificate_options(uid)
        for m in o["months"]
        if m["period"] == period
    ]
    return (sum(there), len(there)) if len(there) > 1 else None


def SendSteps(c, across):
    """How to hand the certificate in, the same for every volunteer: the app never asks
    or records who the hours are for. On screen only, never on the certificate."""
    snap = c["snapshot"]
    message = signature_request(c)
    email = snap["org"].get("email")
    step = "space-y-2 pl-1 text-ink"
    return Div(
        H2("Send your hours", cls=ORG_SECTION),
        P(
            "For a school, a job, or benefits such as CalFresh and Medi-Cal. Causematch "
            "doesn't send anything for you.",
            cls=TextPresets.muted_sm,
        ),
        P(
            f"In {month_name(snap['period'])}, {across[1]} nonprofits confirmed "
            f"{minutes_label(across[0])} in all. Get a certificate from each one.",
            cls="text-sm font-bold text-ink",
        )
        if across
        else None,
        P(
            "Benefits offices usually ask for one month at a time. You can get a "
            "certificate for a single month from Hours.",
            cls=TextPresets.muted_sm,
        )
        if snap["period"] == "all"
        else None,
        Ol(
            Li(P("Download the PDF above."), cls=step),
            Li(
                P(
                    "Ask the nonprofit to sign and date it. CalFresh asks for a "
                    "signature, and many schools do too. You can send this message:"
                ),
                P(
                    message,
                    cls="break-words rounded-lg border border-line p-3 text-sm",
                ),
                Div(
                    A(
                        "Email the nonprofit",
                        href=f"mailto:{quote(email, safe='@')}"
                        f"?subject={quote('Signature for my volunteer hours')}"
                        f"&body={quote(message)}",
                        cls=SMALL_LINK + " inline-flex min-h-11 items-center",
                    )
                    if email
                    else None,
                    Button(
                        "Share",
                        type="button",
                        hidden=True,
                        data_share=message,
                        cls=ButtonT.default,
                    ),
                    cls="flex flex-wrap items-center gap-4",
                ),
                cls=step,
            ),
            Li(
                P(
                    "Hand in the signed copy. For CalFresh or Medi-Cal, upload a photo or "
                    "scan on BenefitsCal, or take it to your county office. BenefitsCal "
                    "asks for your case or application number: enter it there, never "
                    "in Causematch."
                ),
                A(
                    "Open BenefitsCal",
                    Span(" ↗", aria_hidden="true"),
                    Span(" (opens in a new tab)", cls="sr-only"),
                    href="https://benefitscal.com/",
                    target="_blank",
                    rel="noopener noreferrer",
                    cls=SMALL_LINK + " inline-flex min-h-11 items-center gap-1",
                ),
                cls=step,
            ),
            cls="list-decimal space-y-4 pl-5",
        ),
        P(
            "The school or office decides what it accepts, so ask first if you can.",
            cls=TextPresets.muted_sm,
        ),
        Script(src="/static/share.js", defer=True),
        cls="cm-noprint mt-5 w-full space-y-3 p-5 " + CARD,
    )


@ar("/hours/certificate/{cert_id}.pdf", methods=["GET"])
async def certificate_pdf(req, cert_id: str):
    return await run_in_threadpool(_sync_pdf, req.scope["uid"], cert_id)


def _sync_pdf(uid, cert_id):
    """The owner's certificate as a PDF, built from the stored snapshot. A snapshot that
    no longer matches its signature is not offered."""
    try:
        c = data.my_certificate(uid, cert_id)
    except (LookupError, PermissionError):
        return Response(NOT_FOUND, status_code=404)
    if not c["genuine"]:
        return Response(NOT_FOUND, status_code=404)
    if not security.take_token("pdf", uid):
        return security.too_many(retry_after=security.BUCKETS["pdf"][1])
    pdf = build_pdf(c["snapshot"], c["id"], f"{public_base_url()}/check/{c['id']}")
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{pdf_filename(c["snapshot"])}"',
            "Cache-Control": "private, no-store",
        },
    )


@ar("/hours/certificate/{cert_id}", methods=["GET"])
def certificate_page(req, cert_id: str):
    uid = req.scope["uid"]
    try:
        c = data.my_certificate(uid, cert_id)
    except (LookupError, PermissionError):
        return Response(NOT_FOUND, status_code=404)
    if not c["genuine"]:  # a signature that no longer matches: not shown, as in the PDF
        return Response(NOT_FOUND, status_code=404)
    return VolunteerShell(
        "me",
        Div(BackLink("/me/hours", "Hours"), cls="cm-noprint pb-2"),
        Certificate(c),
        Div(
            P("Anyone with this link can check this certificate:", cls="text-ink"),
            P(
                f"{public_base_url()}/check/{c['id']}",
                cls="break-words font-mono text-sm font-bold text-ink",
            ),
            cls="space-y-1 pt-3",
        ),
        A(
            "Download PDF",
            href=f"/hours/certificate/{c['id']}.pdf",
            cls="uk-btn uk-btn-primary cm-noprint mt-3 inline-flex h-12 items-center",
        ),
        P(
            "To keep a copy, print this page or save it as a PDF from your browser.",
            cls=TextPresets.muted_sm + " cm-noprint pt-3",
        ),
        SendSteps(c, month_across_nonprofits(uid, c["period"])),
        A(
            "Withdraw this certificate",
            href=f"/hours/certificate/{c['id']}/withdraw",
            cls=SMALL_LINK + " cm-noprint mt-3 inline-flex min-h-11 items-center",
        ),
        uid=uid,
    )


@ar("/hours/certificate/{cert_id}/withdraw", methods=["GET"])
def withdraw_certificate_confirm(req, cert_id: str):
    uid = req.scope["uid"]
    try:
        data.my_certificate(uid, cert_id)
    except (LookupError, PermissionError):
        return Response(NOT_FOUND, status_code=404)
    return VolunteerShell(
        "me",
        H1("Withdraw this certificate?", cls=TITLE),
        Div(
            P(
                "Its check link will say the certificate was withdrawn, and nothing "
                "else. Copies you already gave out stop being checkable. You can issue "
                "a new one from Hours.",
                cls="text-ink",
            ),
            PlainForm(
                Button("Withdraw", cls=ButtonT.destructive),
                A(
                    "Keep it",
                    href=f"/hours/certificate/{cert_id}",
                    cls=SMALL_LINK + " ml-4",
                ),
                action=f"/hours/certificate/{cert_id}/withdraw",
                method="post",
                cls="flex items-center pt-2",
            ),
            cls="space-y-3 p-5 " + CARD,
        ),
        uid=uid,
    )


@ar("/hours/certificate/{cert_id}/withdraw", methods=["POST"])
def withdraw_certificate(req, cert_id: str):
    try:
        data.withdraw_certificate(req.scope["uid"], cert_id)
    except PermissionError:
        return Response(NOT_FOUND, status_code=404)
    return Redirect("/me/hours?notice=withdrawn")


# --- the public check link ----------------------------------------------------------------


def CheckRow(label, value):
    return Div(
        Span(label, cls=TextPresets.muted_sm),
        Span(value, cls="text-right font-bold text-ink"),
        cls="flex items-baseline justify-between gap-4 py-2",
    )


def CheckPage(r):
    """What the check link says for data.check_certificate's result; (page, status)."""
    state = r["state"]
    if state == "unknown":
        return SimplePage(
            "Not a Causematch record",
            P("This is not a Causematch record.", cls="mt-2 text-ink"),
        ), 404
    if state == "withdrawn":
        return SimplePage(
            "Withdrawn", P("This certificate was withdrawn.", cls="mt-2 text-ink")
        ), 200
    period = "All hours" if r["period"] == "all" else month_name(r["period"])
    changed = state == "changed"
    return SimplePage(
        "Hours have changed" if changed else "Genuine certificate",
        P(
            "This is a genuine Causematch certificate as it was issued, but "
            f"{r['org']} has corrected the hours it confirmed since then. "
            "The figures below are as issued."
            if changed
            else "This is a genuine Causematch certificate, unchanged since it was issued.",
            cls="mt-2 text-ink",
        ),
        Div(
            CheckRow("Volunteer", r["volunteer"]),
            CheckRow("Nonprofit", r["org"]),
            *([CheckRow("EIN", ein_label(r["ein"]))] if r["ein"] else []),
            CheckRow("Period", period),
            CheckRow(
                "Hours when issued" if changed else "Total hours",
                minutes_label(r["minutes"]),
            ),
            CheckRow("Issued", long_date(r["issued"])),
            CheckRow("Signature code", Span(r["code"], cls="font-mono")),
            cls="mt-4 divide-y divide-line",
        ),
    ), 200


@ar("/check/{code}", methods=["GET"])
async def check_link(req, code: str):
    return await run_in_threadpool(_sync_check, req, code)


def _sync_check(req, code):
    if not security.allow((security.CHECK_PER_IP, security.ip_subject(req))):
        return security.too_many()
    page, status = CheckPage(data.check_certificate(code))
    return FtResponse(
        (Meta(name="robots", content="noindex"), *page),
        status_code=status,
        headers={
            "X-Robots-Tag": "noindex, nofollow",
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )
