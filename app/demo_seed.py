"""The demo's data: invented or real nonprofits with sample openings, and the people a demo
signs in as. scripts/demo.py and scripts/screenshots.py seed a local throwaway database
with it, and a preview (config.is_preview) seeds itself at startup (seed_preview).

Imports nothing from app at module level: scripts/demo.py sets the environment app.db
reads after importing this.

A seed file is a list of {name, ein, ntee_code, cause, website, mission, neighborhood,
zip, lat, lon, volunteer_url, logo_url, logo_file, photo_file, openings: [{title, about,
skills, typical_time, recurrence, orientation_required, source_url, photo_file}]}. Their
openings are samples: each is titled "Sample: ...". logo_file names a file in logos-raw/
and photo_file one in photos-raw/, both next to the seed file; each opening links to its
source_url, else the org's volunteer_url.
"""

import json
import logging
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("causematch")

LA = ZoneInfo("America/Los_Angeles")
STUDENT_PHONE = "(310) 555-0104"  # Ari, in the coordinator's inbox (_students)
ME_PHONE = "(310) 555-0100"  # Sam, with matches, a chat and shifts (demo_volunteer)
NO_PHOTO_PHONE = "(310) 555-0103"  # Priya, who has no photo yet
# Their emailed-link sign-in, without config.demo_matches only (_email_sign_in)
ME_EMAIL = "sam@demo.causematch.test"
NO_PHOTO_EMAIL = "priya@demo.causematch.test"
COORDINATOR = ("pat@demo.causematch.test", "Pat Doe, volunteer lead")
# the stand-in coordinators of the other orgs (data.DEMO_TEAM_DOMAIN), by turns
TEAM_NAMES = ("Rosa", "Alex", "Jamie", "Noor", "Luis", "Kim", "Theo", "Dana")
ADMIN = ("ada@demo.causematch.test", "Ada (Causematch admin)")
# The admin's one pending claim (_pending_claim): an invented nonprofit and claimant, the
# video's nonprofit (scripts/video/README.md) with a claimant of the demo's own
CLAIM_ORG = ("Silver Lake Garden Friends", "990000001")  # name, EIN
CLAIMANT = ("jordan@demo.causematch.test", "Jordan Ellis")
CONFIRMING_ORG = "Downtown Harvest Kitchen"  # the invented org that confirms hours
HOURS_EMAIL = "hours@example.org"  # a nonprofit that confirms hours has to give one
SOON_TIMES = ("10:00", "13:00", "16:00", "18:30")  # tomorrow's shifts (_soon_shifts)
# the seed file's words -> the opening form's values (app/routes/org.py)
RECURRENCE = {
    "one-time": "one_time",
    "one_time": "one_time",
    "weekly": "weekly",
    "monthly": "monthly",
    "flexible": "flexible",
}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


# A time, maybe the start of a range: "9:30am", "5-7pm", "10am-noon", "12-2pm". The hour
# is not part of a decimal ("1.5-2 hour slots"), and a range followed by a unit is a
# duration ("2-3 hours"), not a time.
TIME = re.compile(
    r"(?<![\d.:])(\d{1,2})(?::(\d{2}))?(?![\d.])\s*(am|pm)?"
    r"(?:\s*[-–]\s*(?:(\d{1,2})(?::\d{2})?\s*(am|pm)?|(noon)))?"
    r"(?!\s*(?:hours?|hrs?|minutes?|mins?)\b)(?!-?\s*hour)"
)


def _clock(text):
    """(hour, minute) a free-text time starts at ("9:30am-noon" -> (9, 30)), or None.

    A start without am/pm takes the range end's: "7-9pm" -> 19:00, "11-1pm" -> 11:00. A
    bare range with neither ("5-7") reads 1 to 6 as afternoon: volunteer shifts at 5 are
    in the evening. A lone number with neither am/pm nor minutes is not a time."""
    for m in TIME.finditer(text):
        hour, minute, own, end, end_m, noon = (
            int(m[1]),
            int(m[2] or 0),
            m[3],
            m[4],
            m[5],
            m[6],
        )
        if not (own or m[2] or end or noon):
            continue
        if own:
            hour = hour % 12 + (12 if own == "pm" else 0)
        elif noon or end_m == "pm":
            end_hour = 12 if noon else int(end) % 12 + 12
            if hour < 12 and hour + 12 <= end_hour:
                hour += 12
        elif not end_m and 1 <= hour <= 6:
            hour += 12
        return (hour, minute) if hour < 24 and minute < 60 else None
    return None


def first_start(typical_time, i=0, today=None):
    """The next shift's start, "YYYY-MM-DDTHH:MM" in LA time, from a free-text time like
    "Saturdays 9:30am-noon", at least 2 days out; a weekend morning when it names no day
    and no time. i spreads the openings that fall back to that over the next weekends."""
    text = (typical_time or "").lower()
    today = today or datetime.now(LA).date()
    day = re.search(
        r"\b(mon|tues?|weds?|thu|thurs?|fri|sat|sun)(?:[a-z]*day)?s?\b", text
    )
    clock = _clock(text)
    if day:
        weekday = DAYS.index(day[1][:3])
        ahead = (weekday - today.weekday()) % 7 or 7
        date = today + timedelta(days=ahead + (7 if ahead < 2 else 0))
    elif "daily" in text:
        date = today + timedelta(days=2 + i % 4)
    else:
        weekday = 5 + i % 2  # Saturday, then Sunday
        ahead = (weekday - today.weekday()) % 7 or 7
        date = today + timedelta(
            days=ahead + (7 if ahead < 2 else 0) + 7 * (i // 2 % 3)
        )
    hour, minute = clock or (9 + i % 2, 0)
    return f"{date}T{hour:02d}:{minute:02d}"


# A sample opening's kind of work, guessed from its cause (the seed file doesn't say):
# (setting, effort, group size). A demo stand-in; real nonprofits fill these in.
WORK_BY_CAUSE = {
    "environment-parks": ("outdoor", "active", "big"),
    "food-insecurity": ("indoor", "moderate", "small"),
    "animal-shelters": ("", "moderate", "small"),
    "homelessness-services": ("indoor", "moderate", "big"),
}


def _sample_work(cause, i):
    """The sample work fields of the i-th opening, whose cause is `cause`."""
    setting, effort, group = WORK_BY_CAUSE.get(cause, ("", "", ""))
    return {
        "setting": setting,
        "effort": effort,
        "group_size": group,
        "first_timer_ok": i % 2 == 0,
        "languages": json.dumps(["es"] if i % 3 == 0 else []),
    }


def picture(folder, name, kind):
    """photos.process of folder/name (one of the seed's downloaded files), or None.

    Those folders hold untrusted downloads: a file is only ever read as bytes and decoded
    by Pillow, which re-encodes it. An SVG (Pillow can't read one) or anything else it
    can't read is skipped, and the card falls back to the logo or the cause art."""
    from app import photos

    if not (folder and name):
        return None
    path = folder / Path(name).name
    if not path.is_file() or path.is_symlink():
        print(f"  skipped {path.name}: no such file", file=sys.stderr)
        return None
    try:
        return photos.process(path.read_bytes(), kind)
    except photos.BadPhoto:
        print(f"  skipped {path.name}: not a picture Pillow reads", file=sys.stderr)
        return None


def load_orgs(orgs, media=None):
    """Insert the seed file's nonprofits as verified orgs with sample openings, with
    their logos and photos when `media` (the seed file's folder) holds them."""
    from app import data
    from app.choices import SKILLS
    from app.db import Opening, Org, db, now, openings
    from app.db import orgs as org_table
    from app.forms import https_url

    logos = media / "logos-raw" if media else None
    shots = media / "photos-raw" if media else None
    skills = {k for k, _ in SKILLS}
    i = 0
    with db.conn:
        for o in orgs:
            org = org_table.insert(
                Org(
                    name=o["name"],
                    ein=o.get("ein") or None,
                    verified_at=now(),
                    causes=json.dumps([o["cause"]]),
                    lat=o["lat"],
                    lon=o["lon"],
                    about=o.get("mission") or "",
                    intro="cold",
                    created_at=now(),
                    city="Los Angeles",
                    zip=o.get("zip") or "",
                    ntee_code=o.get("ntee_code") or "",
                    website=https_url(o.get("website")),
                )
            )
            for column, owner, kind, folder, name in (
                ("logo_key", "org_logo", "logo", logos, o.get("logo_file")),
                ("photo_key", "org_photo", "card", shots, o.get("photo_file")),
            ):
                if p := picture(folder, name, kind):
                    key = data.store_photo(owner, org.id, p)
                    org_table.update(id=org.id, **{column: key})
            for x in o.get("openings", []):
                p = picture(shots, x.get("photo_file"), "card")
                opening = openings.insert(
                    Opening(
                        org_id=org.id,
                        title=f"Sample: {x['title']}",
                        about=x.get("about") or "",
                        causes=json.dumps([o["cause"]]),
                        skills=json.dumps(sorted(set(x.get("skills", [])) & skills)),
                        lat=o["lat"],
                        lon=o["lon"],
                        neighborhood=o.get("neighborhood") or "",
                        remote=False,
                        starts_at=first_start(x.get("typical_time"), i),
                        duration_minutes=(2, 3, 4)[i % 3] * 60,
                        recurrence=RECURRENCE.get(x.get("recurrence"), "flexible"),
                        slots=4 + i % 5,
                        orientation_required=x.get("orientation_required") or "no",
                        status="open",
                        notes="",
                        reply_channel="email",
                        adult_confirmed=True,
                        created_at=now(),
                        **_sample_work(o["cause"], i),
                        event_url=https_url(x.get("source_url"))
                        or https_url(o.get("volunteer_url")),
                    )
                )
                if p:
                    key = data.store_photo("opening", opening.id, p)
                    openings.update(id=opening.id, photo_key=key)
                i += 1


def _volunteer(phone, name, hood, causes, skills, frequency):
    from app import data
    from app.auth import normalize_phone

    uid = data.get_or_create_volunteer(normalize_phone(phone))
    return _onboard(uid, name, hood, causes, skills, frequency)


def _onboard(uid, name, hood, causes, skills, frequency, teen=None):
    from app import data

    data.save_onboarding(
        uid,
        display_name=name,
        neighborhood=hood,
        lat=34.03,
        lon=-118.42,
        radius_km=60,
        causes=causes,
        # day slots and a Home place, as onboarding saves them
        availability=["sat_morning", "sun_morning", "tue_evening", "thu_evening"],
        skills=skills,
        frequency=frequency,
        heard_from="personal",
        place={
            "label": "Home",
            "lat": 34.03,
            "lon": -118.42,
            "area": hood,
            "mode": "car",
            "max_minutes": 0,  # any distance: every demo opening is in reach
        },
        teen=teen,
    )
    return uid


def _fill_invented_openings(ids=None):
    """The invented seed's openings (those with these ids; all by default), given what
    real ones carry: kind of work and a language now and then, so their cards show it
    all. They carry no event link: an invented opening has no website to send anyone to."""
    from app.db import openings

    for i, o in enumerate(openings(order_by="id")):
        if ids is not None and o.id not in ids:
            continue
        cause = (json.loads(o.causes or "[]") or [""])[0]
        openings.update(
            id=o.id,
            **_sample_work(cause, i),
        )


def _preferences(uid):
    """ME_PHONE's match preferences: two places (Home in Sawtelle by car, Work Downtown by
    transit), three-state causes, a day grid and a free date, so /me/preferences and the
    cards show them."""
    from app import data
    from app.geo import neighborhood_latlon, zip_latlon

    home = zip_latlon("90025")  # Sawtelle
    work = neighborhood_latlon("Downtown")[1]
    data.save_preferences(
        uid,
        causes={
            "food-insecurity": "love",
            "animal-shelters": "love",
            "environment-parks": "open",
        },
        availability=[
            "tue_evening",
            "thu_evening",
            "sat_morning",
            "sat_afternoon",
            "sun_morning",
        ],
        # tomorrow too: free for the urgent call (_urgent_call)
        free_dates=[
            (datetime.now(LA) + timedelta(days=d)).date().isoformat() for d in (1, 10)
        ],
        horizon_days=31,
        commitment="either",
        setting="either",
        effort="active",
        first_timer=True,
        languages=["es"],
        skills=["physical", "car"],
        frequency="weekly",
        # quiet only 2 to 5 am, so a demo at any usual hour shows the wave
        urgent={"on": True, "window": "48h", "quiet_from": 2, "quiet_to": 5,
                "per_week": 3},
        places=[
            {"label": "Home", "lat": home[0], "lon": home[1], "area": "Sawtelle",
             "mode": "car", "max_minutes": 45},
            {"label": "Work", "lat": work[0], "lon": work[1], "area": "Downtown",
             "mode": "transit", "max_minutes": 30},
        ],
    )  # fmt: skip


def _past_shift(match_id, coordinator, days_ago, status, minutes):
    from app.db import Shift, now, shifts

    when = (datetime.now(LA) - timedelta(days=days_ago)).strftime("%Y-%m-%dT09:00")
    marked = status != "scheduled"
    shifts.insert(
        Shift(
            match_id=match_id,
            starts_at=when,
            duration_minutes=minutes,
            # an attended shift carries the hours its nonprofit confirmed
            confirmed_minutes=minutes if status == "completed" else None,
            status=status,
            kind="added",
            created_by=coordinator,
            created_at=now(),
            marked_at=now() if marked else None,
            marked_by=coordinator if marked else None,
        )
    )


def drawn_photo(seed=0):
    """A JPEG drawn here (a sun over hills), for demo profiles: never a real person."""
    import io

    from PIL import Image, ImageDraw

    sky = [(255, 214, 170), (190, 225, 240), (250, 200, 210)][seed % 3]
    im = Image.new("RGB", (900, 900), sky)
    d = ImageDraw.Draw(im)
    d.ellipse((520, 140, 760, 380), fill=(255, 170, 60))
    d.ellipse((-200, 520, 700, 1300), fill=(90, 160, 100))
    d.ellipse((300, 600, 1200, 1400), fill=(60, 130, 80))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def seed(seed_file=None):
    """Orgs and openings, then people: a coordinator and an admin, a stand-in coordinator
    for every other org (_teams), volunteers who liked the coordinator's opening, and
    ME_PHONE's volunteer with an accepted match (chat, upcoming and past shifts), another
    upcoming shift and a waiting like; then the coordinator's urgent call for tomorrow
    9 am, the first card in ME_PHONE's deck, and its first wave (the fake SMS log shows
    ME_PHONE's text); last, an unverified nonprofit with a pending claim for the admin
    (_pending_claim). Returns what a demo needs to sign in.

    Without config.demo_matches, Sam and Priya sign in with the emailed link (ME_EMAIL,
    NO_PHOTO_EMAIL). With it on, "Try it as a volunteer" signs each visitor in as a fresh
    copy of Sam instead (demo_volunteer), and this one stays for the coordinator's inbox
    and chat."""
    from app import data, photos
    from app.auth import normalize_phone
    from app.db import (
        ensure_causes,
        matches,
        now,
        openings,
        orgs,
        seed_demo,
        seed_demo_org,
    )

    ensure_causes()
    if seed_file:
        path = Path(seed_file)
        load_orgs(json.loads(path.read_text()), path.resolve().parent)
        # The demo nonprofit is invented, never one of the file's real ones: it is the
        # coordinator's org, the one that confirms hours, and the one whose name a
        # certificate shows. Its openings are samples, like the file's.
        org, invented = seed_demo_org(CONFIRMING_ORG)
        orgs.update(
            id=org.id,
            verified_at=org.verified_at or now(),
            confirms_hours=True,
            hours_email=HOURS_EMAIL,
            calfresh_hours=True,
            medi_cal_hours=True,
        )
        for o in invented:
            openings.update(id=o.id, title=f"Sample: {o.title}")
        _fill_invented_openings([o.id for o in invented])
    else:
        seed_demo()
        org = orgs()[0]
        # The coordinator's org confirms hours too: a demo copy's confirmed shift is there
        for o in orgs():  # app/db.py verifies them in development only; a preview's too
            confirms = o.name == CONFIRMING_ORG or o.id == org.id
            orgs.update(
                id=o.id,
                verified_at=o.verified_at or now(),
                confirms_hours=confirms,
                hours_email=HOURS_EMAIL if confirms else None,
                calfresh_hours=confirms,
                medi_cal_hours=confirms,
            )
        _fill_invented_openings()
    coord = data.add_coordinator(COORDINATOR[0], org.id, name=COORDINATOR[1])
    data.add_admin(*ADMIN)
    first = next(
        o for o in openings(order_by="id") if o.org_id == org.id and o.status == "open"
    )

    others = [
        _volunteer(f"31055501{n:02d}", name, hood, [cause], skills, freq)
        for n, (name, hood, cause, skills, freq) in enumerate(
            [
                ("Maya", "Palms", "food-insecurity", ["physical"], "weekly"),
                ("Jordan", "Culver City", "environment-parks", ["car"], "monthly"),
                (
                    "Priya",
                    "Mar Vista",
                    "animal-shelters",
                    ["food_handling", "music"],
                    "once",
                ),
            ],
            start=1,  # (310) 555-0101 to 0103: 0100 is ME_PHONE
        )
    ]
    for n, (uid, last, pronouns, bio, interests) in enumerate(
        zip(
            others,
            ("Okafor", "Reyes", ""),
            ("she/her", "", "he/him"),
            (
                "Nurse on night shifts, free most mornings. I love a busy kitchen.",
                "Retired teacher. Happy to drive and to garden.",
                "",
            ),
            (["cooking", "kids"], ["gardening", "teaching"], ["animals"]),
            strict=True,
        )
    ):
        if n < 2:  # Priya stays without a photo: the initial shows instead
            data.set_volunteer_photo(uid, photos.process(drawn_photo(n + 1)))
        data.save_profile_details(
            uid,
            first_name=data.get_profile(uid).display_name,
            last_name=last,
            pronouns=pronouns,
            bio=bio,
            interests=interests,
        )
    for uid in others:
        data.swipe(uid, first.id, True)
    data.decide(
        coord, matches(where="volunteer_id = ?", where_args=[others[0]])[0].id, True
    )
    data.report_volunteer(  # an open report with a photo, for the admin's queue
        coord,
        matches(where="volunteer_id = ?", where_args=[others[1]])[0].id,
        "inappropriate_profile",
        "Demo report: is this landscape really the volunteer?",
    )

    _teams(org.id)
    me = _sam(data.get_or_create_volunteer(normalize_phone(ME_PHONE)))
    _email_sign_in(me, ME_EMAIL)
    _email_sign_in(others[2], NO_PHOTO_EMAIL)
    m = data.swipe(me, first.id, True)
    data.decide(coord, m.id, True)
    data.send_message(
        coord, m.id, "Hi Sam! Thanks for signing up. We start at 9, side door."
    )
    data.send_message(me, m.id, "Great, see you there. Anything I should bring?")
    data.send_message(coord, m.id, "Closed-toe shoes. We have gloves and coffee.")
    _past_shift(m.id, coord, 14, "completed", first.duration_minutes)
    _past_shift(m.id, coord, 2, "scheduled", first.duration_minutes)  # to mark
    _preferences(me)
    soon = _soon_shifts(me, org.id)
    urgent = _urgent_call(coord, org, first, sample=bool(seed_file))
    _screening_opening(coord, org, sample=bool(seed_file))
    _instant_opening(coord, org, sample=bool(seed_file))
    # the match with the coordinator holds a chat and shifts already
    _matches(me, org.id, ("calendar", "waiting"))
    _pending_claim()
    # last, so nothing above (the moved shifts, the matches) picks from them
    welcoming = _first_deck_openings(
        next(g for g in orgs() if g.name == CONFIRMING_ORG), sample=bool(seed_file)
    )
    _students(coord, org, welcoming)
    return {
        "org": org.name,
        "match_id": m.id,
        "coordinator_id": coord,
        "opening_id": first.id,
        "urgent_opening_id": urgent,
        "soon_opening_ids": soon,
    }


def _pending_claim():
    """CLAIM_ORG as the IRS import leaves a nonprofit (unverified, unclaimed, no openings)
    and CLAIMANT's pending request to manage it, so Admin > Claims has one to approve. The
    org already carries the claim's EIN: approving never asks ProPublica. Unverified, it
    is in no deck until then; after, it is verified and CLAIMANT is its owner."""
    from app import data
    from app.db import Org, now, orgs

    name, ein = CLAIM_ORG
    orgs.insert(
        Org(
            name=name,
            ein=ein,
            causes=json.dumps(["environment-parks"]),
            lat=34.0869,
            lon=-118.2702,
            intro="cold",
            created_at=now(),
            city="Los Angeles",
            zip="90026",
        )
    )
    data.submit_claim(ein, name, CLAIMANT[1], CLAIMANT[0])


def _email_sign_in(uid, email):
    """Let a seeded volunteer sign in with the emailed link to `email`, as one who signed
    up by email can (a phone is never a way in). Not with config.demo_matches on: every
    visitor would share the one account; there "Try it as a volunteer" gives each a copy."""
    from app import data, oauth
    from app.config import demo_matches

    if not demo_matches():
        claims = oauth.Claims(data.EMAIL_SIGN_IN, email, email, True, "", "", "")
        data.link_identity(uid, claims)


def _sam(uid):
    """Profile uid becomes the demo volunteer Sam: onboarded, with a drawn photo and a
    profile (their match preferences come after, from _preferences)."""
    from app import data, photos

    _onboard(
        uid,
        "Sam",
        "Sawtelle",
        [
            "food-insecurity",
            "animal-shelters",
            "environment-parks",
            "homelessness-services",
        ],
        ["physical", "car"],
        "weekly",
    )
    data.set_volunteer_photo(uid, photos.process(drawn_photo()))
    data.save_profile_details(
        uid,
        first_name="Sam",
        last_name="Lee",
        pronouns="they/them",
        bio="Weekend hiker and home cook. Happy to lift boxes or walk dogs.",
        interests=["cooking", "hiking", "animals"],
    )
    return uid


def _student(uid):
    """Profile uid becomes the demo's high school student, whose parent (an address of the
    demo's, so its emails are only recorded) has agreed. Its id."""
    from app import data

    _onboard(
        uid,
        "Ari",
        "Mar Vista",
        ["food-insecurity", "environment-parks", "animal-shelters"],
        [],
        "weekly",
        teen=("16-17", f"parent{uid}@demo.causematch.test"),
    )
    data.save_profile_details(
        uid,
        first_name="Ari",
        last_name="Kim",
        pronouns="",
        bio="Eleventh grade. I need 20 service hours by June.",
        interests=["animals", "art"],
    )
    data.parent_agree(data.parent_key(uid), "Robin Kim")
    return uid


def _students(coord, org, opening_ids):
    """While students are on: these openings of the invented nonprofit welcome them, and
    one more on the coordinator's org, which a student likes, waits in the inbox. Never a
    seed file's own nonprofit: a real one says that for itself."""
    from app import data
    from app.auth import normalize_phone
    from app.config import teens_on
    from app.db import OpeningAge, now, opening_ages

    if not teens_on():
        return
    for n, i in enumerate(opening_ids):
        opening_ages.insert(
            OpeningAge(
                opening_id=i, min_age=(14, 16)[n % 2], set_by=coord, set_at=now()
            )
        )
    saturday = datetime.now(LA).date() + timedelta(days=8)
    saturday += timedelta(days=(5 - saturday.weekday()) % 7)
    sorting = data.create_opening(
        coord,
        org.id,
        title="Sample: Student Saturday at the pantry",
        about="High school students sort cans and pack boxes together. Two staff members "
        "lead every shift, and we sign service-hour forms.",
        cause=json.loads(org.causes)[0],
        lat=org.lat,
        lon=org.lon,
        neighborhood=_hood(org),
        starts_at=f"{saturday}T10:00",
        recurrence="weekly",
        duration_minutes=180,
        slots=8,
        orientation_required="same_day",
        notes="",
        meeting_place="Sample address: 100 Example Street, side door. Free parking.",
        reply_channel="email",
        min_age=14,
    )
    student = _student(data.get_or_create_volunteer(normalize_phone(STUDENT_PHONE)))
    data.swipe(student, sorting, True)


def _teams(coordinator_org_id):
    """A stand-in coordinator for every org but the demo coordinator's, so their openings
    can be matched (and, with config.demo_matches, say yes by themselves)."""
    from app import data
    from app.db import orgs

    for n, o in enumerate(x for x in orgs(order_by="id") if x.id != coordinator_org_id):
        name = TEAM_NAMES[n % len(TEAM_NAMES)]
        data.add_coordinator(
            f"team{o.id}@{data.DEMO_TEAM_DOMAIN}", o.id, name=f"{name}, volunteer lead"
        )


def _matches(uid, coordinator_org_id, kinds):
    """One match per kind ("calendar": accepted, with an upcoming shift; "waiting": liked
    two days ago, still unanswered) for the seed's own Sam, each from another org a stand-in team
    runs and, while it can, in another cause; logos first, and the openings with the most
    room. The coordinator's org gets none, and an opening in the next 48 hours only when
    nothing else is left: those are the "Free in the next 48h" cards."""
    from app import data
    from app.db import matches, openings

    soon = (datetime.now(LA) + timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M")
    found = []
    for card in data.deck(uid, 200):
        o = openings[card["id"]]
        team = data.demo_team(o.org_id)
        if card["call_id"] or o.org_id == coordinator_org_id or team is None:
            continue
        rank = (o.starts_at < soon, not card["logo"], -data.open_spots(team, o.id))
        found.append((rank, o, team, (json.loads(o.causes) or [""])[0]))
    found.sort(key=lambda f: f[0])
    orgs_used, causes_used = set(), set()
    for kind in kinds:
        pick = next(
            (
                f
                for f in found
                if f[1].org_id not in orgs_used and f[3] not in causes_used
            ),
            None,
        ) or next((f for f in found if f[1].org_id not in orgs_used), None)
        if pick is None:
            return
        _, o, team, cause = pick
        orgs_used.add(o.org_id)
        causes_used.add(cause)
        m = data.swipe(uid, o.id, True)
        # older than DEMO_ACCEPT_WITHIN: the auto-accept leaves it
        if kind == "waiting":
            two_days = datetime.now(UTC) - timedelta(days=2)
            matches.update(id=m.id, created_at=two_days.isoformat(timespec="seconds"))
            continue
        data.decide(team, m.id, True)


def demo_volunteer(phone, student=False):
    """ "Try it as a volunteer" while config.demo_matches is on (the auth route's hook,
    set by main.py): a fresh Sam for this visitor alone, with their preferences and photo
    and a full deck whose first card is the urgent call. Sam also arrives with a history
    at the coordinator's org: a match accepted 15 days ago on its first opening (whatever
    that opening's status now) and one completed shift 14 days ago with its hours
    confirmed, so Hours and a certificate work in one visit. No upcoming
    shift comes with it, and the match is already seen, takeover and Matches tab both.
    If that history can't be built the visitor still gets the plain Sam. Its profile id;
    None for any other number.

    student: a high school student instead ("Try it as a high school student"): Ari, 16
    or 17, whose parent has agreed, with no history."""
    from app import data
    from app.config import DEMO_PHONE  # ME_PHONE, in E.164

    if phone != DEMO_PHONE:
        return None
    if student:
        return _student(data.new_demo_volunteer())
    uid = _sam(data.new_demo_volunteer())
    try:  # under the data layer's lock, in one transaction
        data.arrive_with_history(uid, data.coordinator_by_email(COORDINATOR[0]))
    except Exception:
        log.warning("demo volunteer %s: no arrival history", uid, exc_info=True)
    _preferences(uid)
    return uid


def _soon_shifts(me, coordinator_org_id):
    """Moves up to len(SOON_TIMES) openings of the volunteer's deck to tomorrow, one per
    cause, so "Free in the next 48h" (shifts in the next 48 hours) has cards: first_start() puts
    every opening at least 2 days out. The coordinator's org is skipped: its openings hold
    the match and the urgent call. The moved ids."""
    from app import data
    from app.db import openings

    tomorrow = (datetime.now(LA) + timedelta(days=1)).date()
    causes, moved = set(), []
    for card in data.deck(me, 200):
        o = openings[card["id"]]
        cause = json.loads(o.causes or "[]")[:1]
        if o.org_id == coordinator_org_id or not cause or cause[0] in causes:
            continue
        causes.add(cause[0])
        openings.update(id=o.id, starts_at=f"{tomorrow}T{SOON_TIMES[len(moved)]}")
        moved.append(o.id)
        if len(moved) == len(SOON_TIMES):
            break
    return moved


# An opening per cause, built to pass every filter of the deck (data._deck_openings), so a
# tester's first deck is never empty whatever they pick at onboarding: remote (no distance
# gate), flexible (any "when I'm free", either commitment), with no setting, effort or
# group size said (any kind-of-work choice), no separate orientation, at a nonprofit that
# confirms hours. Each is a task done from home, on a computer: nothing by phone or text.
# cause -> (title, about)
FIRST_DECK = {
    "food-insecurity": (
        "Write recipe cards for the pantry boxes",
        (
            "Turn the week's produce box into a simple, low-cost recipe card in plain English. "
            "We print your cards and add them to each box."
        ),
    ),
    "environment-parks": (
        "Plan the kitchen garden's composting schedule",
        (
            "Help us cut food waste: from the kitchen's weekly scrap log, build a simple "
            "schedule of what goes to the compost bins and what feeds the community garden, "
            "in a shared spreadsheet. No outdoor work."
        ),
    ),
    "animal-shelters": (
        "Make the pet-food shelf's weekly wish list",
        (
            "We stock a pet-food shelf with a neighborhood animal shelter for guests who "
            "can't afford to feed their pets. Check the shelf's inventory sheet and write "
            "the weekly wish list we share with donors."
        ),
    ),
    "homelessness-services": (
        "Check the neighborhood resource guide",
        (
            "Read each listed shower, clinic and meal site's own website and mark which hours "
            "and addresses in our printed guide are out of date."
        ),
    ),
}


def _first_deck_openings(org, sample=False):
    """FIRST_DECK's openings at `org` (the nonprofit that confirms hours), which takes
    every one of those causes. They sit on a weekday afternoon, so they never rank above
    the openings the demo's volunteers are free for, and in the week ahead, so the
    shortest "how far ahead" setting keeps them. The ids."""
    from app.db import Opening, now, openings
    from app.db import orgs as org_table

    merged = json.loads(org.causes or "[]")
    merged += [s for s in FIRST_DECK if s not in merged]
    org_table.update(id=org.id, causes=json.dumps(merged))
    day = next(  # the last weekday of the next 3 to 6 days
        d
        for d in (datetime.now(LA).date() + timedelta(days=n) for n in (6, 5, 4, 3))
        if d.weekday() < 5
    )
    return [
        openings.insert(
            Opening(
                org_id=org.id,
                title=("Sample: " if sample else "") + title,
                about=about,
                causes=json.dumps([cause]),
                skills="[]",
                lat=org.lat,
                lon=org.lon,
                neighborhood="From home",
                remote=True,
                starts_at=f"{day}T{13 + i:02d}:00",
                duration_minutes=120,
                recurrence="flexible",
                slots=5,
                orientation_required="no",
                status="open",
                notes="",
                reply_channel="email",
                adult_confirmed=True,
                created_at=now(),
                setting="",
                effort="",
                group_size="",
                first_timer_ok=True,
                languages="[]",
            )
        ).id
        for i, (cause, (title, about)) in enumerate(FIRST_DECK.items())
    ]


def _urgent_call(coord, org, first, sample=False):
    """An urgent call, "needs 2 for tomorrow 9 am", auto-accepting, on the coordinator's
    other open opening (when the org has only one, it adds one: titled "Sample: ..." with
    a seed file's real nonprofits, like their other openings), and its first wave of
    texts. The opening's id."""
    from app import data, notify
    from app.db import openings

    other = next(
        (
            o
            for o in openings(order_by="id")
            if o.org_id == org.id and o.status == "open" and o.id != first.id
        ),
        None,
    )
    oid = (
        other.id
        if other
        else data.create_opening(
            coord,
            org.id,
            title=("Sample: " if sample else "") + "Restock the community fridge",
            about="Unload donated produce and restock the fridge outside the pantry.",
            cause=json.loads(org.causes)[0],
            lat=org.lat,
            lon=org.lon,
            neighborhood=_hood(org),
            starts_at=(datetime.now(LA) + timedelta(days=12)).strftime(
                "%Y-%m-%dT10:00"
            ),
            recurrence="weekly",
            duration_minutes=120,
            slots=4,
            orientation_required="no",
            notes="",
            reply_channel="email",
        )
    )
    tomorrow = (datetime.now(LA) + timedelta(days=1)).strftime("%Y-%m-%dT09:00")
    needed = min(2, data.open_spots(coord, oid))
    if needed:  # a fully booked opening takes no call
        data.post_urgent_call(coord, oid, tomorrow, needed, True)
        notify.send_urgent_waves()
    return oid


def _screening_opening(coord, org, sample=False):
    """An opening that needs the nonprofit's own screening, on the coordinator's org: the
    presenter likes it as a volunteer, then confirms the screening in the inbox. Posted
    after the urgent call, so it is neither the first card nor the call (a call is never
    on a screening opening). The opening's id."""
    from app import data

    today = datetime.now(LA).date() + timedelta(days=9)
    sunday = today + timedelta(days=(6 - today.weekday()) % 7)
    return data.create_opening(
        coord,
        org.id,
        title=("Sample: " if sample else "") + "Help with Sunday food pickups",
        about=(
            "Greet families at the side door and hand out pre-packed grocery bags. "
            "We confirm each new volunteer's screening before their first shift."
        ),
        cause=json.loads(org.causes)[0],
        lat=org.lat,
        lon=org.lon,
        neighborhood=_hood(org),
        starts_at=f"{sunday}T10:00",
        recurrence="weekly",
        duration_minutes=120,
        slots=3,
        orientation_required="no",
        notes="",
        reply_channel="email",
        screening_required=True,
        screening_kind="background_check",
        screening_url="https://example.org/",
        screening_note="Sample: fill in the short form on our screening partner's site. "
        "We pay for it, and it takes two or three days.",
    )


def _hood(org):
    """The neighborhood the org's own seeded openings name, so a sample opening put at
    the org's point is labelled with where that is."""
    from app.db import openings

    first = openings(
        where="org_id = ? AND NOT remote AND neighborhood != ''",
        where_args=[org.id],
        order_by="id",
        limit=1,
    )
    return first[0].neighborhood if first else ""


def _instant_opening(coord, org, sample=False):
    """An opening that books by itself (Opening.auto_book), on the coordinator's org: a
    like is a booked shift, and the inbox shows who. The opening's id."""
    from app import data

    saturday = datetime.now(LA).date() + timedelta(days=4)
    saturday += timedelta(days=(5 - saturday.weekday()) % 7)
    return data.create_opening(
        coord,
        org.id,
        title=("Sample: " if sample else "") + "Pack weekend lunches",
        about="Make sandwiches and pack lunch bags with a small team. No experience "
        "needed: we show you everything on the day.",
        cause=json.loads(org.causes)[0],
        lat=org.lat,
        lon=org.lon,
        neighborhood=_hood(org),
        starts_at=f"{saturday}T13:00",
        recurrence="weekly",
        duration_minutes=120,
        slots=12,
        orientation_required="no",
        notes="",
        meeting_place="Sample address: 100 Example Street, side door. Free parking.",
        reply_channel="email",
        auto_book=True,
    )


def sign_in_link(email):
    """A fresh emailed sign-in link (the fake emailer keeps it): one use, 15 minutes."""
    from app import data, notify

    uid = data.coordinator_by_email(email) or data.admin_by_email(email)
    return notify.send_login_link(email, data.create_login_token(uid))


def seed_preview(seed_dir=None):
    """A preview's startup (main.py): into an empty database only, seed() from seed_dir's
    orgs.json (with logos-raw/ and photos-raw/ beside it), else the invented orgs. The
    coordinator's and the admin's sign-in links go to the log, which Cloud Run keeps;
    /org/login shows a new coordinator link on the page in a preview."""
    from app.config import is_preview
    from app.db import orgs

    if not is_preview():
        raise RuntimeError(
            "seed_preview runs in a preview only (CAUSEMATCH_ENV=preview)"
        )
    if orgs.count:
        return
    info = seed(Path(seed_dir) / "orgs.json" if seed_dir else None)
    log.info("preview seeded %d orgs; the coordinator's is %s", orgs.count, info["org"])
    for role, (email, _) in (("coordinator", COORDINATOR), ("admin", ADMIN)):
        link = sign_in_link(email)
        log.info("preview %s %s (once, 15 minutes): %s", role, email, link)


# Kept by reset_preview: the causes, the rate limits' counts (keyed by hashed addresses,
# so a reset never refills them) and, with app.migrations.TABLE, the schema's record
RESET_KEEPS = ("cause", "rate_event")


def reset_preview(seed_dir=None):
    """The preview admin's "Reset demo data" (app/routes/admin.py; main.py binds it on a
    preview only): every row of every table but RESET_KEEPS and the migrations' is
    deleted, then the preview is seeded as at startup (main.py): ADMIN_EMAILS' admins,
    then seed_preview(seed_dir). The schema stays. One transaction under the data
    layer's lock, so a failure leaves the old rows and no request sees half of it.

    New profile ids continue past every old one: a session cookie still held (the
    admin's own, a volunteer's) names no profile, and is signed out, rather than whoever
    took its id; the database's session epoch is made anew too (data.session_epoch),
    which signs them out by itself. RuntimeError, before touching a row, outside a preview or on a database
    Litestream replicates (LITESTREAM_BUCKET set, or its _litestream_ tables there): a
    production service switched to CAUSEMATCH_ENV=preview would replicate the wipe."""
    from app import data
    from app.config import admin_emails, is_preview
    from app.db import db, now
    from app.migrations import TABLE

    if not is_preview():
        raise RuntimeError(
            "reset_preview runs in a preview only (CAUSEMATCH_ENV=preview)"
        )
    if (
        os.environ.get("LITESTREAM_BUCKET")
        or db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name LIKE '\\_litestream\\_%' ESCAPE '\\'"
        ).fetchone()
    ):
        raise RuntimeError(
            "reset_preview runs on an unreplicated database only: Litestream is here"
        )
    with data._lock:  # the lock every data function takes (re-entrant)
        try:
            with db.conn:
                tables = [
                    name
                    for (name,) in db.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table' "
                        "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' "
                        "AND name NOT LIKE '\\_litestream\\_%' ESCAPE '\\'"
                    )
                    if name not in (*RESET_KEEPS, TABLE)
                ]
                (top,) = db.conn.execute(
                    "SELECT coalesce(max(id), 0) FROM profile"
                ).fetchone()
                for name in tables:
                    db.conn.execute(f'DELETE FROM "{name}"')
                # a deleted profile at the old highest id while seeding: SQLite numbers
                # the new rows after it, and they keep their ids once it goes
                db.conn.execute(
                    "INSERT INTO profile (id, deleted_at) VALUES (?, ?)", [top, now()]
                )
                data.add_admins(admin_emails())
                seed_preview(seed_dir)
                db.conn.execute("DELETE FROM profile WHERE id = ?", [top])
        finally:
            # database_epoch's row went with the rest: once this commits, the next
            # session_epoch makes a new one and every earlier session is signed out; if
            # it rolled back, the old one is read again. Still under the lock, so no
            # request reads the cache in between.
            data.forget_session_epoch()
