import copy
import dataclasses
import functools
import hashlib
import hmac
import inspect
import json
import logging
import secrets
import threading
from datetime import UTC, date, datetime, timedelta

import apsw
from apswutils.db import NotFoundError

from app import db as _db
from app import match as _match
from app import photos as _photos
from app import prefs as _prefs
from app import signing as _signing
from app import totp as _totp
from app.choices import (
    ADULT,
    AGE_GROUPS,
    ANY_DISTANCE_KM,
    CHANNELS,
    DEFAULT_DEALBREAKERS,
    INTERESTS,
    LANGUAGES,
    MAX_MINUTES,
    MIN_AGES,
    PROGRAMS,
    SCREENING_KINDS,
    SHIFT_HOURS,
    SHIFT_LENGTHS,
)
from app.config import (
    contact_email,
    demo_address,
    demo_matches,
    phone_hash_key,
    teens_on,
)
from app.forms import BIDI, abuse_key, hidden_chars
from app.match import LA
from app.metrics_rows import fetch_rows

log = logging.getLogger("causematch")


def start(demo):
    """Run once at startup: the cause rows, and the invented demo rows when asked."""
    _db.ensure_causes()
    if demo:
        _db.seed_demo()


def _is_id(n):
    """A row id some table could hold: an int in 1 .. 2**63-1 (SQLite's integer range)."""
    return isinstance(n, int) and not isinstance(n, bool) and 0 < n < 2**63


_LOCAL_FORMAT = "%Y-%m-%dT%H:%M"


def _local_now():
    """Wall clock in Los Angeles, the zone openings' starts_at are stored in."""
    return datetime.now(LA).strftime(_LOCAL_FORMAT)


def next_start(starts_at, recurrence, status="open"):
    """When an opening next starts, LA wall clock: its stored starts_at, except that a
    weekly opening, not closed, whose start has passed rolls forward whole weeks to its
    first start from now on, on the same weekday at the same wall-clock time (naive local
    arithmetic, so 9:00 AM stays 9:00 AM across a DST change). Nothing is written:
    starts_at keeps the first date, and every reader of an opening's start goes through
    this (the deck, the like's shift, the dashboard, the inbox, the chat)."""
    now = _local_now()
    if recurrence != "weekly" or status == "closed" or starts_at >= now:
        return starts_at
    start = datetime.fromisoformat(starts_at)
    week = timedelta(weeks=1)
    weeks = -((start - datetime.fromisoformat(now)) // week)  # whole weeks, rounded up
    rolled = start + weeks * week
    # a wall time the clocks skip (Sunday 02:30 on the spring-forward night) moves on to the
    # next valid one (03:30), as the post form would refuse it
    rolled = (
        rolled.replace(tzinfo=LA).astimezone(UTC).astimezone(LA).replace(tzinfo=None)
    )
    return rolled.strftime(_LOCAL_FORMAT)


def local_today():
    """Today's date in Los Angeles, "YYYY-MM-DD"."""
    return datetime.now(LA).date().isoformat()


# The travel minutes a sign-up radius stood for (app/routes/onboarding.py TRAVEL).
RADIUS_MINUTES = {8: 15, 16: 30, 25: 45}
LANGUAGE_NAMES = dict(LANGUAGES)
TRAVEL_PHRASE = {
    "car": "by car",
    "transit": "by transit",
    "bike": "by bike",
    "walk": "on foot",
}


def _with_minutes(place, minutes):
    """The place with this travel time, and the reach and distance scale it gives."""
    reach = _match.reach_km(place["mode"], minutes)
    return {
        **place,
        "max_minutes": minutes,
        "reach_km": reach,
        "scale_km": reach or ANY_DISTANCE_KM,
    }


def _widening(key):
    """(place index, minutes) of a "widen:<i>:<minutes>" relaxation key."""
    return map(int, key.split(":")[1:])


def _places(me):
    """The volunteer's places, as match.best_place takes them; scale_km scales the distance
    score. A profile with no saved place has one, Home: its sign-up ZIP by car, reaching
    exactly its radius, so its deck stays as it was."""
    rows = _db.places(where="user_id = ?", where_args=[me.id], order_by="id")
    if rows:
        return [
            _with_minutes(
                {
                    k: getattr(p, k)
                    for k in ("id", "label", "lat", "lon", "area", "mode")
                },
                p.max_minutes,
            )
            for p in rows
        ]
    if None in (me.lat, me.lon):
        return []
    radius = me.radius_km
    gated = bool(radius) and radius < ANY_DISTANCE_KM
    return [
        {
            "id": None,
            "label": "Home",
            "lat": me.lat,
            "lon": me.lon,
            "area": me.neighborhood or "My sign-up ZIP",
            "mode": "car",
            "max_minutes": RADIUS_MINUTES.get(radius, 0) if gated else 0,
            "reach_km": radius if gated else None,
            "scale_km": radius,
        }
    ]


TODAY_HOURS = 48  # "Free in the next 48h": shifts starting this soon


def _deck_prefs(me):
    """Everything about the volunteer that shapes the deck, read once. relaxations()
    changes one value of a copy and counts what the deck would hold."""
    return {
        "causes": _prefs.cause_prefs(me),
        "places": _places(me),
        "horizon_days": _prefs.horizon_days(me),
        "dealbreakers": _prefs.dealbreakers(me),
        "verified_hours": _prefs.verified_hours(me),
        "availability": json.loads(me.availability or "[]"),
        "free_dates": _prefs.free_dates(me, local_today()),
        "commitment": _prefs.commitment(me),
        "work": _prefs.work(me),
        "orientation_ok": _prefs.orientation_ok(me),
    }


class CallPosted(Exception):
    """A like on a card drawn before the opening's urgent call was posted (_swipe)."""

    def __init__(self, call):
        super().__init__("an urgent call was posted on this opening")
        self.call = call


def _deck_openings(uid, today=False, p=None, calls=None, saved_too=False):
    """[(opening, active cause labels, km, (place, km, minutes) or None)] this volunteer
    could still swipe on. saved_too: a student's saved likes as well (_waits).

    swipe() checks visibility with this same function, so whatever hides an opening
    from the deck (closed, past, inactive cause, a cause that is "not for me", past the
    volunteer's horizon, a dealbreaker: out of reach of every place, ...) also stops a like
    sent by id. today: only shifts starting in the next TODAY_HOURS, whatever the
    volunteer's times. An opening with an open urgent call comes as a copy starting at
    the call's time, and a weekly one whose start passed as a copy at its next_start, so
    every check and the card use that time. calls: _open_calls(),
    read here when not given. The place is the one quickest to reach the opening from; it and km
    are None for a remote opening or when the volunteer has no place. p: _deck_prefs(),
    read here when not given.
    """
    labels = {c.slug: c.label for c in _db.causes() if c.active}
    seen = {
        s.opening_id for s in _db.swipes(where="volunteer_id = ?", where_args=[uid])
    }
    if not saved_too:
        seen |= _waits(uid)
    p = p or _deck_prefs(_db.profiles[uid])
    only = p["dealbreakers"]
    places = p["places"]
    if "distance" not in only:  # rank by distance, but show every place's reach
        places = [{**pl, "reach_km": None} for pl in places]
    start = datetime.now(LA)
    days = TODAY_HOURS / 24 if today else p["horizon_days"]
    until = (start + timedelta(days=days)).strftime(_LOCAL_FORMAT) if days else None
    # Only verified, active orgs the volunteer has not blocked. An org that blocked the
    # volunteer stays visible: hiding it would tell them.
    shown = {
        r["id"]
        for r in _db.db.query(
            "SELECT id FROM org WHERE verified_at IS NOT NULL AND deactivated_at IS NULL "
            "AND id NOT IN (SELECT blocked_org_id FROM block "
            "WHERE blocker_id = ? AND blocked_user_id IS NULL)",
            [uid],
        )
    }
    calls = _open_calls() if calls is None else calls
    confirming = _confirming_orgs()
    program = p.get("program") and _program_orgs(p["program"])
    held_full = _held_full_openings()
    teen = teen_of(uid)
    ages = _opening_ages() if teen else {}
    out = []
    now = _local_now()
    # a weekly opening whose start passed comes too: as a copy at its next start
    for o in _db.openings(
        where="status = ? AND (starts_at >= ? OR recurrence = 'weekly')",
        where_args=["open", now],
    ) + [
        _db.openings[i]
        for i in calls
        if _db.openings[i].starts_at < now and _db.openings[i].recurrence != "weekly"
    ]:
        if o.id in calls or o.starts_at < now:
            o = copy.copy(o)
            o.starts_at = (
                calls[o.id].starts_at
                if o.id in calls
                else next_start(o.starts_at, o.recurrence)
            )
        if o.org_id not in shown or (until and o.starts_at > until):
            continue
        # a student: only what welcomes their age, and never a last-minute call
        if teen and (o.id in calls or ages.get(o.id, ADULT) > _youngest(teen)):
            continue
        slugs = json.loads(o.causes or "[]")
        cause_labels = [labels[s] for s in slugs if s in labels]
        if not cause_labels or o.id in seen or o.id in held_full:
            continue
        # a "not for me" of a cause that is inactive now waits for it to come back
        if not _match.causes_allowed(p["causes"], [s for s in slugs if s in labels]):
            continue
        if "causes" in only and not any(
            p["causes"].get(s) in (_prefs.LOVE, _prefs.OPEN)
            for s in slugs
            if s in labels
        ):
            continue  # only loved and open causes
        if o.orientation_required == "separate" and not p["orientation_ok"]:
            continue
        if "when" in only and not today and not _when_ok(p, o):
            continue
        if "work" in only and not _match.work_allowed(p["work"], _work_of(o)):
            continue
        if p["verified_hours"] == "only" and o.org_id not in confirming:
            continue
        if p.get("program") and o.org_id not in program:
            continue
        near = None
        if not o.remote:
            if None in (o.lat, o.lon):
                continue  # an in-person opening with no place cannot be ranked or gated
            if places:
                near = _match.best_place(places, o.lat, o.lon)
                if near is None:
                    continue  # out of reach of every place
        out.append((o, cause_labels, near and near[1], near))
    return out


def _held_full_openings():
    """The ids of the open openings whose spots are all taken by cleared plus held
    matches (_filling holds=True): a like could not be accepted, so the
    deck leaves them out, as a filled opening. Their reported fill status is unchanged."""
    skip, args = _filling(holds=True)
    return {
        r["id"]
        for r in _db.db.query(
            "SELECT o.id AS id FROM opening o WHERE o.status = 'open' "
            "AND (SELECT count(*) FROM match WHERE opening_id = o.id "
            f"AND status = 'accepted'{skip}) >= o.slots",
            args,
        )
    }


def _confirming_orgs():
    """The ids of the orgs that say they can confirm volunteer hours."""
    return {g.id for g in _db.orgs(where="confirms_hours = 1")}


def _program_orgs(program):
    """The ids of the orgs that say their hours can be used for this program
    (choices.PROGRAMS): the ones whose cards name it."""
    if program not in dict(PROGRAMS):
        raise ValueError("no such program")
    return {g.id for g in _db.orgs(where=f"confirms_hours = 1 AND {program}_hours = 1")}


def hours_need_empties_deck(uid, relax):
    """True when "I need proof of my volunteer hours" is what leaves the deck empty: it is on
    and the relaxation that brings cards back is the hours one (relax: relaxations(), so a
    horizon or other filter that is the cause shows its own copy). With no relaxation that
    helps, it is the hours need unless the volunteer has already swiped a nonprofit that
    confirms hours, when they have simply seen everything."""
    if _prefs.verified_hours(_db.profiles[uid]) != "only":
        return False
    if relax:
        return relax["key"] == "only_verified"
    return not list(
        _db.db.query(
            "SELECT 1 FROM swipe s JOIN opening o ON o.id = s.opening_id "
            "JOIN org g ON g.id = o.org_id "
            "WHERE s.volunteer_id = ? AND g.confirms_hours = 1 LIMIT 1",
            [uid],
        )
    )


def _when_ok(p, o):
    """The "when" dealbreaker: free then (or a flexible opening), and the commitment fits."""
    free = _match.availability_overlap(
        p["availability"], o.starts_at, o.recurrence, p["free_dates"]
    )
    return free > 0 and _match.commitment_fits(p["commitment"], o.recurrence)


def record_empty_deck(uid, today=False):
    """Log an empty deck, once per volunteer and mode per hour: refreshing doesn't
    inflate it, and the "Free in the next 48h" split stays whole."""
    hour_ago = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds")
    if not _db.deck_empties.count_where(
        "volunteer_id = ? AND coalesce(today, 0) = ? AND at > ?",
        [uid, int(bool(today)), hour_ago],
    ):
        _db.deck_empties.insert(_db.DeckEmpty(volunteer_id=uid, today=today, at=_now()))


def add_daily_counts(counts):
    """Add {(day, name): n} to the anonymous daily totals (app/counts.py)."""
    with _db.db.conn:
        for (day, name), n in counts.items():
            _db.db.execute(
                "INSERT INTO daily_count (day, name, n) VALUES (?, ?, ?) "
                "ON CONFLICT (day, name) DO UPDATE SET n = n + excluded.n",
                [day, name, n],
            )


def daily_count_rows():
    """Every (day, name, n), oldest first."""
    rows = _db.db.q("SELECT day, name, n FROM daily_count ORDER BY day, name")
    return [(r["day"], r["name"], r["n"]) for r in rows]


TIERS = [m for m, _ in MAX_MINUTES if m]  # 15, 30, 45, 60; then any distance


def _wider(place):
    """The travel times past this place's reach, shortest first, in minutes (0: any)."""
    if place["reach_km"] is None:
        return []
    return [
        m for m in TIERS if _match.reach_km(place["mode"], m) > place["reach_km"]
    ] + [0]


def _relaxed(p, key):
    """A copy of _deck_prefs() with one preference loosened (keys: _relaxation_labels)."""
    q = {**p, "dealbreakers": [d for d in p["dealbreakers"] if f"only_{d}" != key]}
    if key == "horizon":
        q["horizon_days"] = 0
    elif key == "only_verified":
        q["verified_hours"] = ""
    elif key.startswith("widen:"):
        i, to = _widening(key)
        q["places"] = [
            _with_minutes(pl, to) if j == i else pl for j, pl in enumerate(p["places"])
        ]
    return q


def _relaxation_labels(p):
    """{key: label} of the changes that could add cards. widen:<place>:<minutes> for each
    wider travel time of each place, then the horizon and the dealbreakers."""
    out = {}
    if "distance" in p["dealbreakers"]:
        for i, pl in enumerate(p["places"]):
            who = f" {pl['label']}" if len(p["places"]) > 1 else ""
            for to in _wider(pl):
                reach = f"{to} min" if to else "any distance"
                out[f"widen:{i}:{to}"] = f"Widen{who} to {reach}"
    if p["horizon_days"]:
        out["horizon"] = "Look further ahead"
    if p["verified_hours"] == "only":
        out["only_verified"] = "Also show nonprofits that can't confirm hours"
    names = {
        "causes": "Show every cause you haven't ruled out",
        "when": "Show any time",
        "work": "Show any kind of work",
    }
    for d, label in names.items():
        if d in p["dealbreakers"]:
            out[f"only_{d}"] = label
    return out


def relaxations(uid, today=False, view=None):
    """{"key", "label", "more"}: the one change that adds the most cards to the deck as
    shown (the saved preferences under the filter sheet's view), or None. With a view on,
    "Clear filters" comes first; a saved change is offered only when it adds cards even
    under the view, so taking it never changes a preference for nothing. For a place,
    only its shortest wider travel time that adds any is offered."""
    p = _deck_prefs(_db.profiles[uid])
    base = len(_deck_openings(uid, today, _viewed(p, view)))
    options = [("clear_view", "Clear filters", p)] if view else []
    options += [
        (key, label, _viewed(_relaxed(p, key), view))
        for key, label in _relaxation_labels(p).items()
    ]
    best, widened = None, set()
    for key, label, q in options:
        place = key.split(":")[1] if key.startswith("widen:") else None
        if place in widened:
            continue
        more = len(_deck_openings(uid, today, q)) - base
        if more > 0 and place is not None:
            widened.add(place)
        if more > 0 and (best is None or more > best["more"]):
            best = {"key": key, "label": label, "more": more}
    return best


def _saved_places(uid):
    """The volunteer's places as rows, saving the sign-up Home first when there are none."""
    me = _db.profiles[uid]
    places = _places(me)
    if places and places[0]["id"] is None:
        home = places[0]
        _db.places.insert(
            _db.Place(
                user_id=uid,
                label=home["label"],
                lat=home["lat"],
                lon=home["lon"],
                area=home["area"],
                mode=home["mode"],
                # the sign-up travel time, or the shortest that reaches as far
                max_minutes=home["max_minutes"]
                or next(
                    (
                        m
                        for m in TIERS
                        if home["reach_km"] is not None
                        and _match.reach_km(home["mode"], m) >= home["reach_km"]
                    ),
                    0,
                ),
            )
        )
    return _db.places(where="user_id = ?", where_args=[uid], order_by="id")


def apply_relaxation(uid, key):
    """Loosen one preference, as relaxations() offered it. ValueError for an unknown key."""
    me = _db.profiles[uid]
    p = _deck_prefs(me)
    if key not in _relaxation_labels(p):
        raise ValueError("not a relaxation on offer")
    with _db.db.conn:
        if key.startswith("widen:"):
            i, to = _widening(key)
            _db.places.update(id=_saved_places(uid)[i].id, max_minutes=to)
        elif key == "horizon":
            _db.profiles.update(id=uid, horizon_days=0)
        elif key == "only_verified":
            _db.profiles.update(id=uid, verified_hours=None)
        else:
            _db.profiles.update(
                id=uid, dealbreakers=json.dumps(_relaxed(p, key)["dealbreakers"])
            )


def _viewed(p, view):
    """_deck_prefs() under the deck's filter sheet, until the volunteer clears it (it lives
    in the session; the saved preferences never change). view: {"max_minutes", "hidden",
    "this_week", "program"}, each only when it differs from the saved value, or None.

    max_minutes sets the main place's travel time (only while distance is "Only show"; it
    may widen as well as narrow), hidden causes are hidden like "not for me", and
    this_week caps the horizon at 7 days. program (choices.PROGRAMS) keeps the nonprofits
    that name it; it is never saved or logged, since it says what benefit someone gets.
    Nothing else can be loosened."""
    if not view:
        return p
    q = {**p, "causes": dict(p["causes"])}
    for slug in view.get("hidden", []):
        q["causes"][slug] = _prefs.NO
    if view.get("this_week") and not 0 < p["horizon_days"] <= 7:
        q["horizon_days"] = 7
    if view.get("program"):
        q["program"] = view["program"]
    minutes = view.get("max_minutes")
    if minutes is not None and p["places"] and "distance" in p["dealbreakers"]:
        q["places"] = [_with_minutes(p["places"][0], minutes), *p["places"][1:]]
    return q


def _org_reply_rates():
    """{org_id: reply rate} for every org with eligible matches, in one query.

    Eligible: decided, pending after 48 h, or withdrawn after 48 h without a decision
    (counted as not answered in time). Withdrawn within 48 h does not count. Matches of
    deleted volunteers do not count: the org's inbox hides them.
    """
    rows = _db.db.query(
        "SELECT o.org_id AS org_id, "
        "total(m.decided_at IS NOT NULL AND "
        "julianday(m.decided_at) - julianday(m.created_at) <= 2.0) AS fast, "
        "count(*) AS eligible "
        "FROM match m JOIN opening o ON o.id = m.opening_id "
        "JOIN profile p ON p.id = m.volunteer_id "
        "WHERE p.deleted_at IS NULL AND coalesce(m.org_blind, 0) = 0 AND ("
        "m.status IN ('accepted', 'declined') "
        "OR (m.status = 'pending' AND julianday('now') - julianday(m.created_at) > 2.0) "
        "OR (m.status = 'withdrawn' AND (m.decided_at IS NOT NULL "
        "OR julianday(m.withdrawn_at) - julianday(m.created_at) > 2.0))) "
        "GROUP BY o.org_id"
    )
    return {r["org_id"]: _match.reply_rate(r["fast"], r["eligible"]) for r in rows}


KM_PER_MILE = 1.609344


def _distance_label(km):
    """Whole miles for a volunteer to read; the matching works in km."""
    if km is None:
        return None
    miles = km / KM_PER_MILE
    return "< 1 mi" if miles < 1 else f"{round(miles)} mi"


def _work_of(o):
    return {
        "setting": o.setting,
        "effort": o.effort,
        "group_size": o.group_size,
        "first_timer_ok": bool(o.first_timer_ok),
    }


SURPRISE_EVERY = 8  # "Surprise me": about one card in this many is from outside love


def _travel(near):
    """ "25 min by car from Home": the travel estimate to the nearest place."""
    return f"{near[2]} min {TRAVEL_PHRASE[near[0]['mode']]} from {near[0]['label']}"


def _travel_short(near):
    """ "7 min by car": the card's place line, without the place it is from."""
    return f"{near[2]} min {TRAVEL_PHRASE[near[0]['mode']]}"


def _week(starts_at):
    """The Monday (ISO date) of the Los Angeles week, Monday to Sunday, a local start is in."""
    d = date.fromisoformat(starts_at[:10])
    return (d - timedelta(days=d.weekday())).isoformat()


def _full_weeks(me):
    """The weeks (_week) in which the volunteer already has as many shifts booked (not
    cancelled) as their weekly limit; none without a limit."""
    limit = _prefs.weekly_limit(me)
    if not limit:
        return set()
    booked = {}
    for r in _db.db.query(
        "SELECT h.starts_at FROM shift h JOIN match m ON m.id = h.match_id "
        "WHERE m.volunteer_id = ? AND h.status != 'cancelled' AND h.starts_at >= ?",
        [me.id, _week(_local_now())],
    ):
        week = _week(r["starts_at"])
        booked[week] = booked.get(week, 0) + 1
    return {w for w, n in booked.items() if n >= limit}


WEEK_FULL = {"text": "Your week is full", "slug": None}


def _confirms_hours(org):
    """The chip of an org that confirms hours, naming the programs it says they can be used
    for: every volunteer sees the same one. [] for an org that doesn't confirm any."""
    if not (org and org.confirms_hours):
        return []
    named = [name for slug, name in PROGRAMS if getattr(org, f"{slug}_hours")]
    programs = f" ({', '.join(named)})" if named else ""
    return [{"text": f"Confirms your hours{programs}", "slug": None}]


def deck(uid, limit=20, today=False, view=None, first=None):
    """deck_and_count()'s cards."""
    return deck_and_count(uid, limit, today, view, first)[0]


def deck_and_count(uid, limit=20, today=False, view=None, first=None, shared=False):
    """Cards for open openings with an active cause, best fit first. today ("Free in the next
    48h"): only shifts starting in the next TODAY_HOURS, soonest first, then nearest.

    With "Surprise me", every SURPRISE_EVERY-th card the volunteer meets (counted by their
    swipes) is the best one with no loved cause. Each card carries 1 to 4 why-chips, the
    distance rounded to whole miles and the travel estimate, never coordinates. Returns
    (cards, how many the deck holds in all). view: the filter sheet's (see _viewed).
    first: an opening id to put on top when the deck holds it (an urgent call's link).
    shared: they opened first's public link, so their preferences don't hide it; its card
    then says so ("chosen", for swipe_created).
    """
    me = _db.profiles[uid]
    p = _viewed(_deck_prefs(me), view)
    active = {c.slug for c in _db.causes() if c.active}
    rated = {s: v for s, v in p["causes"].items() if s in active}
    loved = {s for s, v in rated.items() if v == _prefs.LOVE}
    skills = _skills(me)
    spoken = _prefs.languages(me)
    orgs = {g.id: g for g in _db.orgs()}
    rates = _org_reply_rates()
    ranked = []
    booked = [  # read once: a card within CLASH_HOURS of one of these clashes
        (datetime.fromisoformat(sh["starts_at"]), sh["org"])
        for sh in my_shifts(uid)["upcoming"]
    ]
    calls = _open_calls()
    full = _full_weeks(me)
    books = not teen_of(uid) and _shifts_ahead(uid) < MAX_AUTO_BOOKED
    drawn = _deck_openings(uid, today, p, calls)
    chosen = None
    if shared and first not in {o.id for o, *_ in drawn}:
        wide = {**_open_prefs(p["places"]), "dealbreakers": []}
        found = [
            r for r in _deck_openings(uid, p=wide, calls=calls) if r[0].id == first
        ]
        drawn, chosen = drawn + found, first
    for o, cause_labels, km, near in drawn:
        slugs = [s for s in json.loads(o.causes or "[]") if s in active]
        fit = _fit(p, rated, skills, spoken, o, slugs, near, rates)
        if today:  # ignores fit: the soonest, then the nearest; remote after in-person
            key = (o.starts_at, km if km is not None else float("inf"), o.id)
        else:
            key = (-round(fit, 6), o.starts_at, o.id)
        # a week already full last, then urgent calls first
        ranked.append(
            (_week(o.starts_at) in full, o.id not in calls, *key)
            + (o, cause_labels, slugs, near)
        )
    ranked.sort(key=lambda r: r[:5])
    pool = [r[5:] for r in ranked]
    pool.sort(key=lambda r: r[0].id != first)  # stable: the rest keep their order
    seen = _db.swipes.count_where("volunteer_id = ?", [uid])
    surprise = bool(me.surprise) and bool(loved) and not today
    cards = []
    while pool and len(cards) < limit:
        pick, odd = 0, False
        if (
            surprise
            and pool[0][0].id not in calls
            and (seen + len(cards)) % SURPRISE_EVERY == SURPRISE_EVERY - 1
        ):
            outside = [i for i, r in enumerate(pool) if not loved & set(r[2])]
            if outside:
                pick, odd = outside[0], True
        o, cause_labels, slugs, near = pool.pop(pick)
        call = calls.get(o.id)
        # an urgent card says more up top: fewer reasons, so it still fits
        cap = URGENT_WHY if o.id in calls else MAX_WHY
        week_full = _week(o.starts_at) in full
        why, clash = _why(p, rated, spoken, o, cause_labels, slugs, near, odd, booked)
        # the clash and a full week go after the cut: on an urgent card one Like books it
        # (the "confirms your hours" chip is the one that gives way when they don't all fit)
        extra = clash + _confirms_hours(orgs.get(o.org_id))
        extra = extra[: max(len(clash), cap - week_full)]
        why = (
            why[: max(0, cap - week_full - len(extra))]
            + extra
            + [WEEK_FULL] * week_full
        )
        org = orgs.get(o.org_id)
        cards.append(
            {
                "id": o.id,
                "title": o.title,
                "org": org.name if org else "",
                "causes": cause_labels,
                # the same active causes as slugs, in the same order (art and chips)
                "slugs": slugs,
                "starts_at": o.starts_at,
                "duration_minutes": o.duration_minutes,
                "neighborhood": o.neighborhood,
                "slots": o.slots,
                "remote": bool(o.remote),
                "distance": _distance_label(near and near[1]),
                "travel": near and _travel(near),
                "travel_short": near and _travel_short(near),
                # what the volunteer will do (the card's sheet)
                "about": o.about,
                "notes": o.notes,
                "orientation": o.orientation_required,
                # the nonprofit's own screening (its kind, for the sheet), else None
                "screening": (o.screening_kind or "other")
                if o.screening_required
                else None,
                "surprise": odd,
                "why": why,
                # the card's picture: the opening's photo, else the org's; its logo
                # as a badge
                "photo": o.photo_key or (org and org.photo_key),
                "logo": org and org.logo_key,
                "event_url": o.event_url,
                "urgent": call
                and urgent_label(call.starts_at, call.needed - _urgent_found(call.id)),
                "call_id": call and call.id,
                "chosen": o.id == chosen,
                # what a like means on an auto-accepting call
                "booked": call
                and call.auto_accept
                and f"Booked at once for {urgent_when(call.starts_at)}; "
                "they then see your full name."
                or not call
                and books
                and _books_itself(o)
                and BOOKS_ITSELF,
            }
        )
    return cards, len(ranked)


# what a like means on an opening that books by itself
# (not a certainty: a spot may go first, and a volunteer the org blocked must not be able
# to tell from a like that waits)
BOOKS_ITSELF = "Booked at once, while spots last. They then see your full name."


def meant_to_book(m, books):
    """Whether the card a like was sent from said it books at once. books: as
    swipe_created takes it."""
    return books or bool(
        m.urgent_call_id and _db.urgent_calls[m.urgent_call_id].auto_accept
    )


def _open_prefs(places=()):
    """_deck_prefs() of someone we know nothing about but perhaps a place: every active
    cause, any time, and only the distance filters."""
    return {
        "causes": {c.slug: _prefs.OPEN for c in _db.causes() if c.active},
        "places": list(places),
        "horizon_days": 0,
        "dealbreakers": ["distance"],
        "verified_hours": "",
        "availability": [],
        "free_dates": [],
        "commitment": "either",
        "work": {},
        "orientation_ok": True,
    }


BROWSE_LIMIT = 40  # cards on the public list


def browse(lat, lon, minutes=None, students=False, only=None, program=None):
    """(cards, how many in all) of what anyone may see without an account, for a visitor at
    this point: last-minute calls first, then the soonest. The deck's own rules decide what
    is on it (_deck_openings, with nobody's profile). Never the meeting place, a photo
    (those need a sign-in), coordinates, or how many volunteers liked or joined.
    minutes: by car, None for any distance. students: only what welcomes under-18s.
    only: just this opening. program: only nonprofits that name it (choices.PROGRAMS)."""
    place = _with_minutes(
        {"id": None, "label": "you", "lat": lat, "lon": lon, "area": "", "mode": "car"},
        minutes or 0,
    )
    calls, ages = _open_calls(), _opening_ages()
    orgs = {g.id: g for g in _db.orgs()}
    drawn = [
        r
        for r in _deck_openings(
            None, p={**_open_prefs([place]), "program": program}, calls=calls
        )
        if (only is None or r[0].id == only)
        and not (students and (r[0].id in calls or ages.get(r[0].id, ADULT) >= ADULT))
    ]
    drawn.sort(key=lambda r: (r[0].id not in calls, r[0].starts_at, r[0].id))
    active = {c.slug for c in _db.causes() if c.active}
    cards = []
    for o, labels, _km, near in drawn[:BROWSE_LIMIT]:
        call, org = calls.get(o.id), orgs[o.org_id]
        slugs = [s for s in json.loads(o.causes or "[]") if s in active]
        cards.append(
            {
                "id": o.id,
                "title": o.title,
                "org": org.name,
                "slugs": slugs,
                "starts_at": o.starts_at,
                "duration_minutes": o.duration_minutes,
                "neighborhood": o.neighborhood,
                "slots": o.slots,
                "remote": bool(o.remote),
                "distance": _distance_label(near and near[1]),
                "travel_short": near and _travel_short(near),
                "minutes": near and near[2],
                # not the notes: they were written for the signed-in, and an older one may
                # hold an address
                "about": o.about,
                "orientation": o.orientation_required,
                "screening": (o.screening_kind or "other")
                if o.screening_required
                else None,
                "why": [
                    {"text": label, "slug": slug}
                    for label, slug in zip(labels, slugs, strict=True)
                ]
                + _confirms_hours(org),
                "event_url": o.event_url,
                "min_age": ages.get(o.id, ADULT),
                "urgent": call
                and urgent_label(call.starts_at, call.needed - _urgent_found(call.id)),
                "call_id": call and call.id,
                "booked": BOOKS_ITSELF
                if (call.auto_accept if call else _books_itself(o))
                else None,
            }
        )
    return cards, len(drawn)


def open_to_age(opening_id, age_group):
    """Whether someone of this age (choices.AGES) may like the opening."""
    return age_group == "adult" or min_age(opening_id) <= next(
        (n for k, _, n in AGE_GROUPS if k == age_group), 0
    )


def _skills(me):
    """A volunteer's skills as ranking reads them: one who speaks a language besides
    English has the "language" skill an opening can ask for."""
    skills = set(json.loads(me.skills or "[]"))
    return sorted(skills | {"language"} if _prefs.languages(me) else skills)


def _fit(p, rated, skills, spoken, o, slugs, near, rates):
    """match.score of an opening for a volunteer: the deck's order, and who an urgent call
    notifies first."""
    when = _match.availability_overlap(
        p["availability"], o.starts_at, o.recurrence, p["free_dates"]
    )
    if not _match.commitment_fits(p["commitment"], o.recurrence):
        when /= 2
    km = near and near[1]
    fit = _match.score(
        causes=(rated, set(slugs)),
        skills=(skills, json.loads(o.skills or "[]")),
        distance=_match.distance_score(km, near and near[0]["scale_km"], o.remote),
        availability=when,
        reply=rates.get(o.org_id, 0.5),
        work=_match.work_fit(p["work"], _work_of(o)),
        language=_match.language_fit(spoken, json.loads(o.languages or "[]")),
    )
    return fit


MAX_WHY = 4
URGENT_WHY = 2  # an urgent card's reasons: its badge and "booked" line come first
WORK_WORDS = {
    ("setting", "indoor"): "Indoors",
    ("setting", "outdoor"): "Outdoors",
    ("effort", "light"): "Light work",
    ("effort", "moderate"): "Moderate work",
    ("effort", "active"): "Active work",
    ("group_size", "solo"): "On your own",
    ("group_size", "small"): "Small group",
    ("group_size", "big"): "Big group",
}


# Openings have no end time yet: two starts less than this apart clash (a 3 h shift
# plus a 1 h buffer).
CLASH_HOURS = 4


def _why(p, rated, spoken, o, cause_labels, slugs, near, surprise, booked=()):
    """(1 to 4 reasons a card is shown, most telling first: [{"text", "slug"}], slug set on
    a cause chip (drawn in its color); its causes always come first, so there is at least
    one. Then the clash chip in a list, [] when no booked shift is within CLASH_HOURS:
    the caller keeps it past any cut.)
    """
    order = {_prefs.LOVE: 0, _prefs.OPEN: 1}
    why = [
        {
            "text": ("♥ " if rated.get(s) == _prefs.LOVE else "") + label,
            "slug": s,
        }
        for s, label in sorted(
            zip(slugs, cause_labels), key=lambda sl: order.get(rated.get(sl[0]), 2)
        )
    ][:2]
    more = []
    start = datetime.fromisoformat(o.starts_at)
    clash = next(
        (org for at, org in booked if abs(start - at) < timedelta(hours=CLASH_HOURS)),
        None,
    )
    if surprise:
        more.append("Surprise pick")
    if o.remote and not near:
        more.append("Remote")
    if o.starts_at[:10] in p["free_dates"]:
        more.append("You're free that day")
    elif _match.availability_slot(o.starts_at) in _match.day_slots(p["availability"]):
        day, part = _match.availability_slot(o.starts_at).split("_")
        more.append(f"You're free {day.title()} {part}s")
    wanted = p["work"]["first_timer"]
    if o.first_timer_ok and wanted:
        more.append("First-timer friendly")
    for k in _match.work_matches(p["work"], _work_of(o)):
        more.append(WORK_WORDS[(k, getattr(o, k))])
    helps = _match.languages_shared(spoken, json.loads(o.languages or "[]"))
    if helps:
        more.append(f"{LANGUAGE_NAMES[min(helps)]} helps")
    if o.first_timer_ok and not wanted:  # a fact about it, after what matches
        more.append("First-timer friendly")
    chip = [{"text": f"You're booked at {clash} then", "slug": None}] if clash else []
    return (
        why + [{"text": t, "slug": None} for t in more][: MAX_WHY - len(why)],
        chip,
    )


# A decided match the volunteer has not seen: a nonprofit accepted or declined it after
# they last opened Matches. Timestamps have one-second resolution, so a decision in the
# very second of that look is missed: accepted.
# A decline still inside its undo window (Match.undo_until) is not news yet, and counts
# from the end of the window, so a look at Matches meanwhile doesn't swallow it.
_NEWS = (
    "volunteer_id = ? AND status IN ('accepted', 'declined') "
    "AND coalesce(undo_until, decided_at) > ? AND coalesce(undo_until, '') <= ?"
)


def match_news_count(uid):
    """The number on the Matches tab: matches a nonprofit accepted or declined since the
    volunteer last opened Matches (never opened: all of them). Their own pending likes
    don't count."""
    seen = _db.profiles[uid].matches_seen_at or ""
    return _db.matches.count_where(_NEWS, [uid, seen, _now()])


def match_news_ids(uid):
    """The ids match_news_count counts: what the Matches page marks as new."""
    seen = _db.profiles[uid].matches_seen_at or ""
    return {m.id for m in _db.matches(where=_NEWS, where_args=[uid, seen, _now()])}


def saw_matches(uid):
    """They opened Matches: the count goes until a nonprofit decides another."""
    _db.profiles.update(id=uid, matches_seen_at=_now())


def new_matches(uid):
    """[{"id", "org", "title", "logo", "photo", "slug", "decided_at"}] of the matches
    accepted since the volunteer last saw a match sheet (never: since their last look at
    Matches), oldest first: the demo's auto-accepts and a coordinator's alike."""
    p = _db.profiles[uid]
    seen = p.match_moment_seen_at or p.matches_seen_at or ""
    out = []
    for m in _db.matches(
        where="volunteer_id = ? AND status = 'accepted' AND decided_at > ?",
        where_args=[uid, seen],
        order_by="decided_at, id",
    ):
        o = _db.openings[m.opening_id]
        org = _db.orgs[o.org_id]
        out.append(
            {
                "id": m.id,
                "org": org.name,
                "title": o.title,
                "decided_at": m.decided_at,
                **_face(org, o),
            }
        )
    return out


def saw_new_matches(uid, rows):
    """Claim new_matches' rows for the sheet that is about to show them: True when this
    call moved the volunteer's watermark, False when another request (a poll and a swipe
    run at once, or a second tab) got there first. One statement decides, so only one
    of them draws the sheet."""
    if not rows:
        return False
    mark = max(r["decided_at"] for r in rows)
    _db.db.execute(
        "UPDATE profile SET match_moment_seen_at = ? WHERE id = ? "
        "AND coalesce(match_moment_seen_at, matches_seen_at, '') < ?",
        [mark, uid, mark],
    )
    return _db.db.conn.changes() == 1


def org_name_of(opening_id):
    return _db.orgs[_db.openings[opening_id].org_id].name


def liked_org(uid, opening_id):
    """The org's name when this volunteer liked the opening (a match of theirs is on it,
    blind or not: a block never shows), else None: /deck?like= names it without
    trusting the id it was given."""
    m = _match_for(uid, opening_id) if _is_id(opening_id) else None
    return org_name_of(opening_id) if m else None


def _filling(match="match", holds=False):
    """(SQL, args) for an `AND ...` that keeps the accepted matches that fill an opening
    (and its urgent call): all of them, except one whose screening is still pending
    (decide): it holds no shift, so it fills nothing until confirm_screening books one.
    holds=True counts those too, for the counts that guard a spot rather than report a
    fill: decide refuses a like once cleared plus held matches take every spot, and
    update_opening keeps the spots at least that many, so every held volunteer has a
    spot waiting and the confirmation never finds the opening full. In a demo a copy's
    don't count either, so visitors keep finding the same openings open. match: the
    alias of the match table. Every such count goes through it, so they cannot drift
    apart. _deck_openings also hides an opening whose spots are all taken by cleared and
    held matches together (_held_full_openings), as if it were filled; its status here
    stays open."""
    held = "" if holds else f" AND coalesce({match}.screening_status, '') != 'pending'"
    if not demo_matches():
        return held, []
    return (
        held
        + f" AND {match}.volunteer_id NOT IN (SELECT id FROM profile WHERE phone LIKE ?)",
        [DEMO_PHONE_PREFIX + "%"],
    )


def _accepted(opening_id, holds=False):
    skip, args = _filling(holds=holds)
    return _db.matches.count_where(
        f"opening_id = ? AND status = 'accepted'{skip}", [opening_id, *args]
    )


def _sync_fill(opening_id):
    """open <-> filled from accepted count vs slots; a closed opening stays closed."""
    skip, args = _filling()
    _db.db.execute(
        "UPDATE opening SET status = CASE WHEN "
        f"(SELECT count(*) FROM match WHERE opening_id = ? AND status = 'accepted'{skip}) "
        ">= slots THEN 'filled' ELSE 'open' END "
        "WHERE id = ? AND status IN ('open', 'filled')",
        [opening_id, *args, opening_id],
    )


def _match_for(uid, opening_id):
    found = _db.matches(
        where="volunteer_id = ? AND opening_id = ?", where_args=[uid, opening_id]
    )
    return found[0] if found else None


def _swipe(
    uid,
    opening_id,
    liked,
    today=False,
    view=None,
    call_id=None,
    chosen=False,
    books=False,
):
    """Record a swipe; a like makes a pending match. (match, created), match None for a pass.

    Repeating a swipe changes nothing. LookupError when the volunteer could not see
    the opening in their deck (closed, inactive cause, unknown id): the deck they swiped
    in (today, view), or their saved deck, since a card drawn under one may be swiped
    after the other changed.

    call_id: the urgent call the card showed. A like counts toward the opening's open
    call only when it is that call (and an auto-accepting call takes it while it has
    places); a like on a card drawn before the call was posted raises CallPosted and
    records nothing, so the volunteer sees the call's card before saying yes to its time.
    A like on the call just after it filled still counts toward it (for its time),
    pending for the org.

    chosen: they picked this opening from the public list (browse), so their preferences
    don't hide it; whatever else would still does (closed, full, a block, a student's age).
    books: the card said a like books it (BOOKS_ITSELF). Without that, on a card drawn
    before the nonprofit turned it on or while a last-minute call was up, it never does.
    """
    if not _is_id(opening_id):
        raise LookupError("no such opening")
    with _db.db.conn:
        if chosen:  # an earlier pass gives way to asking for it by name
            _db.swipes.delete_where(
                "volunteer_id = ? AND opening_id = ? AND NOT liked", [uid, opening_id]
            )
        if _db.swipes(
            where="volunteer_id = ? AND opening_id = ?", where_args=[uid, opening_id]
        ):
            return _match_for(uid, opening_id), False
        if liked and opening_id in _waits(uid):
            raise NeedsParent("saved until a parent or guardian agrees")
        p = _open_prefs() if chosen else _deck_prefs(_db.profiles[uid])
        drawn = _deck_openings(uid, today, _viewed(p, view))  # the deck it was shown in
        if opening_id not in {o.id for o, *_ in drawn} and (
            not (today or view)
            or opening_id not in {o.id for o, *_ in _deck_openings(uid, False, p)}
        ):
            raise LookupError("no such opening")
        if liked and not may_like(uid):
            raise NeedsParent("a parent or guardian hasn't agreed")
        if teen_of(uid):
            call_id = None  # never booked at a last-minute call's time
        live = _open_calls().get(opening_id)
        if liked and live and call_id != live.id:
            raise CallPosted(live)
        _db.swipes.insert(
            _db.Swipe(
                volunteer_id=uid,
                opening_id=opening_id,
                liked=bool(liked),
                created_at=_now(),
            )
        )
        if not liked:
            return None, False
        call = (
            [live]
            if live
            else (
                _db.urgent_calls(
                    where="id = ? AND opening_id = ? AND status = 'filled' "
                    "AND starts_at > ?",
                    where_args=[call_id, opening_id, _local_now()],
                )
                if _is_id(call_id)
                else []
            )
        )
        m = _db.matches.insert(
            _db.Match(
                opening_id=opening_id,
                volunteer_id=uid,
                status="pending",
                created_at=_now(),
                # a blocked volunteer's like looks normal to them and never reaches the org;
                # in a demo, neither does a real tester's at a demo org (anyone can be its
                # coordinator)
                org_blind=_org_blocked_volunteer(uid, _db.openings[opening_id].org_id)
                or _hidden_in_demo(uid, _db.openings[opening_id].org_id),
                urgent_call_id=call[0].id if call else None,
            )
        )
        if call and call[0].auto_accept and not m.org_blind:
            _auto_accept(m, call[0])
        elif books and not call and not m.org_blind:
            _auto_book(m, _db.openings[opening_id])
        return _db.matches[m.id], True


MAX_AUTO_BOOKED = 5  # shifts ahead: past these, a nonprofit answers the like itself


def _books_itself(o):
    """Whether a like on this opening books its shift at once: the nonprofit said so, and it
    neither needs their screening nor welcomes students, who both need their yes."""
    return bool(o.auto_book) and not o.screening_required and min_age(o.id) >= ADULT


def _shifts_ahead(uid):
    return _db.db.q(
        "SELECT count(*) AS n FROM shift h JOIN match m ON m.id = h.match_id "
        "WHERE m.volunteer_id = ? AND h.status = 'scheduled' AND h.starts_at > ?",
        [uid, _local_now()],
    )[0]["n"]


def _auto_book(m, o):
    """Accept a like on an opening that books by itself, while it has spots left, and book
    its shift as decide does. One statement decides, so concurrent likes never take more
    than the spots. Otherwise the like stays pending for the org."""
    if (
        not _books_itself(o)
        or teen_of(m.volunteer_id)
        or _shifts_ahead(m.volunteer_id) >= MAX_AUTO_BOOKED
    ):
        return
    held, args = _filling(holds=True)
    _db.db.execute(
        "UPDATE match SET status = 'accepted', decided_at = ? "
        "WHERE id = ? AND status = 'pending' "
        "AND (SELECT status FROM opening WHERE id = ?) = 'open' "
        f"AND (SELECT count(*) FROM match WHERE opening_id = ? AND status = 'accepted'{held}) "
        "< (SELECT slots FROM opening WHERE id = ?)",
        [_now(), m.id, o.id, o.id, *args, o.id],
    )
    if _db.db.conn.changes() == 1:
        _book_first_shift(m, o, None)


def _auto_accept(m, call):
    """Accept a like on an auto-accepting call while it has places left: the first
    `needed` likes are in, booked at the call's time; the rest stay pending for the org.
    One statement decides, so concurrent likes never take more than `needed` (nor more
    than the opening's slots). Never on an opening that needs the nonprofit's screening:
    no call goes up on one (_call_refused), and this would book past the screening."""
    if _db.openings[m.opening_id].screening_required or teen_of(m.volunteer_id):
        return
    skip, args = _filling()
    held, held_args = _filling(holds=True)
    _db.db.execute(
        "UPDATE match SET status = 'accepted', decided_at = ?, decided_by = ? "
        "WHERE id = ? AND status = 'pending' "
        f"AND (SELECT count(*) FROM match WHERE urgent_call_id = ? AND status = 'accepted'{skip}) "
        "< (SELECT needed FROM urgent_call WHERE id = ? AND status = 'open' "
        "AND auto_accept = 1) "
        f"AND (SELECT count(*) FROM match WHERE opening_id = ? AND status = 'accepted'{held}) "
        "< (SELECT slots FROM opening WHERE id = ?)",
        [_now(), call.created_by, m.id, call.id, *args, call.id, m.opening_id, *held_args,
         m.opening_id],
    )  # fmt: skip
    if _db.db.conn.changes() != 1:
        return
    _sync_fill(m.opening_id)
    _sync_urgent(call.id)
    _new_shift(m.id, call.starts_at, "accept", call.created_by)


def _new_shift(match_id, starts_at, kind, by, minutes=None):
    """A scheduled shift; `minutes` is its length, else the match's opening's (NULL when the
    opening has none)."""
    if minutes is None:
        minutes = _db.openings[_db.matches[match_id].opening_id].duration_minutes
    return _db.shifts.insert(
        _db.Shift(
            match_id=match_id,
            starts_at=starts_at,
            duration_minutes=minutes,
            status="scheduled",
            kind=kind,
            created_by=by,
            created_at=_now(),
        )
    )


def swipe(uid, opening_id, liked, today=False, view=None, call_id=None):
    """Record a swipe; a like makes a pending match. The match, or None for a pass.

    Repeating a swipe changes nothing. LookupError when the volunteer could not see
    the opening in their deck (closed, inactive cause, unknown id).
    """
    return _swipe(uid, opening_id, liked, today, view, call_id)[0]


def swipe_created(
    uid,
    opening_id,
    liked,
    today=False,
    view=None,
    call_id=None,
    chosen=False,
    books=False,
):
    """Like `swipe`, but the Match only when this call created it (not a pass or a repeat);
    it is already accepted when an urgent call or the opening itself accepts likes. A blind match (the org
    blocked them) comes back too: the volunteer must see what any like shows, and only
    the caller's notice to the org is skipped."""
    match, created = _swipe(uid, opening_id, liked, today, view, call_id, chosen, books)
    return match if created else None


def _like_starts_at(m, o):
    """When match m on opening o is for: a like on an urgent call is for the call's shift,
    else the opening's next start (next_start: a weekly one's next week)."""
    return (
        _db.urgent_calls[m.urgent_call_id].starts_at
        if m.urgent_call_id
        else next_start(o.starts_at, o.recurrence, o.status)
    )


UNDO_DECLINE = timedelta(minutes=2)


def _decidable(coordinator_uid, match_id):
    """The match and its opening, once the coordinator may decide it: PermissionError
    unless a member of the org, or when the org is deactivated, the match org-blind or a
    block stands."""
    m, o = _match_and_opening(match_id)
    _member_of(coordinator_uid, o.org_id)
    if (
        _db.orgs[o.org_id].deactivated_at
        or m.org_blind
        or _org_blocked_volunteer(m.volunteer_id, o.org_id)
    ):
        raise PermissionError("no such match")
    return m, o


def decide(coordinator_uid, match_id, accept, undoable=False):
    """Accept or decline a pending match. PermissionError unless a member of the org.

    ValueError when the match is not pending, its opening is closed (an accept only:
    declining clears the inbox) or no slot is left to accept into.
    undoable: a decline the coordinator may take back for UNDO_DECLINE (undo_decline);
    until then the volunteer is shown nothing of it (my_matches, match_news_count).

    On an opening that needs the nonprofit's own screening, from a volunteer with no
    screening at this org yet, an accept holds. A clearance is remembered per nonprofit,
    whatever its kind: a Screening row at this org, from any opening, means the nonprofit
    already confirmed this person, so the accept books the shift at once as usual.
    Otherwise it holds: the match is accepted with screening pending and no shift, keeps
    a spot without filling it (_filling), and the chat says what is awaited;
    confirm_screening books the shift. The slot check counts held
    matches, so "no slots left" may mean spots kept for screenings ("no slots left:
    screening pending").
    """
    m, o = _decidable(coordinator_uid, match_id)
    status = "accepted" if accept else "declined"
    if accept and not _age_ok(m.volunteer_id, o.id):
        raise ValueError("not open to this volunteer")
    held = bool(
        accept and o.screening_required and not _cleared(m.volunteer_id, o.org_id)
    )
    undo_until = (
        (datetime.fromisoformat(_now()) + UNDO_DECLINE).isoformat(timespec="seconds")
        if undoable and not accept
        else None
    )
    skip, args = _filling(holds=True)
    with _db.db.conn:
        # One statement, so two coordinators can't both take the last slot.
        _db.db.execute(
            "UPDATE match SET status = ?, decided_at = ?, decided_by = ?, undo_until = ?, "
            "screening_status = ? "
            "WHERE id = ? AND status = 'pending' AND (? = 0 OR "
            "((SELECT status FROM opening WHERE id = ?) != 'closed' AND "
            f"(SELECT count(*) FROM match WHERE opening_id = ? AND status = 'accepted'{skip}) "
            "< (SELECT slots FROM opening WHERE id = ?)))",
            [status, _now(), coordinator_uid, undo_until, "pending" if held else None,
             match_id, int(bool(accept)), o.id, o.id, *args, o.id],
        )  # fmt: skip
        if _db.db.conn.changes() != 1:
            if _db.matches[match_id].status != "pending":
                raise ValueError("already decided")
            if _db.openings[o.id].status == "closed":
                raise ValueError("opening closed")
            if _db.matches.count_where(
                "opening_id = ? AND status = 'accepted' AND screening_status = 'pending'",
                [o.id],
            ):
                raise ValueError("no slots left: screening pending")
            raise ValueError("no slots left")
        if held:
            _db.messages.insert(
                match_id=match_id,
                sender_id=SYSTEM_SENDER,
                body=f"{_db.orgs[o.org_id].name} needs to confirm your "
                f"{_screening_words(o.screening_kind)} before your first shift.",
                created_at=_now(),
            )
        elif accept:
            _book_first_shift(m, o, coordinator_uid)


def _cleared(volunteer_id, org_id):
    """True once this nonprofit confirmed its own screening of this volunteer. A
    'parent_form' row (written until 2026-12-27) was only a student's permission form."""
    return bool(
        _db.screenings.count_where(
            "volunteer_id = ? AND org_id = ? AND kind != 'parent_form'",
            [volunteer_id, org_id],
        )
    )


def _screening_words(kind):
    """ "screening (Live Scan fingerprinting)", "screening (background check)": the
    kind's label in lower case mid-sentence (Live Scan is a name), or just "screening"
    for other (or none said)."""
    label = dict(SCREENING_KINDS).get(kind)
    if not label or kind == "other":
        return "screening"
    return f"screening ({label if kind == 'live_scan' else label.lower()})"


def _screening_steps(m, o):
    """{"words", "url", "note"} of how to do the nonprofit's own screening, for the
    volunteer of a match held for it; None for any other match, a like still waiting
    included."""
    if m.status != "accepted" or m.screening_status != "pending":
        return None
    return {
        "words": _screening_words(o.screening_kind),
        "url": o.screening_url or None,
        "note": o.screening_note or None,
    }


def my_screenings(uid):
    """This volunteer's clearances, newest first: [{"org", "kind" (the label), "date"
    ("Nov 8, 2026", in Los Angeles)}]. Only what a Screening row holds
    (confirm_screening)."""
    kinds = dict(SCREENING_KINDS)
    return [
        {
            "org": r["org"],
            "kind": kinds.get(r["kind"], "Screening"),
            "date": datetime.fromisoformat(r["cleared_at"])
            .astimezone(LA)
            .strftime("%b %-d, %Y"),
        }
        for r in _db.db.query(
            "SELECT g.name AS org, s.kind, s.cleared_at FROM screening s "
            "JOIN org g ON g.id = s.org_id WHERE s.volunteer_id = ? "
            "ORDER BY s.cleared_at DESC, s.id DESC",
            [uid],
        )
    ]


def screening_to_confirm(coordinator_uid, match_id):
    """{"name", "screening", "starts_at"} for the page that asks before confirm_screening:
    the volunteer as the inbox names them, _screening_words, and the start of the shift a
    confirmation would book (None when the opening has started: none would be). Errors as
    confirm_screening's, without its spot check."""
    m, o = _decidable(coordinator_uid, match_id)
    if m.status != "accepted" or m.screening_status != "pending":
        raise ValueError("not waiting for screening")
    starts_at = _like_starts_at(m, o)
    return {
        "name": org_match_volunteer(coordinator_uid, match_id),
        "screening": _screening_words(o.screening_kind),
        "starts_at": starts_at if starts_at > _local_now() else None,
    }


_ORIENTATION_LINES = {
    "same_day": "There is an orientation the same day, before your first shift.",
    "separate": "There is an orientation session before your first shift. Settle the date "
    "here in the chat.",
}


def _book_first_shift(m, o, coordinator_uid):
    """What an accept books: the fill, the urgent call, and the shift the like was for (an
    opening that already started gets none: the coordinator schedules one). The Shift, or
    None. The chat says when an orientation comes with it."""
    _sync_fill(o.id)
    _sync_urgent(m.urgent_call_id)
    if line := _ORIENTATION_LINES.get(o.orientation_required):
        _db.messages.insert(
            match_id=m.id, sender_id=SYSTEM_SENDER, body=line, created_at=_now()
        )
    starts_at = _like_starts_at(m, o)
    if starts_at > _local_now():
        return _new_shift(m.id, starts_at, "accept", coordinator_uid)
    return None


def _clear_hold(m, o, coordinator_uid):
    """Book match m on opening o, held for screening: the shift decide would have booked,
    the match's screening cleared, and the chat says so. The Shift, or True when the
    opening has started and none is booked. False, and nothing written,
    when m is no longer held, its opening closed, or no spot is left."""
    skip, args = _filling()
    # One statement, so two coordinators can't both take the last spot.
    _db.db.execute(
        "UPDATE match SET screening_status = 'cleared' "
        "WHERE id = ? AND status = 'accepted' AND screening_status = 'pending' "
        "AND (SELECT status FROM opening WHERE id = ?) != 'closed' "
        f"AND (SELECT count(*) FROM match WHERE opening_id = ? AND status = 'accepted'{skip}) "
        "< (SELECT slots FROM opening WHERE id = ?)",
        [m.id, o.id, o.id, *args, o.id],
    )  # fmt: skip
    if _db.db.conn.changes() != 1:
        return False
    shift = _book_first_shift(m, o, coordinator_uid)
    _db.messages.insert(
        match_id=m.id,
        sender_id=SYSTEM_SENDER,
        body=f"Screening confirmed: your shift on {_match.start_text(shift.starts_at)} "
        "is booked."
        if shift
        else "Screening confirmed.",
        created_at=_now(),
    )
    return shift or True


def confirm_screening(coordinator_uid, match_id):
    """A coordinator confirms that the volunteer of a match held for screening (decide)
    cleared their nonprofit's own process (_clear_hold books it). A clearance is per
    nonprofit, so the volunteer's other held matches there are booked too, and one
    Screening row records the fact (kind, when, by whom: never a document or a result),
    written only if the nonprofit has none for them yet. PermissionError as decide.
    ValueError when the match is not held for screening (closing an opening releases
    its holds), or no spot is left (the confirmations before took them). [(match id, the
    id of the shift booked or None)] of the matches cleared."""
    m, o = _decidable(coordinator_uid, match_id)
    if not _age_ok(m.volunteer_id, o.id):
        raise ValueError("not waiting for screening")
    with _db.db.conn:
        cleared = [(match_id, _clear_hold(m, o, coordinator_uid))]
        if not cleared[0][1]:
            cur = _db.matches[match_id]
            if (
                cur.status != "accepted"
                or cur.screening_status != "pending"
                or _db.openings[o.id].status == "closed"
            ):
                raise ValueError("not waiting for screening")
            raise ValueError("no slots left")
        if not _cleared(m.volunteer_id, o.org_id):
            now = _now()
            _db.screenings.insert(
                volunteer_id=m.volunteer_id,
                org_id=o.org_id,
                kind=o.screening_kind or "other",
                cleared_at=now,
                cleared_by=coordinator_uid,
                created_at=now,
            )
        for other in _db.matches(
            where="volunteer_id = ? AND id != ? AND status = 'accepted' "
            "AND screening_status = 'pending' "
            "AND opening_id IN (SELECT id FROM opening WHERE org_id = ?)",
            where_args=[m.volunteer_id, match_id, o.org_id],
        ):
            its = _db.openings[other.opening_id]
            if _age_ok(m.volunteer_id, its.id):
                # a spot is kept for each hold (_filling), so this books; if not, it waits
                cleared.append((other.id, _clear_hold(other, its, coordinator_uid)))
    return [(mid, None if s is True else s.id) for mid, s in cleared if s]


def undo_decline(coordinator_uid, match_id):
    """Take back an undoable decline (decide): the like is pending again, as if never
    decided. PermissionError as decide; ValueError when it is not a decline still inside
    its window, or when the opening has closed since."""
    _decidable(coordinator_uid, match_id)
    with _db.db.conn:
        m = _db.matches[match_id]
        if not _age_ok(m.volunteer_id, m.opening_id):
            raise ValueError("this opening no longer takes them")
        _db.db.execute(
            "UPDATE match SET status = 'pending', decided_at = NULL, decided_by = NULL, "
            "undo_until = NULL WHERE id = ? AND status = 'declined' AND undo_until > ? "
            "AND (SELECT status FROM opening WHERE id = match.opening_id) != 'closed'",
            [match_id, _now()],
        )
        if _db.db.conn.changes() != 1:
            raise ValueError("too late to undo")


def _own_match(uid, match_id):
    """The volunteer's own match row; PermissionError for any other id."""
    m, _ = _match_and_opening(match_id)
    if m.volunteer_id != uid:
        raise PermissionError("not your match")
    return m


def my_match(uid, match_id):
    """{"id", "status", "title"} of the volunteer's own match; PermissionError otherwise."""
    m = _own_match(uid, match_id)
    o = _db.openings[m.opening_id]
    return {
        "id": m.id,
        "status": m.status,
        "title": o.title,
        "org": _db.orgs[o.org_id].name,
    }


def withdraw(uid, match_id):
    """The volunteer's own pending or accepted match becomes withdrawn; the status it had."""
    with _db.db.conn:
        m = _own_match(uid, match_id)
        if m.status not in ("pending", "accepted"):
            raise ValueError("already " + m.status)
        _end_match(m, uid, "withdrawn")
        return m.status


def _face(org, o):
    """The keys ui.OrgFace draws a nonprofit with: its logo, else the opening's photo
    (else the org's), else its first cause's tint. Logos and these photos are public to
    anyone signed in (photo_for)."""
    return {
        "logo": org.logo_key if org else None,
        "photo": o.photo_key or (org.photo_key if org else None),
        "slug": next(iter(json.loads(o.causes or "[]")), None),
    }


# An upcoming shift for a calendar: ui.AddToCalendar and GET /shifts/{id}.ics read it.
_EVENT_SELECT = (
    "SELECT s.id, s.match_id, s.starts_at, s.duration_minutes, s.confirmed_at, o.title, "
    "g.name AS org, "
    "o.meeting_place, o.neighborhood FROM shift s JOIN match m ON m.id = s.match_id "
    "JOIN opening o ON o.id = m.opening_id JOIN org g ON g.id = o.org_id "
    "WHERE m.status = 'accepted' AND s.status = 'scheduled' AND s.starts_at > ? "
)


def _next_shift(match_id):
    """The match's soonest upcoming shift while it is accepted, as _EVENT_SELECT reads it;
    else None."""
    rows = _db.db.q(
        _EVENT_SELECT + "AND s.match_id = ? ORDER BY s.starts_at LIMIT 1",
        [_local_now(), match_id],
    )
    return rows[0] if rows else None


def shift_event(uid, shift_id):
    """{"id", "match_id", "starts_at", "duration_minutes", "confirmed_at", "title", "org",
    "neighborhood", "meeting_place"} of
    this volunteer's own upcoming shift on an accepted match. PermissionError for anything
    else (another volunteer's shift, a cancelled or past one, an unknown id), so the caller
    answers 404."""
    if not _is_id(shift_id):
        raise PermissionError("no such shift")
    rows = _db.db.q(
        _EVENT_SELECT + "AND s.id = ? AND m.volunteer_id = ?",
        [_local_now(), shift_id, uid],
    )
    if not rows:
        raise PermissionError("no such shift")
    return rows[0]


MAX_CANCEL_REASON = 300  # characters of "why", passed on to the org's coordinators


def _gives_up_spot(s):
    """True when cancelling shift s (shift_event's row) ends its match: the only upcoming
    shift of a one-time opening that is open or filled (a closed one has no spot to free),
    so there is nothing left to keep."""
    m = _db.matches[s["match_id"]]
    o = _db.openings[m.opening_id]
    if o.recurrence != "one_time" or o.status not in ("open", "filled"):
        return False
    return not _db.shifts.count_where(
        "match_id = ? AND id != ? AND status = 'scheduled' AND starts_at > ?",
        [m.id, s["id"], _local_now()],
    )


def shift_to_cancel(uid, shift_id):
    """shift_event's row, plus "gives_up_spot" (_gives_up_spot), for the cancel page."""
    s = shift_event(uid, shift_id)
    return {**s, "gives_up_spot": _gives_up_spot(s)}


def cancel_my_shift(uid, shift_id, reason=""):
    """ "Can't make this one": the volunteer's own upcoming shift is cancelled.
    PermissionError as shift_event; ValueError for a reason over MAX_CANCEL_REASON
    characters or holding hidden characters.

    On a recurring or flexible opening the match stays accepted. On a one-time opening
    whose only upcoming shift this is, the match ends as a withdrawal does (_end_match):
    the spot frees up, and when the shift starts within URGENT_HOURS, it refills itself
    (_refill). {"reason": the reason trimmed, "late": whether it was that close,
    "ended": whether the match ended, "call": the UrgentCall posted, or None, "can_call":
    whether, with no call posted, the org could post one for that time now}.
    """
    reason = reason.strip() if isinstance(reason, str) else ""
    if len(reason) > MAX_CANCEL_REASON or hidden_chars(reason, multiline=True):
        raise ValueError("reason")
    with _db.db.conn:
        s = shift_event(uid, shift_id)
        ended = _gives_up_spot(s)
        _db.shifts.update(
            id=s["id"], status="cancelled", cancelled_at=_now(), cancelled_by=uid
        )
        m = _db.matches[s["match_id"]]
        if ended:
            _end_match(m, uid, "withdrawn")
        now = datetime.strptime(_local_now(), _LOCAL_FORMAT)
        soon = (now + timedelta(hours=URGENT_HOURS)).strftime(_LOCAL_FORMAT)
        late = s["starts_at"] <= soon
        call = _refill(m, s["starts_at"]) if late and ended else None
        can_call = (
            late
            and not call
            and not _call_refused(_db.openings[m.opening_id], s["starts_at"], 1)
        )
    return {
        "reason": reason,
        "late": late,
        "ended": ended,
        "call": call,
        "can_call": can_call,
    }


def confirm_my_shift(uid, shift_id):
    """ "Yes, I'll be there": stamps the volunteer's own upcoming shift's confirmed_at,
    once. PermissionError as shift_event."""
    with _db.db.conn:
        s = shift_event(uid, shift_id)
        if not s["confirmed_at"]:
            _db.shifts.update(id=s["id"], confirmed_at=_now())


def my_matches(uid):
    """This volunteer's matches, newest first, with the opening's public details, the
    org's face (_face), and on an accepted match its notes and next shift."""
    org_rows = {o.id: o for o in _db.orgs()}
    out = []
    for m in _db.matches(
        where="volunteer_id = ?", where_args=[uid], order_by="id DESC"
    ):
        o = _db.openings[m.opening_id]
        org = org_rows.get(o.org_id)
        accepted = m.status == "accepted"
        held = m.status == "declined" and (m.undo_until or "") > _now()
        out.append(
            {
                "blocked": _volunteer_blocked_org(uid, o.org_id),
                "id": m.id,
                "status": "pending" if held else m.status,
                "held": held,  # a decline inside its undo window: pending to the volunteer
                "title": o.title,
                "org": org.name if org else "",
                "starts_at": _like_starts_at(m, o),
                "duration_minutes": o.duration_minutes,
                "neighborhood": o.neighborhood,
                "event_url": o.event_url,
                "notes": o.notes if accepted else None,
                "orientation": o.orientation_required,
                "shift": _next_shift(m.id) if accepted else None,
                # accepted, its first shift held until the nonprofit confirms (decide)
                "screening_pending": accepted and m.screening_status == "pending",
                "screening_steps": _screening_steps(m, o),
                **_face(org, o),
            }
        )
    return out


# 1 when the org of opening o was deactivated, or a parent took back (or never gave) the yes
# of the student p: what the volunteer writes from then on is not for this org
_ORG_OFF = "EXISTS (SELECT 1 FROM org x WHERE x.id = o.org_id AND x.deactivated_at IS NOT NULL)"
_PARENT_STOPPED = (
    "EXISTS (SELECT 1 FROM teen x WHERE x.user_id = p.id "
    "AND x.status IN ('refused', 'withdrawn'))"
)


def org_inbox(coordinator_uid):
    """{"pending": [...], "decided": [...], "past": [...]} for this coordinator's orgs only.

    past: matches that were accepted and then withdrawn or closed; they keep a Report link.

    Each row carries what the volunteer agreed to share (see choices.SHARED_WITH_NONPROFIT):
    their photo (none while a block stands), name ("Sam L.", "Sam Lee" once accepted),
    pronouns, bio, interests, causes, availability (as general buckets), the languages
    they speak, neighborhood, frequency. A row also says which shift the like is for
    (starts_at, duration_minutes, slots, spots_left) and whether it fits their usual times
    (fits, as those buckets, never the days). Newest first, except that decided starts
    with the matches held for screening, the newest accepted first. Spots left count the volunteers held for
    screening as taken (_filling holds=True): no one may be accepted into their spot. One query
    selects only those columns, so phone, email and location never leave SQLite.
    """
    skip, args = _filling("a", holds=True)
    labels = {c.slug: c.label for c in _db.causes()}
    interests = dict(INTERESTS)
    age_groups = {k: label for k, label, _ in AGE_GROUPS}
    rows = _db.db.query(
        "SELECT t.age_group, t.status AS parent_status, m.id, m.status, m.undo_until, m.screening_status, m.urgent_call_id, "
        "o.title, o.recurrence, o.slots, o.status AS opening_status, "
        "o.starts_at AS opening_starts_at, o.duration_minutes, "
        "coalesce((SELECT c.starts_at FROM urgent_call c WHERE c.id = m.urgent_call_id), "
        "o.starts_at) AS starts_at, "
        "p.display_name, p.causes, p.availability, "
        "p.neighborhood, p.frequency, p.languages, p.last_name, p.pronouns, p.bio, "
        "p.interests, "
        "p.photo_key, ("
        + _BLOCKED
        + " OR "
        + _ORG_OFF
        + ") AS blocked, "
        + _PARENT_STOPPED
        + " AS stopped, "
        "(SELECT count(*) FROM match a WHERE a.opening_id = o.id "
        f"AND a.status = 'accepted'{skip}) AS taken "
        "FROM match m JOIN opening o ON o.id = m.opening_id "
        "JOIN profile p ON p.id = m.volunteer_id "
        "LEFT JOIN teen t ON t.user_id = p.id "
        "WHERE o.org_id IN (SELECT org_id FROM org_member WHERE user_id = ?) "
        "AND p.deleted_at IS NULL AND p.suspended_at IS NULL "
        "AND coalesce(m.org_blind, 0) = 0 "
        "AND (m.status IN ('pending', 'accepted', 'declined') "
        "OR (m.status = 'withdrawn' AND m.decided_at IS NOT NULL)) "
        "AND (m.status = 'withdrawn' OR NOT " + _BLOCKED + ") "
        # held rows head the decided list, the newest accept first: they wait for a
        # confirmation, and in a demo the presenter's own copy is the newest
        "ORDER BY (m.status = 'accepted' AND m.screening_status = 'pending') DESC, "
        "CASE WHEN m.screening_status = 'pending' THEN m.decided_at END DESC, "
        "m.id DESC",
        [*args, coordinator_uid],
    )
    out = {"pending": [], "decided": [], "past": []}
    now = _now()
    for r in rows:
        # After a block either way the row shows BLOCKED_NAME and nothing else of the
        # volunteer: every field is read live, and the volunteer may still edit it. So too
        # once the org is deactivated. After a parent's no the name stays, so the org knows
        # who isn't coming, and nothing else.
        unnamed = bool(r["blocked"])
        blocked = unnamed or bool(r["stopped"])
        starts_at = (  # the call's time, else the opening's next start
            r["starts_at"]
            if r["urgent_call_id"]
            else next_start(r["starts_at"], r["recurrence"], r["opening_status"])
        )
        out[
            {"pending": "pending", "withdrawn": "past"}.get(r["status"], "decided")
        ].append(
            {
                "id": r["id"],
                "status": r["status"],
                "opening": r["title"],
                "name": BLOCKED_NAME
                if unnamed
                else volunteer_name(
                    r["display_name"], r["last_name"], r["status"] == "accepted"
                ),
                "photo_key": None if blocked else r["photo_key"],
                # a student: the age group, and whether the parent's yes stands
                "age": None if blocked else age_groups.get(r["age_group"]),
                "parent_agreed": r["parent_status"] == "agreed",
                "pronouns": None if blocked else r["pronouns"],
                "bio": None if blocked else r["bio"],
                "interests": []
                if blocked
                else [
                    interests[i]
                    for i in json.loads(r["interests"] or "[]")
                    if i in interests
                ],
                # A to Z: the stored order (loved first) would hint at the private ratings
                "causes": []
                if blocked
                else sorted(labels.get(s, s) for s in json.loads(r["causes"] or "[]")),
                # a general summary (weekday/weekend parts of the day), never the days
                "availability": []
                if blocked
                else _match.general_buckets(json.loads(r["availability"] or "[]")),
                "languages": []
                if blocked
                else [
                    LANGUAGE_NAMES[k]
                    for k in json.loads(r["languages"] or "[]")
                    if k in LANGUAGE_NAMES
                ],
                "neighborhood": None if blocked else r["neighborhood"],
                "frequency": None if blocked else r["frequency"],
                "full": r["taken"] >= r["slots"],
                # a pending like on a closed opening can't be accepted (decide); reopening
                # it works while its start is ahead (reopen_opening)
                "closed": r["opening_status"] == "closed",
                "reopenable": r["opening_status"] == "closed"
                and next_start(r["opening_starts_at"], r["recurrence"]) > _local_now(),
                "weekly": r["recurrence"] == "weekly",
                "starts_at": starts_at,
                "duration_minutes": r["duration_minutes"],
                "spots_left": max(r["slots"] - r["taken"], 0),
                "slots": r["slots"],
                # None under a block: nothing of the volunteer, their times included
                "fits": None
                if blocked
                else _match.fits_usual_times(
                    json.loads(r["availability"] or "[]"), starts_at
                ),
                # a decline the coordinator may still take back
                "undoable": r["status"] == "declined" and (r["undo_until"] or "") > now,
                # accepted, its first shift held until they confirm it (confirm_screening)
                "screening_pending": r["status"] == "accepted"
                and r["screening_status"] == "pending",
            }
        )
    return out


def org_unanswered(coordinator_uid):
    """The chats this coordinator's orgs owe a reply, oldest first: accepted matches whose
    latest message is the volunteer's. Nothing to store: a reply from anyone at the org
    answers it. Chats that can't be written in (a block, a deactivated org) never wait.
    Rows: {"id", "name", "photo_key", "opening", "body", "at"} (at: UTC ISO)."""
    rows = _db.db.query(
        "SELECT m.id, o.title, p.display_name, p.last_name, p.photo_key, "
        "x.body, x.created_at "
        "FROM match m JOIN opening o ON o.id = m.opening_id "
        "JOIN org g ON g.id = o.org_id "
        "JOIN profile p ON p.id = m.volunteer_id "
        "JOIN message x ON x.id = (SELECT max(id) FROM message WHERE match_id = m.id "
        f"AND sender_id != {SYSTEM_SENDER}) "
        "WHERE o.org_id IN (SELECT org_id FROM org_member WHERE user_id = ?) "
        "AND m.status = 'accepted' AND x.sender_id = m.volunteer_id "
        "AND p.deleted_at IS NULL AND p.suspended_at IS NULL "
        "AND g.deactivated_at IS NULL AND coalesce(m.org_blind, 0) = 0 "
        "AND NOT " + _BLOCKED + " ORDER BY x.id",
        [coordinator_uid],
    )
    return [
        {
            "id": r["id"],
            "name": volunteer_name(r["display_name"], r["last_name"], True),
            "photo_key": r["photo_key"],
            "opening": r["title"],
            "body": r["body"],
            "at": r["created_at"],
        }
        for r in rows
    ]


MAX_SHIFT_AHEAD = timedelta(days=366)
CORRECTION_WINDOW = timedelta(days=7)


def _member_of(coordinator_uid, org_id):
    if org_id not in coordinator_org_ids(coordinator_uid):
        raise PermissionError("not a member of this org")


def _parse_local(starts_at):
    """A naive LA wall-clock datetime from "YYYY-MM-DDTHH:MM" (":00" seconds allowed).

    ValueError, worded for the coordinator, if malformed or if that time does not exist
    (clocks skip it). A time in the fall-back hour is accepted as written.
    """
    if not isinstance(starts_at, str):
        raise ValueError("pick a date and a time")  # noqa: TRY004
    text = starts_at.strip()
    if len(text) == 19 and text.endswith(":00"):
        text = text[:-3]
    try:
        start = datetime.strptime(text, _LOCAL_FORMAT)
    except ValueError:
        raise ValueError("pick a date and a time") from None
    if (
        start.replace(tzinfo=LA).astimezone(UTC).astimezone(LA).replace(tzinfo=None)
        != start
    ):
        raise ValueError("that time doesn't exist (clocks skip it), pick another")
    return start


def _shift_org(shift_id):
    """(shift, org_id) of any shift; PermissionError for an id that is not one."""
    if not _is_id(shift_id):
        raise PermissionError("no such shift")
    try:
        sh = _db.shifts[shift_id]
        o = _db.openings[_db.matches[sh.match_id].opening_id]
    except NotFoundError:
        raise PermissionError("no such shift") from None
    return sh, o.org_id


def add_shift(coordinator_uid, match_id, starts_at, minutes=None):
    """Schedule another shift on an accepted match of the coordinator's org; the Shift.

    PermissionError unless a member of the org. ValueError unless the match is accepted
    and starts_at ("YYYY-MM-DDTHH:MM", LA time) is real, in the future, within 366 days,
    and not already a shift of this match. `minutes` is the shift's length, one of
    choices.SHIFT_LENGTHS (ValueError otherwise); None takes the opening's.
    """
    m, o = _match_and_opening(match_id)
    _member_of(coordinator_uid, o.org_id)
    if _db.orgs[o.org_id].deactivated_at:
        raise PermissionError("this org is deactivated")
    if m.status != "accepted":
        raise ValueError("the match is not accepted")
    if m.screening_status == "pending":
        raise ValueError("confirm their screening first")
    if not _age_ok(m.volunteer_id, o.id):
        raise ValueError("this opening no longer takes them")
    if minutes is not None and str(minutes) not in dict(SHIFT_LENGTHS):
        raise ValueError("pick how long the shift is")
    start = _parse_local(starts_at)
    now = datetime.strptime(_local_now(), _LOCAL_FORMAT)
    if start <= now:
        raise ValueError("the shift has to be in the future")
    if start > now + MAX_SHIFT_AHEAD:
        raise ValueError("the shift must be within the next 12 months")
    with _db.db.conn:
        try:
            sh = _new_shift(
                match_id,
                start.strftime(_LOCAL_FORMAT),
                "added",
                coordinator_uid,
                None if minutes is None else int(minutes),
            )
        except apsw.ConstraintError:
            raise ValueError("that shift is already scheduled") from None
        when = _match.start_text(sh.starts_at)
        _chat_line(m, f"{_db.orgs[o.org_id].name} booked you for {when}.")
    return sh


def _chat_line(m, body):
    """A line the app writes in the chat of match m, unless a block stands."""
    if not _match_blocked(m):
        _db.messages.insert(
            match_id=m.id, sender_id=SYSTEM_SENDER, body=body, created_at=_now()
        )


def repeat_shift(coordinator_uid, match_id):
    """ "Same time next week": add a shift 7 days after the match's latest live shift.

    Only for a weekly opening. Same errors as add_shift, plus ValueError when the
    opening is not weekly or the match has no shift to repeat.
    """
    _, o = _match_and_opening(match_id)
    _member_of(coordinator_uid, o.org_id)
    if _db.orgs[o.org_id].deactivated_at:
        raise PermissionError("this org is deactivated")
    if o.recurrence != "weekly":
        raise ValueError("this opening does not repeat weekly")
    latest = _db.shifts(
        where="match_id = ? AND status != 'cancelled'",
        where_args=[match_id],
        order_by="starts_at DESC",
        limit=1,
    )
    if not latest:
        raise ValueError("there is no shift to repeat")
    nxt = datetime.strptime(latest[0].starts_at, _LOCAL_FORMAT) + timedelta(days=7)
    return add_shift(
        coordinator_uid,
        match_id,
        nxt.strftime(_LOCAL_FORMAT),
        latest[0].duration_minutes,
    )


def cancel_shift(coordinator_uid, shift_id):
    """Cancel a future scheduled shift of the coordinator's org; the Shift.

    PermissionError unless a member of the org. ValueError unless it is scheduled and
    has not started.
    """
    with _db.db.conn:
        sh, org_id = _shift_org(shift_id)
        _member_of(coordinator_uid, org_id)
        if sh.status != "scheduled" or sh.starts_at <= _local_now():
            raise ValueError("only a shift that has not started can be cancelled")
        _db.shifts.update(
            id=shift_id,
            status="cancelled",
            cancelled_at=_now(),
            cancelled_by=coordinator_uid,
        )
        when = _match.start_text(sh.starts_at)
        _chat_line(
            _db.matches[sh.match_id],
            f"{_db.orgs[org_id].name} cancelled your shift on {when}.",
        )
        return _db.shifts[shift_id]


class AlreadyMarked(ValueError):
    """A first mark on a shift someone already marked another way: an older page, still
    open. Only the Correct form changes a mark."""


class HoursRefused(ValueError):
    """Attended with hours that can't be confirmed: none on a shift with no length (when
    the caller requires them), or more than the shift's length and the time since it
    started, whichever is longer."""


def complete_shift(
    coordinator_uid,
    shift_id,
    attended,
    minutes=None,
    require_hours=False,
    correcting=True,
):
    """Mark a started shift completed (attended) or no_show; the Shift.

    Attended confirms the hours: `minutes` (one of choices.SHIFT_HOURS, ValueError
    otherwise) or, when None, the shift's own length (NULL on an old shift: hours unknown,
    or HoursRefused with require_hours). Hours above both the shift's length and the time
    since it started raise HoursRefused, so nobody confirms 12 hours of a 1-hour shift at
    its start. A no-show confirms none.

    correcting=False is a first mark: AlreadyMarked when the shift already carries another.

    PermissionError unless a member of the shift's org, and once the org is deactivated.
    ValueError before the shift starts, for a cancelled shift, and for a change after the one correction or more than
    7 days after the first mark. Marking the same result with the same minutes again
    changes nothing; a different result, or different minutes on an attended shift, is
    the one correction.
    """
    with _db.db.conn:
        sh, org_id = _shift_org(shift_id)
        _member_of(coordinator_uid, org_id)
        if _db.orgs[org_id].deactivated_at:
            raise PermissionError("this org is deactivated")
        status = "completed" if attended else "no_show"
        if attended and minutes is not None and str(minutes) not in dict(SHIFT_HOURS):
            raise ValueError("pick the hours from the list")
        confirmed = (
            None
            if not attended
            else sh.duration_minutes
            if minutes is None
            else int(minutes)
        )
        if sh.status == "cancelled":
            raise ValueError("this shift was cancelled")
        if sh.starts_at > _local_now():
            raise ValueError("this shift has not started")
        if attended and confirmed is None and require_hours:
            raise HoursRefused("pick the hours: this shift has no length")
        if confirmed is not None and confirmed > _most_minutes(sh):
            raise HoursRefused("more hours than the shift and the time since it began")
        if sh.status == status and sh.confirmed_minutes == confirmed:
            return sh
        if sh.status != "scheduled":
            if not correcting:
                raise AlreadyMarked("already marked")
            if sh.corrected_at:
                raise ValueError("already corrected once")
            if (
                datetime.fromisoformat(_now()) - datetime.fromisoformat(sh.marked_at)
                > CORRECTION_WINDOW
            ):
                raise ValueError("it is more than 7 days since it was marked")
            _db.shifts.update(
                id=shift_id,
                status=status,
                confirmed_minutes=confirmed,
                corrected_at=_now(),
                corrected_by=coordinator_uid,
            )
        else:
            _db.shifts.update(
                id=shift_id,
                status=status,
                confirmed_minutes=confirmed,
                marked_at=_now(),
                marked_by=coordinator_uid,
            )
        return _db.shifts[shift_id]


def thanks_notice(shift_id):
    """{"volunteer_id", "org", "opening", "minutes", "total"}: a shift whose hours a
    coordinator confirmed, and all the volunteer's confirmed minutes. None without hours,
    or when either side blocked the other."""
    info = shift_notice(shift_id)
    if not info or info["silent"]:
        return None
    sh = _db.shifts[shift_id]
    uid = info["volunteer_id"]
    if (
        sh.status != "completed"
        or not sh.confirmed_minutes
        or _blocked_either(uid, info["org_id"])
    ):
        return None
    (total,) = _db.db.execute(
        "SELECT sum(s.confirmed_minutes) FROM shift s JOIN match m ON m.id = s.match_id "
        "WHERE m.volunteer_id = ? AND s.status = 'completed'",
        [uid],
    ).fetchone()
    return {
        **{k: info[k] for k in ("volunteer_id", "org", "opening")},
        "minutes": sh.confirmed_minutes,
        "total": total,
    }


def _has_ended(starts_at, duration_minutes):
    """Whether a shift is over by the wall clock (one with no known length: has begun)."""
    end = _parse_local(starts_at) + timedelta(minutes=duration_minutes or 0)
    return end <= _parse_local(_local_now())


def send_hours(uid, shift_id, minutes):
    """The volunteer says how long they stayed at their own shift; sending again replaces
    it. Only a coordinator's mark confirms hours (complete_shift): these reach no total and
    no certificate.

    PermissionError unless the shift is theirs. ValueError unless it has ended, isn't
    marked or cancelled, its nonprofit confirms hours, and `minutes` is one of
    choices.SHIFT_HOURS; HoursRefused above what a coordinator could confirm now."""
    with _db.db.conn:
        sh, org_id = _shift_org(shift_id)
        if _db.matches[sh.match_id].volunteer_id != uid:
            raise PermissionError("not yours")
        if str(minutes) not in dict(SHIFT_HOURS):
            raise ValueError("pick the hours from the list")
        if (
            sh.status != "scheduled"
            or not _has_ended(sh.starts_at, sh.duration_minutes)
            or not _db.orgs[org_id].confirms_hours
            or _db.orgs[org_id].deactivated_at  # nobody there can confirm them
        ):
            raise ValueError("no hours to send for this shift")
        if int(minutes) > _most_minutes(sh):
            raise HoursRefused("more hours than the shift and the time since it began")
        _db.shifts.update(id=sh.id, claimed_minutes=int(minutes), claimed_at=_now())


def _most_minutes(sh):
    """The most a started shift can count for now: its length, or the time since it began
    when that is longer."""
    elapsed = _parse_local(_local_now()) - _parse_local(sh.starts_at)
    return max(sh.duration_minutes or 0, elapsed.total_seconds() // 60)


# 1 when the volunteer p and the org of opening o blocked each other, either way
_BLOCKED = (
    "EXISTS (SELECT 1 FROM block b WHERE b.blocked_org_id = o.org_id AND "
    "(b.blocked_user_id = p.id OR (b.blocker_id = p.id AND b.blocked_user_id IS NULL)))"
)
_SHIFT_SELECT = (
    "SELECT s.id, s.match_id, s.starts_at, s.duration_minutes, s.confirmed_minutes, "
    "s.status, s.marked_at, s.claimed_minutes, "
    "(g.confirms_hours AND g.deactivated_at IS NULL) AS confirms_hours, "
    "s.corrected_at, s.confirmed_at, o.title, o.recurrence, o.org_id, g.name AS org, "
    "o.neighborhood, o.meeting_place, p.display_name, "
    "p.last_name, p.photo_key, "
    "m.status AS match_status, "
    + _BLOCKED
    + " AS blocked, "
    + _PARENT_STOPPED
    + " AS stopped, "
    "g.logo_key AS org_logo, coalesce(o.photo_key, g.photo_key) AS opening_photo, "
    "o.causes "
    "FROM shift s JOIN match m ON m.id = s.match_id "
    "JOIN opening o ON o.id = m.opening_id JOIN org g ON g.id = o.org_id "
    "JOIN profile p ON p.id = m.volunteer_id "
)


def my_shifts(uid):
    """{"upcoming": [...], "past": [...]} of this volunteer's own shifts.

    Upcoming: scheduled, soonest first. Past: everything else but cancelled, latest first;
    a past shift nobody marked yet has status "scheduled". Rows carry the org's face
    (_face's keys) and what ui.AddToCalendar reads (neighborhood, and shift_event's keys),
    the hours the volunteer sent (claimed_minutes) and whether they can send some
    ("can_send", as send_hours decides).
    """
    now = _local_now()
    out = {"upcoming": [], "past": []}
    for r in _db.db.query(
        _SHIFT_SELECT + "WHERE m.volunteer_id = ? AND s.status != 'cancelled' "
        "ORDER BY s.starts_at, s.id",
        [uid],
    ):
        row = {
            k: r[k]
            for k in (
                "id",
                "match_id",
                "starts_at",
                "duration_minutes",
                "confirmed_minutes",
                "status",
                "title",
                "org",
                "org_id",
                "neighborhood",
                "confirmed_at",
                "claimed_minutes",
            )
        }
        row["can_send"] = bool(
            r["status"] == "scheduled"
            and r["confirms_hours"]
            and _has_ended(r["starts_at"], r["duration_minutes"])
        )
        row["logo"], row["photo"] = r["org_logo"], r["opening_photo"]
        row["slug"] = next(iter(json.loads(r["causes"] or "[]")), None)
        upcoming = r["status"] == "scheduled" and r["starts_at"] > now
        if upcoming and r["match_status"] == "accepted":
            row["meeting_place"] = r["meeting_place"]
        out["upcoming" if upcoming else "past"].append(row)
    out["past"].reverse()
    return out


def my_hours(uid):
    """{"months": [...], "unconfirmed": [...]}: this volunteer's attended shifts.

    months, newest first: {"month": "2026-10", "minutes": total, "shifts": [...]} of the
    shifts with hours a coordinator confirmed, latest first; each row has starts_at,
    duration_minutes, title, org, minutes and by (the coordinator who last confirmed them, as their profile
    names them, else the org's name). unconfirmed: attended shifts with no confirmed hours
    (marked before hours were asked), which count toward nothing. Like my_shifts, a block
    hides nothing: these are the volunteer's own record.
    """
    out = {"months": [], "unconfirmed": []}
    by_month = {}
    for r in _db.db.query(
        "SELECT s.starts_at, s.duration_minutes, s.confirmed_minutes, o.title, "
        "g.name AS org, c.display_name AS coordinator "
        "FROM shift s JOIN match m ON m.id = s.match_id "
        "JOIN opening o ON o.id = m.opening_id JOIN org g ON g.id = o.org_id "
        "LEFT JOIN profile c ON c.id = coalesce(s.corrected_by, s.marked_by) "
        "WHERE m.volunteer_id = ? AND s.status = 'completed' "
        "ORDER BY s.starts_at DESC, s.id DESC",
        [uid],
    ):
        row = {k: r[k] for k in ("starts_at", "duration_minutes", "title", "org")}
        if r["confirmed_minutes"] is None:
            out["unconfirmed"].append(row)
            continue
        row["minutes"] = r["confirmed_minutes"]
        row["by"] = (r["coordinator"] or "").strip() or r["org"]
        month = by_month.get(r["starts_at"][:7])
        if month is None:
            month = by_month[r["starts_at"][:7]] = {
                "month": r["starts_at"][:7],
                "minutes": 0,
                "shifts": [],
            }
            out["months"].append(month)
        month["minutes"] += row["minutes"]
        month["shifts"].append(row)
    return out


# --- certificates ------------------------------------------------------------------------

CERTIFICATES_PER_DAY = 20  # issued by one volunteer in any rolling 24 hours


class NameChanged(ValueError):
    """Some of the hours were confirmed before the volunteer changed their name."""


class NameRequired(ValueError):
    """The volunteer has no last name yet: a certificate carries their full name."""


class CertificateLimit(ValueError):
    """Too many certificates issued by this volunteer in the last 24 hours."""


def _is_period(period):
    """ "all", or a month as "2026-10"."""
    if period == "all":
        return True
    try:
        return datetime.strptime(period, "%Y-%m").strftime("%Y-%m") == period
    except (TypeError, ValueError):
        return False


def _confirmed_rows(uid, org_id=None):
    """This volunteer's attended shifts with confirmed hours, oldest first, one dict each:
    shift_id, org_id, org, ein, website, address, email, recurrence, starts_at, title, minutes, confirmed_at (UTC, when the
    hours were last confirmed) and by (the coordinator who last
    confirmed them, as their profile names them, else the org's name; as my_hours says)."""
    where, args = "", [uid]
    if org_id is not None:
        where, args = "AND g.id = ? ", [uid, org_id]
    return [
        {
            "shift_id": r["shift_id"],
            "org_id": r["org_id"],
            "org": r["org"],
            "ein": r["ein"],
            "website": r["website"],
            "address": r["street_address"],
            "email": r["hours_email"],
            "recurrence": r["recurrence"],
            "starts_at": r["starts_at"],
            "title": r["title"],
            "minutes": r["confirmed_minutes"],
            "confirmed_at": r["confirmed_at"],
            "by": (r["coordinator"] or "").strip() or r["org"],
        }
        for r in _db.db.query(
            "SELECT s.id AS shift_id, g.id AS org_id, g.name AS org, g.ein, g.website, "
            "g.street_address, g.hours_email, "
            "CASE WHEN m.urgent_call_id IS NULL THEN o.recurrence ELSE 'one_time' END "
            "AS recurrence, s.starts_at, "
            "s.confirmed_minutes, o.title, c.display_name AS coordinator, "
            "coalesce(s.corrected_at, s.marked_at) AS confirmed_at "
            "FROM shift s JOIN match m ON m.id = s.match_id "
            "JOIN opening o ON o.id = m.opening_id JOIN org g ON g.id = o.org_id "
            "LEFT JOIN profile c ON c.id = coalesce(s.corrected_by, s.marked_by) "
            "WHERE m.volunteer_id = ? AND s.status = 'completed' "
            "AND s.confirmed_minutes > 0 " + where + "ORDER BY s.starts_at, s.id",
            args,
        )
    ]


def _period_rows(uid, org_id, period):
    """_confirmed_rows at one nonprofit within a period ("2026-10" or "all"): what a
    certificate lists, and what the check link compares a certificate with."""
    return [
        r
        for r in _confirmed_rows(uid, org_id)
        if period == "all" or r["starts_at"].startswith(period)
    ]


def certificate_options(uid):
    """The nonprofits this volunteer can certify hours at, by name: [{"org_id", "org",
    "minutes" (all their hours there), "months": [{"period": "2026-10", "minutes"}]}],
    months newest first. Only confirmed hours count; a nonprofit with none is not listed."""
    out = {}
    for r in _confirmed_rows(uid):
        o = out.setdefault(
            r["org_id"],
            {"org_id": r["org_id"], "org": r["org"], "minutes": 0, "months": {}},
        )
        o["minutes"] += r["minutes"]
        month = r["starts_at"][:7]
        o["months"][month] = o["months"].get(month, 0) + r["minutes"]
    return [
        {
            **o,
            "months": [
                {"period": k, "minutes": o["months"][k]}
                for k in sorted(o["months"], reverse=True)
            ],
        }
        for o in sorted(out.values(), key=lambda o: (o["org"].lower(), o["org_id"]))
    ]


def _says_the_same(old, new):
    """Whether an issued certificate's snapshot says what a new one would, apart from the
    issue date. One from before the nonprofit's address and email and the kind were on
    certificates counts them as not given, so asking again withdraws it (and its check
    link) only once the nonprofit has given one of them."""
    if not old:
        return False
    old = {**old, "issued": new["issued"], "kind": old.get("kind", new["kind"])}
    old["org"] = {"address": "", "email": "", **old["org"]}
    return old == new


def _volunteering_kind(rows):
    """ "one-time", "ongoing", or "one-time and ongoing": by how often the openings of these
    hours repeat; a last-minute call's shift is one-time whatever its opening. "" when one
    of them doesn't say."""
    kinds = {r["recurrence"] for r in rows}
    if not all(kinds):
        return ""
    once = "one_time" in kinds
    if kinds == {"one_time"}:
        return "one-time"
    return "one-time and ongoing" if once else "ongoing"


def _full_name(p):
    """A volunteer's first and last name from their profile row, as a certificate shows it."""
    return " ".join(
        x for x in ((p.display_name or "").strip(), (p.last_name or "").strip()) if x
    )


def my_certificates(uid):
    """The certificates this volunteer issued and hasn't withdrawn, newest first: [{"id",
    "org_id", "org", "period", "minutes", "issued"}], as each one says. One whose signature
    no longer matches is left out: its page is a 404."""
    out = []
    for c in _db.certificates(
        where="volunteer_id = ? AND withdrawn_at IS NULL",
        where_args=[uid],
        order_by="issued_at DESC, id",
    ):
        if snapshot := _verified_snapshot(c):
            out.append(
                {
                    "id": c.id,
                    "org_id": c.org_id,
                    "org": snapshot["org"]["name"],
                    "period": snapshot["period"],
                    "minutes": snapshot["minutes"],
                    "issued": snapshot["issued"],
                }
            )
    return out


def issue_certificate(uid, org_id, period, last_name=""):
    """The certificate of this volunteer's hours at one nonprofit for a period ("2026-10" or
    "all"), as {"id", "created"}: created is False when the same content was already issued
    and not withdrawn, so that one comes back.

    Lists only hours that nonprofit confirmed for this volunteer. LookupError when there
    are none in the period or no such nonprofit; ValueError for a bad period; NameRequired
    without a last name (last_name, checked by the caller, fills in a missing one in the
    same transaction and never replaces one); NameChanged when any of the hours were confirmed before the last
    change of the volunteer's name (one person's hours never appear under two names);
    CertificateLimit after CERTIFICATES_PER_DAY issued in 24 hours. The snapshot stores the
    names and shifts as they are now, so the document never changes with a profile. A new
    certificate for the same nonprofit and period withdraws the earlier one still active.
    """
    if not _is_period(period):
        raise ValueError("pick a month or all hours")
    if not _is_id(org_id):
        raise LookupError("no such nonprofit")
    with _db.db.conn:
        p = _db.profiles[uid] if _is_id(uid) else None
        if p is None or p.role != "volunteer" or p.deleted_at:
            raise PermissionError("not a volunteer")
        rows = _period_rows(uid, org_id, period)
        if not rows:
            raise LookupError("no confirmed hours there in that period")
        if not (p.last_name or "").strip():
            if not last_name:
                raise NameRequired("a certificate needs your last name")
            _db.db.execute(
                "UPDATE profile SET last_name = ? WHERE id = ?", [last_name, uid]
            )
            p.last_name = last_name
        # both are _now() strings (UTC, same format), so they compare as text; hours
        # confirmed in the second of the rename, or with no time recorded, are refused
        if p.name_changed_at and any(
            not r["confirmed_at"] or r["confirmed_at"] <= p.name_changed_at
            for r in rows
        ):
            raise NameChanged("hours confirmed before you changed your name")
        snapshot = {
            "volunteer": _full_name(p),  # the row the name checks read, not a new read
            "org": {
                "name": rows[0]["org"],
                "ein": rows[0]["ein"] or "",
                "website": rows[0]["website"] or "",
                "address": rows[0]["address"] or "",
                "email": rows[0]["email"] or "",
            },
            "kind": _volunteering_kind(rows),
            "coordinators": sorted({r["by"] for r in rows}, key=str.lower),
            "shifts": [
                {
                    "id": r["shift_id"],
                    "date": r["starts_at"][:10],
                    "minutes": r["minutes"],
                    "role": r["title"],
                }
                for r in rows
            ],
            "minutes": sum(r["minutes"] for r in rows),
            "period": period,
            "issued": _local_now()[:10],
        }
        for c in _db.certificates(
            where="volunteer_id = ? AND org_id = ? AND period = ? AND withdrawn_at IS NULL",
            where_args=[uid, org_id, period],
        ):
            old = _verified_snapshot(c) or {}  # one that no longer verifies is no match
            if _says_the_same(old, snapshot):
                return {"id": c.id, "created": False}
        since = (datetime.now(UTC) - timedelta(hours=24)).isoformat(timespec="seconds")
        (issued,) = _db.db.execute(
            "SELECT count(*) FROM certificate WHERE volunteer_id = ? AND issued_at > ?",
            [uid, since],
        ).fetchone()
        if issued >= CERTIFICATES_PER_DAY:
            raise CertificateLimit(
                f"You can issue {CERTIFICATES_PER_DAY} certificates a day. "
                "Try again tomorrow."
            )
        _db.db.execute(
            "UPDATE certificate SET withdrawn_at = ?, snapshot = NULL, signature = NULL "
            "WHERE volunteer_id = ? AND org_id = ? AND period = ? AND withdrawn_at IS NULL",
            [_now(), uid, org_id, period],
        )
        cert_id = secrets.token_urlsafe(16)
        _db.certificates.insert(
            id=cert_id,
            volunteer_id=uid,
            org_id=org_id,
            period=period,
            minutes=snapshot["minutes"],
            issued_at=_now(),
            snapshot=json.dumps(snapshot, sort_keys=True),
            signature=_signing.sign(snapshot, cert_id),
        )
    return {"id": cert_id, "created": True}


def _certificate(cert_id):
    """The certificate row, or None for an id that isn't one."""
    try:
        return _db.certificates[cert_id] if isinstance(cert_id, str) else None
    except NotFoundError:
        return None


def _verified_snapshot(c):
    """The snapshot of this certificate row when its signature still matches it, else None
    (withdrawn, tampered with, or signed with another key)."""
    if not c.snapshot or not c.signature:
        return None
    try:
        snapshot = json.loads(c.snapshot)
    except ValueError:
        return None
    return snapshot if _signing.verify(snapshot, c.id, c.signature) else None


def my_certificate(uid, cert_id):
    """A certificate this volunteer issued: {"id", "period", "minutes", "issued_at",
    "snapshot" (the dict), "signature", "code" (its first 16 characters, grouped), "genuine"
    (the signature still matches)}. PermissionError for anyone else's or an unknown id;
    LookupError for their own that was withdrawn."""
    c = _certificate(cert_id)
    if c is None or c.volunteer_id != uid:
        raise PermissionError("not yours")
    if c.withdrawn_at or not c.snapshot:
        raise LookupError("withdrawn")
    return {
        "id": c.id,
        "period": c.period,
        "minutes": c.minutes,
        "issued_at": c.issued_at,
        "snapshot": json.loads(c.snapshot),
        "signature": c.signature,
        "code": _signing.code(c.signature),
        "genuine": _verified_snapshot(c) is not None,
    }


def withdraw_certificate(uid, cert_id):
    """The volunteer withdraws their certificate: marked withdrawn and its snapshot and
    signature erased in the same transaction, as account deletion does, so the check link
    says only "withdrawn". Withdrawing again changes nothing. PermissionError for anyone
    else's or an unknown id."""
    with _db.db.conn:
        c = _certificate(cert_id)
        if c is None or c.volunteer_id != uid:
            raise PermissionError("not yours")
        _db.db.execute(
            "UPDATE certificate SET withdrawn_at = coalesce(withdrawn_at, ?), "
            "snapshot = NULL, signature = NULL WHERE id = ?",
            [_now(), c.id],
        )


def check_certificate(code):
    """What the public check link says about the certificate with this id:
    {"state": "unknown"}: not a record (no such id, a changed character, or a stored
        snapshot whose signature no longer matches: the same answer for all);
    {"state": "withdrawn"}: and nothing else;
    {"state": "genuine" or "changed", "volunteer", "org", "ein", "period", "minutes",
        "issued", "code"}: signed as issued; "changed" when that nonprofit has since
        corrected hours of the shifts that are on it (hours changed, or a shift no longer
        attended); shifts worked since are not on it and change nothing.
    Only what the certificate itself says: no shifts, no contact details."""
    c = _certificate(code)
    if c is None:
        return {"state": "unknown"}
    if c.withdrawn_at:
        return {"state": "withdrawn"}
    snapshot = _verified_snapshot(c)
    if snapshot is None:
        return {"state": "unknown"}
    # changed by a correction to a shift that is on the certificate: each one must still
    # be this volunteer's, attended, with the same confirmed minutes (so corrections that
    # cancel out in the total still count); a shift worked since is not on it
    shifts = snapshot["shifts"]
    marks = ",".join(
        "?" * len(shifts)
    )  # placeholders only: the ids are bound, not pasted
    now = {
        r["id"]: r["confirmed_minutes"]
        for r in _db.db.query(
            "SELECT s.id, s.confirmed_minutes FROM shift s JOIN match m ON m.id = s.match_id "
            f"WHERE s.status = 'completed' AND m.volunteer_id = ? AND s.id IN ({marks})",
            [c.volunteer_id, *(x["id"] for x in shifts)],
        )
    }
    same = all(now.get(x["id"]) == x["minutes"] for x in shifts)
    return {
        "state": "genuine" if same else "changed",
        "volunteer": snapshot["volunteer"],
        "org": snapshot["org"]["name"],
        "ein": snapshot["org"]["ein"],
        "period": snapshot["period"],
        "minutes": snapshot["minutes"],
        "issued": snapshot["issued"],
        "code": _signing.code(c.signature),
    }


def org_shifts(coordinator_uid):
    """{"upcoming", "to_mark", "marked"} for this coordinator's orgs only.

    to_mark: started and not yet marked. marked: marked within 7 days, "corrected"
    when their one correction is used. Rows carry the volunteer's name as volunteer_name gives it
    (BLOCKED_NAME under a block) and photo, whether the opening repeats weekly, whether the
    volunteer confirmed they're coming ("confirmed"), and "latest" when the row is its match's latest live shift (set only
    on rows in these lists).
    """
    now = _local_now()
    out = {"upcoming": [], "to_mark": [], "marked": []}
    cutoff = datetime.fromisoformat(_now()) - CORRECTION_WINDOW
    latest = {}
    for r in _db.db.query(
        _SHIFT_SELECT + "WHERE o.org_id IN "
        "(SELECT org_id FROM org_member WHERE user_id = ?) "
        "AND g.deactivated_at IS NULL "  # it can mark nothing any more
        "AND p.deleted_at IS NULL AND p.suspended_at IS NULL AND s.status != 'cancelled' "
        "ORDER BY s.starts_at, s.id",
        [coordinator_uid],
    ):
        row = {
            k: r[k]
            for k in (
                "id",
                "match_id",
                "starts_at",
                "duration_minutes",
                "confirmed_minutes",
                "claimed_minutes",
                "status",
                "title",
                "org",
            )
        }
        row["name"] = (
            BLOCKED_NAME
            if r["blocked"]
            else volunteer_name(
                r["display_name"], r["last_name"], r["match_status"] == "accepted"
            )
        )
        row["photo_key"] = None if r["blocked"] or r["stopped"] else r["photo_key"]
        row["weekly"] = r["recurrence"] == "weekly"
        row["confirmed"] = bool(r["confirmed_at"])
        if r["status"] == "scheduled":
            out["upcoming" if r["starts_at"] > now else "to_mark"].append(row)
        elif datetime.fromisoformat(r["marked_at"]) >= cutoff:
            row["corrected"] = bool(r["corrected_at"])
            out["marked"].append(row)
        # ordered by start, so the last live row of a match is its latest shift
        latest[r["match_id"]] = row
    for row in latest.values():
        row["latest"] = True
    return out


# message.sender_id of a line the app wrote, not a person: shown without a sender, and
# never the volunteer's turn to be answered (org_unanswered)
SYSTEM_SENDER = 0
MAX_MESSAGE = 2000


def chat_access(uid, match_id, write=False):
    """ "volunteer" or "coordinator": how this user takes part in the match's chat.

    PermissionError for anyone else, and for a match that never had a chat (pending,
    declined, or withdrawn before it was accepted). With write=True the match must be
    accepted: once it is withdrawn the history is read-only for both sides.
    """
    m, o = _match_and_opening(match_id)
    if m.volunteer_id == uid:
        role = "volunteer"
    elif o.org_id in coordinator_org_ids(uid):
        role = "coordinator"
    else:
        raise PermissionError("not part of this match")
    if m.status == "accepted" or (m.status == "withdrawn" and m.decided_at):
        if write and m.status != "accepted":
            raise PermissionError("this chat is read-only")
        if write and (
            _db.orgs[o.org_id].deactivated_at
            or _blocked_either(m.volunteer_id, o.org_id)
        ):
            raise PermissionError("this chat is read-only")
        return role
    raise PermissionError("no chat on this match")


def _first_name(name):
    parts = (name or "").split(maxsplit=1)
    return parts[0] if parts else "Volunteer"


# What an org sees for a volunteer after a block either way: no live field at all, so the
# volunteer can't keep changing what that org reads (their first name included)
BLOCKED_NAME = "Volunteer"


def volunteer_name(first, last, full=False):
    """What a nonprofit calls a volunteer: "Sam L." until it accepts them, "Sam Lee" once
    it has (full); just "Sam" when they gave no last name."""
    first, last = _first_name(first), (last or "").strip()
    initial = next((c for c in last if c.isalpha()), None)
    if not initial:
        return first
    return f"{first} {last}" if full else f"{first} {initial.upper()}."


def _message_row(msg, volunteer_id, names, blocked=False):
    """blocked: a block stands between the volunteer and the org, so the volunteer's
    messages carry BLOCKED_NAME, not their live (and still editable) first name."""
    if msg.sender_id == SYSTEM_SENDER:
        sender = ""
    elif msg.sender_id != volunteer_id:
        sender = names.get(msg.sender_id) or "Coordinator"
    else:
        sender = BLOCKED_NAME if blocked else _first_name(names.get(msg.sender_id))
    return {
        "id": msg.id,
        "sender_uid": msg.sender_id,
        "sender": sender,
        "body": msg.body,
        "created_at": msg.created_at,
    }


def _names(ids):
    return {i: p.display_name for i in ids if (p := get_profile(i))}


def send_message(uid, match_id, body):
    """Save a message from a participant of an accepted match and return it.

    ValueError for a non-string, an empty message, one over 2000 characters, or one
    holding a bidi control;
    PermissionError when this user may not write in this chat.
    """
    if not isinstance(body, str):
        raise ValueError("message must be text")  # noqa: TRY004
    body = body.strip()
    if not body or len(body) > MAX_MESSAGE:
        raise ValueError(f"message must be 1 to {MAX_MESSAGE} characters")
    if BIDI.search(body):  # a bidi control can make a message read as something else
        raise ValueError("message holds a character we can't show")
    chat_access(uid, match_id, write=True)
    msg = _db.messages.insert(
        match_id=match_id, sender_id=uid, body=body, created_at=_now()
    )
    m = _db.matches[match_id]
    return _message_row(msg, m.volunteer_id, _names([uid]), _match_blocked(m))


def list_messages(uid, match_id, limit=200):
    """The latest `limit` messages of the chat, oldest first."""
    chat_access(uid, match_id)
    m = _db.matches[match_id]
    rows = _db.messages(
        where="match_id = ?",
        where_args=[match_id],
        order_by="id DESC",
        limit=max(1, min(int(limit), 1000)),
    )[::-1]
    names = _names({r.sender_id for r in rows})
    blocked = _match_blocked(m)
    return [_message_row(r, m.volunteer_id, names, blocked) for r in rows]


def _match_blocked(m):
    """True when the org may no longer read the volunteer's name on a match: a block stands
    either way between them, or the org is deactivated."""
    org_id = _db.openings[m.opening_id].org_id
    return bool(_db.orgs[org_id].deactivated_at) or _blocked_either(
        m.volunteer_id, org_id
    )


def chat_header(uid, match_id):
    """What the chat page shows about the other side.

    The volunteer sees the org name and the contact name of the coordinator who accepted
    them; the coordinator sees the volunteer's name as volunteer_name gives it, and their
    photo when data.photo_for would serve it. Also whether the caller may still write,
    the org's face (_face), and while accepted the next shift. The opening's time and
    neighborhood, and for the coordinator the volunteer's general availability.
    """
    role = chat_access(uid, match_id)
    m = _db.matches[match_id]
    o = _db.openings[m.opening_id]
    the_org = _db.orgs[o.org_id]
    org = the_org.name
    photo = None
    availability = []
    if role == "volunteer":
        decider = get_profile(m.decided_by) if m.decided_by else None
        other = decider.display_name if decider and decider.display_name else org
    else:
        volunteer = get_profile(m.volunteer_id)
        # what photo_for hides hides the last name too, and so does a block with the
        # org of this match (photo_for looks at all of the coordinator's orgs)
        blocked = bool(volunteer) and _match_blocked(m)
        seen = (
            bool(volunteer)
            and not blocked
            and _sees_volunteer(get_profile(uid), volunteer.id)
        )
        other = (
            BLOCKED_NAME
            if blocked
            else volunteer_name(
                volunteer.display_name if volunteer else "",
                volunteer.last_name if seen else "",
                m.status == "accepted",
            )
        )
        if seen:
            photo = volunteer.photo_key
        if seen:  # the inbox's summary, never the days
            availability = _match.general_buckets(
                json.loads(volunteer.availability or "[]")
            )
    return {
        "role": role,
        "title": o.title,
        "org": org,
        "other": other,
        "photo_key": photo,  # the volunteer's, for the coordinator when they may see it
        "writable": m.status == "accepted",
        "duration_minutes": o.duration_minutes,  # the opening's shift length, if said
        # the opening's next time: the line when no shift is upcoming
        "starts_at": next_start(o.starts_at, o.recurrence, o.status),
        "neighborhood": o.neighborhood,
        "availability": availability,  # the volunteer's usual times, for the coordinator
        "shift": _next_shift(m.id) if m.status == "accepted" else None,
        "recurrence": o.recurrence,
        # accepted, its first shift held for the nonprofit's screening (decide)
        "screening_pending": m.status == "accepted" and m.screening_status == "pending",
        **_face(the_org, o),
    }


def active_causes():
    return [c for c in _db.causes(order_by="sort") if c.active]


def cause_labels(slugs):
    """The labels of cause slugs, active or not."""
    labels = {c.slug: c.label for c in _db.causes()}
    return [labels.get(s, s) for s in slugs]


def get_or_create_volunteer(phone):
    """Profile id for this E.164 phone, creating a volunteer profile on first sign-in."""
    where = {"where": "phone = ? AND deleted_at IS NULL", "where_args": [phone]}
    if found := _db.profiles(**where):
        return found[0].id
    # A number whose deleted account had a block, a report or a suspension against it comes
    # back with them: suspended stays suspended, org blocks apply to the new profile.
    kept = _db.retained_phones(where="hash = ?", where_args=[_phone_hash(phone)])
    try:
        with _db.db.conn:
            uid = _db.profiles.insert(
                _db.Profile(
                    role="volunteer",
                    phone=phone,
                    session_version=1,
                    created_at=_now(),
                    suspended_at=_now() if kept and kept[0].suspended else None,
                )
            ).id
            for blocker_id, org_id in json.loads(kept[0].blocks_json) if kept else []:
                _add_block(
                    blocker_id=blocker_id, blocked_user_id=uid, blocked_org_id=org_id
                )
        return uid
    except apsw.ConstraintError:  # a concurrent first sign-in won the race
        return _db.profiles(**where)[0].id


def volunteer_for_identity(claims, trusted=True, channel=""):
    """Profile id for this provider sign-in (app/oauth.py Claims), creating a volunteer on
    the first one: no phone, the provider's verified email, the given name as first name.
    An identity whose profile was deleted reads as absent. A suspended profile's id is
    returned too: get_profile is None for it, and the caller refuses the sign-in. As with
    a phone, a deleted account's suspension and org blocks on this identity come back, and
    so do those on its verified address: a mailbox a suspended account holds, live or
    deleted (mailbox_suspended), gives a suspended profile, whichever way in it used.

    One address, one account: a first sign-in by one way joins the volunteer who already
    holds its exact address by another (address_holder), and the identity is attached to
    them, so the emailed link and Google or Apple open the same profile. Only proven
    addresses join (the emailed link's, a provider's that it hosts: _authority), never the
    profile's typed email. Nothing joins when the address's mailbox is suspended: that is
    refused as before. Each sign-in by an existing identity refreshes its stored address
    from the claims. trusted: False when the provider's "verified" means nothing (the fake
    on a preview takes any typed email); such an identity neither joins nor is joined.
    channel: the sign-up link's (choices.CHANNELS), kept on a new profile only."""
    where = {
        "where": "provider = ? AND subject = ?",
        "where_args": [claims.provider, claims.subject],
    }
    kept = _retained_identity(claims)
    mailbox = _mailbox_of(claims)
    suspended = (kept and kept.suspended) or (
        claims.email and mailbox_suspended(claims.email)
    )
    address = _proven_address(claims) if trusted else None
    # onboarding's check on the first name: a name that fails it is dropped, not kept
    name = " ".join(claims.given_name.split())[:80]
    try:
        with _db.db.conn:
            for found in _db.identities(**where):
                live = "id = ? AND deleted_at IS NULL"
                if _db.profiles.count_where(live, [found.user_id]):
                    # the address as the provider vouches for it now: a renamed account's
                    # old address, which its mailbox's next holder may prove, holds nothing
                    _db.identities.update(
                        id=found.id,
                        email=claims.email,
                        authoritative=_authority(claims, trusted),
                    )
                    if address and any(
                        h != found.user_id for h in _address_holders(address)
                    ):
                        _warn_duplicates(claims.provider, found.user_id, address)
                    return found.user_id
                _db.identities.delete(found.id)  # a deleted account's: never signs in
            joined = (
                address_holder(address, claims.provider)
                if address and not suspended
                else None
            )
            if joined:
                if _db.profiles[joined].suspended_at:  # mailbox_suspended above sees
                    return joined  # it too; refused by the caller, nothing attached
                _insert_identity(joined, claims, trusted)
                _reapply_blocks(joined, kept)
                _reapply_blocks(joined, mailbox)
                return joined
            uid = _db.profiles.insert(
                _db.Profile(
                    role="volunteer",
                    phone=None,
                    email=claims.email,
                    display_name=name if name and not hidden_chars(name) else None,
                    heard_from=channel if channel in CHANNELS else None,
                    session_version=1,
                    created_at=_now(),
                    suspended_at=_now() if suspended else None,
                )
            ).id
            _insert_identity(uid, claims, trusted)
            _reapply_blocks(uid, kept)
            _reapply_blocks(uid, mailbox)
    except apsw.ConstraintError:  # a concurrent first sign-in won the race
        return _db.identities(**where)[0].user_id
    return uid


# identity.authoritative: HOLDER, the address may hold an account that another way in
# joins; JOINER, it proves the mailbox now (it may join into one) but holds none
HOLDER, JOINER = 1, 2


def _authority(claims, trusted=True):
    """identity.authoritative for this sign-in. HOLDER: the emailed link reached the
    mailbox, or Google or Apple runs it (Gmail, iCloud: oauth.authoritative by the address
    alone). JOINER: Google vouches only as a Workspace's (hd is the address's domain),
    which proves the mailbox is the signer's now, but the Workspace may hand the address
    to someone else later, while Google keeps it on the old account. 0 for any other
    address (a provider keeps it "verified" after the mailbox moves on), an unverified
    one, and an untrusted provider's."""
    from app import oauth  # app.oauth imports app.auth, which imports this module

    if not (trusted and claims.email_verified):
        return 0
    if claims.provider == EMAIL_SIGN_IN:
        return HOLDER
    if oauth.authoritative(dataclasses.replace(claims, hosted_domain="")):
        return HOLDER
    return JOINER if oauth.authoritative(claims) else 0


def _proven_address(claims):
    """The exact lowercased address this sign-in proves, which it may join on, else None:
    verified, ASCII before lowercasing (SQLite's lower() and Python's agree only there,
    and Python turns the Kelvin sign into a "k") and a HOLDER's or a JOINER's."""
    raw = claims.email.strip()
    if not (raw and raw.isascii() and _authority(claims)):
        return None
    return raw.lower()


def _address_holders(email):
    """Ids of the live volunteers (suspended ones too) holding this exact lowercased
    address as a proven way in: an emailed link's identity, or a Google or Apple one whose
    provider runs the mailbox (identity.authoritative HOLDER; never a Workspace's JOINER).
    Exact, not forms.abuse_key: a +tag is another account. Never profile.email, which
    anyone can type in Me."""
    rows = _db.db.q(
        "SELECT DISTINCT i.user_id FROM identity i JOIN profile p ON p.id = i.user_id "
        "WHERE p.deleted_at IS NULL AND p.role = 'volunteer' AND ("
        "(i.provider = ? AND i.subject = ?) OR "
        "(i.provider != ? AND i.authoritative = ? AND lower(i.email) = ?)"
        ") ORDER BY i.user_id",
        [EMAIL_SIGN_IN, email, EMAIL_SIGN_IN, HOLDER, email],
    )
    return [r["user_id"] for r in rows]


def address_holder(email, provider):
    """The volunteer a first sign-in by `provider` with this proven address joins: the one
    live profile holding it (_address_holders), when it has no account of this provider
    yet (never two of one provider, as Me's Connect keeps it). None otherwise; two holders
    (accounts made before joining existed) are logged and neither is joined."""
    holders = _address_holders(email)
    if len(holders) > 1:
        _warn_duplicates(provider, None, email)
        return None
    if not holders:
        return None
    (uid,) = holders
    has_one = _db.identities.count_where(
        "user_id = ? AND provider = ?", [uid, provider]
    )
    return None if has_one else uid


def volunteer_holds_address(email):
    """True when a live volunteer (suspended ones too) signs in with this exact address
    (_address_holders: an emailed link's identity, or a Google or Apple one whose provider
    runs the mailbox). Made a coordinator's or an admin's, it would get staff links from
    then on (volunteer_link_kind), so add_coordinator, add_admin and approve_claim ask
    first (_gives_volunteer_staff_links). A +tag is another address, and an emailed link
    to it stays the volunteer's."""
    email = email.strip().lower()
    return email.isascii() and bool(_address_holders(email))


def _gives_volunteer_staff_links(email):
    """Making this address a coordinator's or an admin's would send a volunteer who signs
    in with it staff links: they hold it, and it doesn't already get the staff link."""
    return (
        volunteer_holds_address(email) and not staff_by_email(email.strip().lower())[0]
    )


class VolunteerAddress(ValueError):
    """add_coordinator or add_admin without allow_volunteer, for an address a volunteer
    signs in with (_gives_volunteer_staff_links): the text is volunteer_address_warning."""


def volunteer_address_warning(role):
    """What an admin reads before a volunteer's sign-in address becomes a `role`'s."""
    return (
        "This person already volunteers on Causematch with this address. Making it a "
        f"{role} sign-in sends every emailed sign-in link for it to the {role} side, so "
        "they'd reach their volunteer account only by signing in with Google or Apple, "
        "if they've connected one."
    )


def _warn_duplicates(provider, uid, email):
    """Several live volunteers hold one address: an operator merges or suspends them by
    hand (docs/ADMIN_GUIDE.md). Logs profile ids, never the address."""
    log.warning(
        "volunteers %s share a sign-in address; a %s sign-in %s",
        ",".join(map(str, _address_holders(email))),
        provider,
        f"signed in to {uid} by its own identity" if uid else "joined neither",
    )


def _mailbox_of(claims):
    """The kept hash of a Google or Apple sign-in's verified address, whose org blocks
    follow it (an emailed link's own identity hash is already that address's)."""
    if claims.provider == EMAIL_SIGN_IN or not claims.email:
        return None
    return _retained_mailbox(claims.email)


def _insert_identity(uid, claims, trusted=True):
    _db.identities.insert(
        _db.Identity(
            user_id=uid,
            provider=claims.provider,
            subject=claims.subject,
            email=claims.email,
            created_at=_now(),
            authoritative=_authority(claims, trusted),
        )
    )


def _reapply_blocks(uid, kept):
    for blocker_id, org_id in json.loads(kept.blocks_json) if kept else []:
        _add_block(blocker_id=blocker_id, blocked_user_id=uid, blocked_org_id=org_id)


def identities_of(uid):
    """{provider: email} of the provider sign-ins connected to this profile."""
    return {
        i.provider: i.email
        for i in _db.identities(where="user_id = ?", where_args=[uid])
    }


def link_identity(uid, claims, trusted=True):
    """Connect a provider sign-in to this signed-in volunteer (Me, Connect). None when
    connected (or it already was), else why not: "taken" when the identity is on another
    live profile (the unique index decides a race), "other" when this profile already has
    another account of this provider, "refused" when the profile isn't a live volunteer or
    a deleted account suspended with this identity left its hash, or a suspended account
    holds its verified address (mailbox_suspended), or a coordinator or admin does
    (staff_mailbox: one address, one role). "taken" too when another live volunteer holds
    its proven address (address_holder): one address, one account. A deleted account's org
    blocks on it or on that address apply to this profile, as at a sign-up. trusted: as at
    volunteer_for_identity."""
    kept = _retained_identity(claims)
    if (kept and kept.suspended) or (
        claims.email
        and (mailbox_suspended(claims.email) or staff_mailbox(claims.email))
    ):
        return "refused"
    mailbox = _mailbox_of(claims)
    where = "provider = ? AND subject = ?"
    try:
        with _db.db.conn:
            args = [claims.provider, claims.subject]
            for found in _db.identities(where=where, where_args=args):
                if found.user_id == uid:
                    return None
                live = "id = ? AND deleted_at IS NULL"
                if _db.profiles.count_where(live, [found.user_id]):
                    return "taken"
                _db.identities.delete(found.id)  # a deleted account's
            mine = "user_id = ? AND provider = ?"
            if _db.identities.count_where(mine, [uid, claims.provider]):
                return "other"
            address = _proven_address(claims) if trusted else None
            if address and any(h != uid for h in _address_holders(address)):
                return "taken"
            p = get_profile(uid)
            if p is None or p.role != "volunteer":
                return "refused"
            _insert_identity(uid, claims, trusted)
            _reapply_blocks(uid, kept)
            _reapply_blocks(uid, mailbox)
    except apsw.ConstraintError:
        return "taken"
    return None


def unlink_identity(uid, provider, working_providers):
    """Disconnect this profile's sign-in with `provider`. False, and nothing changed, when
    it is the last way in that works: another identity only counts when its provider is in
    `working_providers` (configured, or the emailed link). The check and the delete are one
    statement, so two disconnects at once can't both pass.
    When a block, an open or actioned report or a suspension stands against this profile,
    or it is a student's, the disconnected identity's hash (a student's address's too) is
    kept, as at a deletion (_retain), so signing in with it again, as a new profile or on
    another, brings them back. Nobody is signed out
    here: the route does that (routes/oauth.py)."""
    with _db.db.conn:
        mine = "user_id = ? AND provider = ?"
        gone = _db.identities(where=mine, where_args=[uid, provider])
        if not gone:
            return True  # nothing to disconnect
        working = ",".join("?" * len(working_providers))
        _db.db.execute(
            "DELETE FROM identity WHERE user_id = ? AND provider = ? AND EXISTS ("
            "SELECT 1 FROM identity WHERE user_id = ? AND provider != ?"
            f" AND provider IN ({working}))",
            [uid, provider, uid, provider] + list(working_providers),
        )
        if _db.db.conn.changes() != 1:
            return False
        suspended = bool(_db.profiles[uid].suspended_at)
        for i in gone:
            _retain_identity(uid, i.provider, i.subject, suspended)
            # a student's address too, as at a deletion: no adult account by its link
            if i.provider != EMAIL_SIGN_IN and i.email and teen_of(uid):
                _retain_identity(uid, EMAIL_SIGN_IN, i.email, suspended)
        return True


def phone_suspended(phone):
    """True when a live profile holds this number and an admin suspended it."""
    return bool(
        _db.profiles.count_where(
            "phone = ? AND deleted_at IS NULL AND suspended_at IS NOT NULL", [phone]
        )
    )


def add_volunteer_phone(uid, phone):
    """Give a volunteer without a number the one they just verified (Me's add-a-number).
    None when saved, else why not: "taken" when another live profile holds it (the unique
    index decides, so a race can't give two profiles one number), "refused" when a deleted
    account suspended with it left its hash, or the profile already has a number. A deleted
    account's org blocks on the number apply to this profile, as at a phone sign-up."""
    kept = _db.retained_phones(where="hash = ?", where_args=[_phone_hash(phone)])
    if kept and kept[0].suspended:
        return "refused"
    try:
        with _db.db.conn:
            _db.db.execute(
                "UPDATE profile SET phone = ? WHERE id = ? AND role = 'volunteer' "
                "AND coalesce(phone, '') = '' AND deleted_at IS NULL",
                [phone, uid],
            )
            if _db.db.conn.changes() != 1:
                return "refused"
            for blocker_id, org_id in json.loads(kept[0].blocks_json) if kept else []:
                _add_block(
                    blocker_id=blocker_id, blocked_user_id=uid, blocked_org_id=org_id
                )
    except apsw.ConstraintError:
        return "taken"
    return None


def sign_out_everywhere(uid):
    """Invalidate every session cookie this profile holds."""
    _db.profiles.update(
        id=uid, session_version=(_db.profiles[uid].session_version or 1) + 1
    )


def get_profile(uid):
    try:
        p = _db.profiles[uid]
    except NotFoundError:
        return None
    return None if p.deleted_at or p.suspended_at else p


# --- students: 14 to 17, with a parent's or guardian's yes ----------------------------


class NeedsParent(LookupError):
    """A like from a student whose parent or guardian hasn't agreed (or took it back)."""


def teen_of(uid):
    """The student's Teen row, or None for an adult. The limits it brings never depend on
    config.teens_on: turning that off must not turn a student into an adult."""
    rows = _db.teens(where="user_id = ?", where_args=[uid])
    return rows[0] if rows else None


def _youngest(teen):
    """The youngest age in the student's group; 0, which nothing welcomes, for a group
    this release doesn't know."""
    return next((n for k, _, n in AGE_GROUPS if k == teen.age_group), 0)


def may_like(uid):
    """Adults always; a student while students are on and their parent's yes stands."""
    teen = teen_of(uid)
    return teen is None or (teens_on() and teen.status == "agreed")


def _opening_ages():
    return {a.opening_id: a.min_age for a in _db.opening_ages()}


def min_age(opening_id):
    return _opening_ages().get(opening_id, ADULT)


def _age_ok(volunteer_id, opening_id):
    """Whether this volunteer may be accepted on, or booked by, this opening now."""
    teen = teen_of(volunteer_id)
    return teen is None or (
        may_like(volunteer_id) and min_age(opening_id) <= _youngest(teen)
    )


def _set_min_age(coordinator_uid, opening_id, age):
    """ValueError for an age that isn't offered, one under ADULT while students are off,
    or one that would leave out a student who already liked the opening."""
    was = min_age(opening_id)
    if age == was:
        return
    if age not in dict(MIN_AGES) or (age < ADULT and not teens_on()):
        raise ValueError("Please choose a minimum age from the list.")
    if any(
        (t := teen_of(m.volunteer_id)) and _youngest(t) < age
        for m in _db.matches(  # not a blocked student's like: the nonprofit never sees it
            where="opening_id = ? AND status IN ('pending', 'accepted') "
            "AND NOT coalesce(org_blind, 0)",
            where_args=[opening_id],
        )
    ):
        raise ValueError(
            "A student under that age is waiting or matched here, so the minimum age "
            "can't go up. Decline or finish with them first, or post a new opening."
        )
    _db.db.execute("DELETE FROM opening_age WHERE opening_id = ?", [opening_id])
    if age < ADULT:
        _db.opening_ages.insert(
            _db.OpeningAge(
                opening_id=opening_id,
                min_age=age,
                set_by=coordinator_uid,
                set_at=_now(),
            )
        )


def _parent_address(uid, email):
    """The parent's address as stored; ValueError when it is the student's own mailbox
    (a +tag or Gmail's dots are the same one)."""
    email = email.strip().lower()
    own = {(_db.profiles[uid].email or "").lower()} | {
        (i.email or "").lower()
        for i in _db.identities(where="user_id = ?", where_args=[uid])
    }
    if abuse_key(email) in {abuse_key(e) for e in own if e}:
        raise ValueError(
            "That's your own email. Please give your parent's or guardian's."
        )
    return email


# Kept in a hash's reason when a student whose parent said no deletes the account
NO_FROM_PARENT = "parent"
PARENT_SAID_NO = (
    "A parent or guardian said no to an account with this sign-in, so we can't open a new "
    "one. If that changed, please ask them to write to us."
)


# ... and when any student does: that sign-in can't then open an adult's account
WAS_STUDENT = "student"
STUDENT_MARKS = {NO_FROM_PARENT, WAS_STUDENT}
# the youngest student (14) is 18 by then, so the mark is dropped (forget_grown_students)
STUDENT_MARK_KEPT = timedelta(days=4 * 365 + 1)


def _student_refusal(uid, as_adult):
    """Why this sign-in can't open an account, as a student or (as_adult) an adult; None
    when it can. One mailbox, one student account: a second one, under a +tag say, would
    leave the parent's answer behind. And deleting a student account must not undo a
    parent's no, or make an adult."""
    kept = _student_marks(uid)
    if NO_FROM_PARENT in kept:
        return PARENT_SAID_NO
    if WAS_STUDENT in kept and as_adult:
        return (
            "This sign-in had a student account, so it can't open one for an adult yet. "
            f"If you're 18 now, write to {contact_email()}."
        )
    if _student_mailboxes() & _mailboxes_of(uid):
        return (
            "This email already has a student account. Sign in with the address you used "
            f"for it. If you're 18 now, write to {contact_email()}."
        )
    return None


def _mailboxes_of(uid):
    """The mailboxes (forms.abuse_key) of the addresses this profile signs in with."""
    return {
        abuse_key(i.email)
        for i in _db.identities(where="user_id = ?", where_args=[uid])
        if i.email
    }


def _student_mailboxes():
    """The mailboxes of every live student account."""
    return {
        abuse_key(r["email"])
        for r in _db.db.q(
            "SELECT i.email FROM identity i JOIN teen t ON t.user_id = i.user_id "
            "WHERE coalesce(i.email, '') != ''"
        )
    }


def student_turned_18(admin_uid, email):
    """An admin lifts a student's limits from this address's account, once the person wrote
    that they are 18: the live account becomes an adult's and the parent's details are
    erased; a deleted one's marks go, so the sign-in opens an account again. LookupError
    when the address has neither. Admin only."""
    _admin(admin_uid)
    key = abuse_key(email)
    with _db.db.conn:
        live = [t.user_id for t in _db.teens() if key in _mailboxes_of(t.user_id)]
        for uid in live:
            _db.db.execute("DELETE FROM teen WHERE user_id = ?", [uid])
            _drop_saved(uid)
            _db.profiles.update(id=uid, adult_attested=True)
            _unmark_student(uid)  # a sign-in they disconnected (unlink_identity)
        kept = _retained_mailbox(email)
        marked = bool(kept and STUDENT_MARKS & set(kept.reason.split(", ")))
        if marked:
            _unmark_student(kept.profile_id)
        if not (live or marked):
            raise LookupError("no student account with that address")


def forget_grown_students():
    """Drop the marks of student accounts deleted STUDENT_MARK_KEPT ago; a parent's no
    lapses with them. How many accounts."""
    cutoff = (datetime.now(UTC) - STUDENT_MARK_KEPT).isoformat(timespec="seconds")
    grown = {
        r["profile_id"]
        for table in RETAINED
        for r in _db.db.q(
            f"SELECT profile_id, reason FROM {table} WHERE created_at < ?", [cutoff]
        )
        if STUDENT_MARKS & set(r["reason"].split(", "))
    }
    with _db.db.conn:
        for uid in grown:
            _unmark_student(uid)
    return len(grown)


def _unmark_student(uid):
    """Take the student marks off the hashes kept of deleted profile `uid`, and drop the
    hashes nothing else needs."""
    for table in RETAINED:
        for row in _db.db.q(
            f"SELECT hash, reason FROM {table} WHERE profile_id = ?", [uid]
        ):
            left = [x for x in row["reason"].split(", ") if x not in STUDENT_MARKS]
            _db.db.execute(
                f"UPDATE {table} SET reason = ? WHERE hash = ?",
                [", ".join(left), row["hash"]],
            )
    _refresh_retained(uid)


def _student_marks(uid):
    """STUDENT_MARKS kept of deleted accounts that had this profile's sign-ins."""
    p = _db.profiles[uid]
    hashes = [_phone_hash(p.phone)] if p.phone else []
    for i in _db.identities(where="user_id = ?", where_args=[uid]):
        hashes.append(_identity_hash(i.provider, i.subject))
        if i.email:
            hashes.append(_identity_hash(EMAIL_SIGN_IN, i.email))
    marks = ",".join("?" * len(hashes))
    return STUDENT_MARKS & {
        reason
        for table in RETAINED
        for r in _db.db.q(f"SELECT reason FROM {table} WHERE hash IN ({marks})", hashes)
        for reason in r["reason"].split(", ")
    }


def _add_teen(uid, age_group, parent_email):
    if not teens_on() or age_group not in {k for k, _, _ in AGE_GROUPS}:
        raise ValueError("Please choose your age group.")
    _db.teens.insert(
        _db.Teen(
            user_id=uid,
            age_group=age_group,
            parent_email=_parent_address(uid, parent_email),
            status="waiting",
            nonce=secrets.token_urlsafe(16),
            asked_at=_now(),
        )
    )


def correct_parent(uid, email):
    """The student corrects the address while nobody has answered; the old link ends.
    ValueError once a parent said no or withdrew: only that parent can change it, or a
    student could look for an inbox that says yes."""
    with _db.db.conn:
        teen = teen_of(uid)
        if teen is None:
            raise PermissionError("not a student")
        if teen.status != "waiting":
            raise ValueError("Your parent or guardian has already answered.")
        _db.teens.update(
            user_id=uid,
            parent_email=_parent_address(uid, email),
            nonce=secrets.token_urlsafe(16),
            asked_at=_now(),
        )
        # a reminder the old address refused was never sent: the new one may get it
        _db.notifications.delete_where(
            "key = ? AND status IN ('failed', 'deferred')", [f"parent-ask:{uid}"]
        )


def parent_asked(uid):
    """The student sent the link again: the reminder counts its days from now."""
    with _db.db.conn:
        _db.db.execute(
            "UPDATE teen SET asked_at = ? WHERE user_id = ? AND status = 'waiting'",
            [_now(), uid],
        )


REMIND_PARENT_AFTER = timedelta(days=3)
REMIND_PARENT_UNTIL = timedelta(days=14)  # past it, a late reminder would be a surprise


def parents_to_remind():
    """The students whose parent was asked REMIND_PARENT_AFTER ago or more, hasn't
    answered and got no reminder yet (notify.remind_parent, once per student)."""
    if not teens_on():
        return []
    now = datetime.now(UTC)
    return [
        r["user_id"]
        for r in _db.db.q(
            "SELECT t.user_id FROM teen t WHERE t.status = 'waiting' "
            "AND t.asked_at BETWEEN ? AND ? AND NOT EXISTS (SELECT 1 FROM notification n "
            "WHERE n.key = 'parent-ask:' || t.user_id AND n.status IN ('sent', 'unknown')) "
            "ORDER BY t.asked_at",
            [
                (now - after).isoformat(timespec="seconds")
                for after in (REMIND_PARENT_UNTIL, REMIND_PARENT_AFTER)
            ],
        )
        if get_profile(r["user_id"])
    ]


def _parent_mac(teen):
    msg = f"parent:{teen.user_id}:{teen.nonce}".encode()
    return hmac.new(phone_hash_key().encode(), msg, hashlib.sha256).hexdigest()


def parent_key(uid):
    """The signed key of the parent's link, "<uid>-<HMAC>". Only ever emailed to them."""
    return _key_of(teen_of(uid))


def _key_of(teen):
    return f"{teen.user_id}-{_parent_mac(teen)}"


def parent_to_ask(uid):
    """(email, key of the link) of a parent who hasn't answered, else None. From one read:
    an address the student just corrected never gets the new address's link."""
    teen = teen_of(uid)
    if not teens_on() or not teen or teen.status != "waiting" or not get_profile(uid):
        return None
    return teen.parent_email, _key_of(teen)


def parent_reminded(uid):
    return was_told(f"parent-ask:{uid}")


def _teen_by_key(key):
    uid, _, mac = key.partition("-")
    if not (uid.isascii() and uid.isdigit() and len(uid) < 19):
        return None
    teen = teen_of(int(uid))
    if not teen or not hmac.compare_digest(mac.encode(), _parent_mac(teen).encode()):
        return None
    return teen if get_profile(teen.user_id) else None


def parent_view(key):
    """{"uid", "name", "age", "status", "likes"} for the parent's page; None for a bad
    link. likes: the saved likes a yes would send now, as (title, org), without the date
    or place: nobody has proved yet that this inbox is a parent's."""
    teen = _teen_by_key(key)
    return teen and {
        "uid": teen.user_id,
        "name": _db.profiles[teen.user_id].display_name,
        "age": next((v for k, v, _ in AGE_GROUPS if k == teen.age_group), ""),
        "status": teen.status,
        "likes": [
            (s["title"], s["org"]) for s in saved_likes(teen.user_id) if s["open"]
        ],
    }


MAX_SAVED_LIKES = 5
SAVED_LIKE_DAYS = 60  # then a like nobody's parent answered is forgotten


def _saved(uid):
    """The saved likes of a student whose parent hasn't answered. Any other row is a
    leftover (a release that didn't know the table answered meanwhile) and counts for
    nothing."""
    teen = teen_of(uid)
    if teen is None or teen.status != "waiting":
        return []
    return _db.saved_likes(
        where="volunteer_id = ?", where_args=[uid], order_by="created_at, opening_id"
    )


def _drop_saved(uid):
    _db.db.execute("DELETE FROM saved_like WHERE volunteer_id = ?", [uid])


def _waits(uid):
    """The openings saved for the date they still have: off the student's deck. One that
    moved comes back to it, to be liked again on its new date."""
    return {
        s.opening_id
        for s in _saved(uid)
        if _db.openings.count_where(
            "id = ? AND starts_at = ?", [s.opening_id, s.starts_at]
        )
    }


def _sendable(uid):
    """Which saved openings a parent's yes would send now: on the date the student saw, and
    by the deck's own rules."""
    waits = _waits(uid)
    if not waits:
        return waits
    drawn = _deck_openings(uid, p=_open_prefs(), saved_too=True)
    return waits & {o.id for o, *_ in drawn}


def save_like(uid, opening_id):
    """Keep a student's like until their parent answers (parent_agree sends it). Saving it
    twice changes nothing. False unless they wait for a parent; LookupError when the
    opening isn't one they could like; ValueError past MAX_SAVED_LIKES."""
    with _db.db.conn:
        teen = teen_of(uid)
        if not teens_on() or teen is None or teen.status != "waiting":
            return False
        if opening_id in _waits(uid):
            return True
        remove_saved_like(uid, opening_id)  # saved for a date it no longer has
        # asked for by name: an earlier pass gives way, as in _swipe
        _db.swipes.delete_where(
            "volunteer_id = ? AND opening_id = ? AND NOT liked", [uid, opening_id]
        )
        if opening_id not in {o.id for o, *_ in _deck_openings(uid, p=_open_prefs())}:
            raise LookupError("no such opening")
        if len(_saved(uid)) >= MAX_SAVED_LIKES:
            raise ValueError("too many saved likes")
        _db.saved_likes.insert(
            _db.SavedLike(
                volunteer_id=uid,
                opening_id=opening_id,
                starts_at=_db.openings[opening_id].starts_at,
                created_at=_now(),
            )
        )
    return True


def saved_likes(uid):
    """The student's own saved likes, oldest first: [{"id" (the opening's), "title", "org",
    "starts_at", "duration_minutes", "neighborhood", "open"}]. open: whether a yes would
    send it now (_sendable)."""
    out, ready = [], _sendable(uid)
    for s in _saved(uid):
        rows = _db.openings(where="id = ?", where_args=[s.opening_id])
        if not rows:
            continue
        o = rows[0]
        out.append(
            {
                "id": o.id,
                "title": o.title,
                "org": _db.orgs[o.org_id].name,
                "starts_at": next_start(o.starts_at, o.recurrence),
                "duration_minutes": o.duration_minutes,
                "neighborhood": o.neighborhood,
                "open": o.id in ready,
            }
        )
    return out


def remove_saved_like(uid, opening_id):
    """The student takes a saved like back; its card returns to their deck."""
    if not _is_id(opening_id):
        return
    _db.saved_likes.delete_where(
        "volunteer_id = ? AND opening_id = ?", [uid, opening_id]
    )


def drop_old_saved_likes():
    """Saved likes no parent answered in SAVED_LIKE_DAYS go (the hourly task)."""
    cutoff = datetime.now(UTC) - timedelta(days=SAVED_LIKE_DAYS)
    _db.saved_likes.delete_where(
        "created_at < ?", [cutoff.isoformat(timespec="seconds")]
    )


def _send_saved(uid, saved, ready):
    """Turn these saved likes into likes, now that the parent agreed, by the deck's own
    rules. {"sent": [Match], "missed": [title]}: missed ones closed or changed since."""
    sent, missed = [], []
    for s in saved:
        try:
            if s.opening_id not in ready:
                raise LookupError("closed or changed")
            m, created = _swipe(uid, s.opening_id, True, chosen=True)
        except (LookupError, CallPosted):
            missed += [
                o.title for o in _db.openings(where="id = ?", where_args=[s.opening_id])
            ]
        else:
            sent += [m] if created else []
    return {"sent": sent, "missed": missed}


def parent_agree(key, name):
    """The parent or guardian agrees, under the name they typed, and the likes their child
    saved go out (_send_saved's answer, for the notices). None for a bad link, or while
    students are off."""
    news = {"sent": [], "missed": []}
    with _db.db.conn:
        teen = _teen_by_key(key)
        if teen is None or not teens_on():
            return None
        if teen.status != "agreed":
            # read while they still wait: after a no there is nothing to send
            saved, ready = _saved(teen.user_id), _sendable(teen.user_id)
            _drop_saved(teen.user_id)
            _db.teens.update(
                user_id=teen.user_id,
                status="agreed",
                parent_name=name,
                decided_at=_now(),
            )
            news = _send_saved(teen.user_id, saved, ready)
    return news


def orgs_asked(uid):
    """The names of the nonprofits this volunteer's likes and matches are with now."""
    return [
        r["name"]
        for r in _db.db.q(
            "SELECT DISTINCT g.name FROM match m JOIN opening o ON o.id = m.opening_id "
            "JOIN org g ON g.id = o.org_id WHERE m.volunteer_id = ? "
            "AND m.status IN ('pending', 'accepted') ORDER BY g.name",
            [uid],
        )
    ]


def parent_stop(key):
    """The parent says no, or takes their yes back: saved likes go unsent, every pending
    and accepted match ends and its upcoming shifts are cancelled, at once. [(match id, its status before)] for
    the notices, or None for a bad link."""
    with _db.db.conn:
        teen = _teen_by_key(key)
        if teen is None:
            return None
        _drop_saved(teen.user_id)
        ended = _db.matches(
            where="volunteer_id = ? AND status IN ('pending', 'accepted')",
            where_args=[teen.user_id],
        )
        for m in ended:
            _end_match(m, teen.user_id, "withdrawn")
        if teen.status not in ("refused", "withdrawn"):
            _db.teens.update(
                user_id=teen.user_id,
                status="withdrawn" if teen.status == "agreed" else "refused",
                decided_at=_now(),
            )
    return [(m.id, m.status) for m in ended]


def parent_contact(uid):
    """(email, key of the link) of a student's parent once they agreed, else None."""
    teen = teen_of(uid)
    if not teen or teen.status != "agreed" or not get_profile(uid):
        return None
    return teen.parent_email, parent_key(uid)


def parent_shift_news(uid):
    """[{"id", "starts_at", "status", "org", "opening", "neighborhood",
    "meeting_place"}] of the student's
    shifts still ahead, booked and cancelled: what notify tells the parent, once each."""
    return _db.db.q(
        "SELECT h.id, h.starts_at, h.status, g.name AS org, o.title AS opening, "
        "o.neighborhood, o.meeting_place FROM shift h JOIN match m ON m.id = h.match_id "
        "JOIN opening o ON o.id = m.opening_id JOIN org g ON g.id = o.org_id "
        "WHERE m.volunteer_id = ? AND h.starts_at > ? "
        "AND h.status IN ('scheduled', 'cancelled') ORDER BY h.starts_at",
        [uid, _local_now()],
    )


def students_with_parent():
    """The ids of the students whose parent agreed (the hourly sweep's)."""
    return [t.user_id for t in _db.teens(where="status = 'agreed'")]


def was_told(key):
    """Whether the notice `key` went out (or may have: a timeout)."""
    return bool(
        _db.notifications.count_where(
            "key = ? AND status IN ('sent', 'unknown')", [key]
        )
    )


def report_student(admin_uid, report_id):
    """The student an open report is about, or None."""
    _admin(admin_uid)
    rows = _db.reports(where="id = ? AND status = 'open'", where_args=[report_id])
    uid = rows[0].target_user_id if rows else None
    return uid if uid and teen_of(uid) else None


def save_onboarding(
    uid,
    *,
    display_name,
    email="",
    neighborhood="",
    lat,
    lon,
    radius_km,
    causes,
    other_causes="",
    availability=(),
    skills=(),
    volunteered_last_year="",
    frequency="",
    heard_from="",
    cause_prefs=None,
    place=None,
    last_name="",
    verified_hours="",
    teen=None,
):
    """teen: (age group, parent's email) of a 14 to 17 year old, who then waits for the
    parent's yes; None attests an adult. cause_prefs: {slug: love|open|no} (default: causes, all loved). place: the Home
    place (label, lat, lon, area, mode, max_minutes), saved as the volunteer's first place;
    without one, the profile's lat, lon and radius_km read as Home.
    True when this signed them up, False when they already were (sent twice)."""
    rated = (
        cause_prefs if cause_prefs is not None else dict.fromkeys(causes, _prefs.LOVE)
    )
    with _db.db.conn:
        if teen_of(uid):  # sent twice: the first one stands
            return False
        first = not _db.profiles[uid].onboarded_at
        if refusal := _student_refusal(uid, as_adult=teen is None):
            raise ValueError(refusal)
        if teen:
            _add_teen(uid, *teen)
        renamed = _renamed(_db.profiles[uid], display_name, last_name)
        _db.db.execute("DELETE FROM place WHERE user_id = ?", [uid])
        if place:
            _db.places.insert(_db.Place(user_id=uid, **place))
        _db.profiles.update(
            id=uid,
            display_name=display_name,
            last_name=last_name or None,
            **({"name_changed_at": _now()} if renamed else {}),
            email=email,
            neighborhood=neighborhood,
            volunteered_last_year=volunteered_last_year,
            adult_attested=teen is None,
            verified_hours=verified_hours or None,
            lat=lat,
            lon=lon,
            radius_km=radius_km,
            causes=json.dumps(_prefs.picked(rated)),
            cause_prefs=json.dumps(rated),
            other_causes=other_causes,
            availability=json.dumps(list(availability)),
            skills=json.dumps(list(skills)),
            frequency=frequency,
            # onboarding doesn't ask: the sign-up link's channel stays
            heard_from=heard_from or _db.profiles[uid].heard_from or "",
            onboarded_at=_now(),
        )
    return first


def preferences(uid):
    """The volunteer's match preferences, as /me/preferences shows them."""
    p = _db.profiles[uid]
    return {
        "causes": _prefs.cause_prefs(p),
        "availability": _match.day_slots(json.loads(p.availability or "[]")),
        "free_dates": _prefs.free_dates(p, local_today()),
        "horizon_days": _prefs.horizon_days(p),
        "commitment": _prefs.commitment(p),
        **_prefs.work(p),
        "orientation_ok": _prefs.orientation_ok(p),
        "languages": _prefs.languages(p),
        "dealbreakers": _prefs.dealbreakers(p),
        "verified_hours": _prefs.verified_hours(p),
        "last_name": p.last_name or "",
        "surprise": bool(p.surprise),
        "skills": json.loads(p.skills or "[]"),
        "frequency": p.frequency or "",
        "places": _places(p),
        "urgent": _prefs.urgent(p),
        "weekly_limit": _prefs.weekly_limit(p),
    }


def save_preferences(
    uid,
    *,
    causes,
    availability,
    skills,
    frequency,
    places,
    free_dates=(),
    horizon_days=0,
    commitment="either",
    setting="either",
    effort="any",
    group_size="any",
    first_timer=False,
    orientation_ok=True,
    languages=(),
    dealbreakers=DEFAULT_DEALBREAKERS,
    verified_hours="",
    last_name="",
    surprise=False,
    urgent=None,
    weekly_limit=None,
):
    """last_name: set when given, and never erased by an empty one. causes: {slug: love|open|no}; a cause left out is unrated. places: 1 or 2 dicts
    (label, lat, lon, area, mode, max_minutes), the first one Home; they replace the saved
    ones. The profile's own point follows the first place. urgent: last-minute calls as
    prefs.urgent() reads them; None keeps the saved ones. weekly_limit: 0 (off) to 5; None
    keeps the saved one."""
    with _db.db.conn:
        _db.db.execute("DELETE FROM place WHERE user_id = ?", [uid])
        for p in places:
            _db.places.insert(_db.Place(user_id=uid, **p))
        if last_name:
            old = _db.profiles[uid]
            renamed = _renamed(old, old.display_name, last_name)
            _db.profiles.update(
                id=uid,
                last_name=last_name,
                **({"name_changed_at": _now()} if renamed else {}),
            )
        _db.profiles.update(
            id=uid,
            cause_prefs=json.dumps(causes),
            causes=json.dumps(_prefs.picked(causes)),
            availability=json.dumps(list(availability)),
            free_dates=json.dumps(sorted(free_dates)),
            horizon_days=horizon_days,
            commitment=commitment,
            setting=setting,
            effort=effort,
            group_size=group_size,
            first_timer=first_timer,
            orientation_ok=orientation_ok,
            languages=json.dumps(sorted(set(languages))),
            dealbreakers=json.dumps(list(dealbreakers)),
            verified_hours=verified_hours or None,
            surprise=surprise,
            skills=json.dumps(list(skills)),
            frequency=frequency,
            lat=places[0]["lat"],
            lon=places[0]["lon"],
            **(
                {f"urgent_{k}": v for k, v in urgent.items()}
                if urgent is not None
                else {}
            ),
            **({} if weekly_limit is None else {"weekly_limit": weekly_limit}),
        )


def _renamed(old, first_name, last_name):
    """True when this profile row's first or last name was set and is now different. A
    rename is what name_changed_at records (hours confirmed before it can't be certified
    under the new name); filling a name in for the first time is not one."""
    return any(
        (before or "") not in ("", after or "")
        for before, after in (
            (old.display_name, first_name),
            (old.last_name, last_name),
        )
    )


def save_profile_details(
    uid,
    *,
    first_name,
    last_name,
    pronouns,
    bio,
    interests,
    neighborhood=None,
    email=None,
    other_causes=None,
):
    """A volunteer's own name, pronouns, bio, interests and, unless None, the neighborhood
    nonprofits see, the email and the other causes they asked for (checked by the caller).
    ValueError for a new name once a parent said no: the nonprofits they were matched with
    still read it, and nothing newer of theirs."""
    _volunteer(uid)
    old, teen = _db.profiles[uid], teen_of(uid)
    renamed = _renamed(old, first_name, last_name)
    if (
        teen
        and teen.status in ("refused", "withdrawn")
        and (first_name, last_name or "")
        != (old.display_name or "", old.last_name or "")
    ):
        raise ValueError(
            "Your parent or guardian didn't agree, so your name can't change now. "
            f"If it's wrong, write to {contact_email()}."
        )
    _db.profiles.update(
        id=uid,
        display_name=first_name,
        last_name=last_name or None,
        **({"name_changed_at": _now()} if renamed else {}),
        pronouns=pronouns or None,
        bio=bio or None,
        interests=json.dumps(list(interests)),
        **({} if neighborhood is None else {"neighborhood": neighborhood}),
        **({} if email is None else {"email": email}),
        **({} if other_causes is None else {"other_causes": other_causes}),
    )


TOKEN_MINUTES = 15


def _now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def org_exists(org_id):
    return bool(_db.orgs(where="id = ?", where_args=[org_id]))


def add_coordinator(
    email, org_id, role="coordinator", name="", phone="", allow_volunteer=False
):
    """Admin-only entry point (scripts/add_coordinator.py): profile id of the coordinator.

    name is the contact name shown to volunteers; phone (E.164) is optional. ValueError
    for an admin's address and for a mailbox a suspended account holds (mailbox_suspended,
    so a +tag or Gmail's dots count), whatever allow_volunteer says; VolunteerAddress
    when a volunteer signs in with the exact address, unless allow_volunteer.
    """
    if role not in ("owner", "coordinator"):
        raise ValueError(role)
    if not org_exists(org_id):
        raise LookupError(f"no org {org_id}")
    email = email.strip().lower()
    if admin_by_email(email):
        raise ValueError("that address is an admin")
    _check_volunteer_address(email, "coordinator", allow_volunteer)
    found = coordinator_by_email(email)
    if found:
        uid = found
    else:
        uid = _db.profiles.insert(
            _db.Profile(
                role="coordinator",
                email=email,
                display_name=name,
                contact_phone=phone,
                session_version=1,
                created_at=_now(),
            )
        ).id
        found = None
    if found and (name or phone):
        set_coordinator_details(found, name or get_profile(found).display_name, phone)
    if not _db.org_members(
        where="org_id = ? AND user_id = ?", where_args=[org_id, uid]
    ):
        _db.org_members.insert({"org_id": org_id, "user_id": uid, "role": role})
    return uid


def set_coordinator_details(uid, name, phone=""):
    """Contact name (required) and phone (E.164, optional) on a coordinator's profile."""
    if not name:
        raise ValueError("name")
    if (p := get_profile(uid)) is None or p.role != "coordinator":
        raise PermissionError("not a coordinator")
    _db.profiles.update(id=uid, display_name=name, contact_phone=phone)


def coordinator_by_email(email):
    return _staff(email, "coordinator")


def coordinator_org_ids(uid):
    return [m.org_id for m in _db.org_members(where="user_id = ?", where_args=[uid])]


def coordinator_orgs(uid):
    """[(org, member role)] for the orgs this coordinator belongs to."""
    by_id = {o.id: o for o in _db.orgs()}
    return [
        (by_id[m.org_id], m.role)
        for m in _db.org_members(
            where="user_id = ?", where_args=[uid], order_by="org_id"
        )
        if m.org_id in by_id
    ]


def add_admin(email, name, allow_volunteer=False):
    """Admin-only entry point (scripts/add_admin.py): profile id of the admin.

    Signs in through the same emailed link as a coordinator. ValueError when the address
    already belongs to a coordinator (one address, one role) or is a mailbox a suspended
    account holds; VolunteerAddress when a volunteer signs in with it, unless
    allow_volunteer (as add_coordinator).
    """
    email = email.strip().lower()
    if not name:
        raise ValueError("name")
    if coordinator_by_email(email):
        raise ValueError("that address is a coordinator")
    _check_volunteer_address(email, "admin", allow_volunteer)
    found = _staff(email, "admin")
    if found:
        _db.profiles.update(id=found, display_name=name)
        return found
    return _db.profiles.insert(
        _db.Profile(
            role="admin",
            email=email,
            display_name=name,
            session_version=1,
            created_at=_now(),
        )
    ).id


def add_admins(emails):
    """Startup's ADMIN_EMAILS (config.admin_emails, lowercased and valid): add_admin for each
    address that never had an admin profile, so a restart changes nothing and an admin
    removed with scripts/remove_admin.py stays removed. Never removes one. An address
    add_admin refuses (a coordinator's, a volunteer's, a suspended account's mailbox) is
    skipped. Logs counts, never an address."""
    added = skipped = 0
    for email in emails:
        if _db.profiles(
            where="role = 'admin' AND lower(email) = ?", where_args=[email]
        ):
            continue
        try:
            add_admin(email, "Admin")
            added += 1
        except ValueError:  # VolunteerAddress is one
            skipped += 1
    if added:
        log.info("ADMIN_EMAILS: %d admin(s) added", added)
    if skipped:
        log.warning(
            "ADMIN_EMAILS: %d address(es) not made admins: a coordinator's, a volunteer's "
            "or a suspended account's (docs/ADMIN_GUIDE.md, Becoming an admin)",
            skipped,
        )
    return added, skipped


def _check_volunteer_address(email, role, allow_volunteer):
    """add_coordinator's and add_admin's refusals for a volunteer's address: always a
    suspended account's mailbox, and the exact address a volunteer signs in with unless
    allow_volunteer."""
    if mailbox_suspended(email):
        raise ValueError("that address belongs to a suspended volunteer")
    if not allow_volunteer and _gives_volunteer_staff_links(email):
        raise VolunteerAddress(volunteer_address_warning(role))


def staff_mailbox(email):
    """True when a coordinator's or admin's address that isn't deleted is this mailbox
    (forms.abuse_key, so a +tag or Gmail's dots don't make a staff address a volunteer's).
    One address, one role: such an address never signs a volunteer in or up, by any way."""
    key = abuse_key(email.strip())
    rows = _db.db.q(  # few: staff only, compared by mailbox below
        "SELECT email FROM profile WHERE role IN ('coordinator', 'admin') "
        "AND deleted_at IS NULL AND coalesce(email, '') != ''"
    )
    return any(abuse_key(r["email"]) == key for r in rows)


def _staff(email, role):
    found = _db.profiles(
        where="role = ? AND lower(email) = ? AND deleted_at IS NULL",
        where_args=[role, email.strip().lower()],
    )
    return found[0].id if found else None


def remove_admin(email):
    """Revoke an admin: the profile is soft-deleted, so their session ends at once.
    LookupError when there is no such admin."""
    uid = _staff(email, "admin")
    if not uid:
        raise LookupError(f"no admin {email}")
    _db.profiles.update(id=uid, deleted_at=_now())
    _db.admin_factors.delete_where("user_id = ?", [uid])
    return uid


def admin_by_email(email):
    return _staff(email, "admin")


def has_second_step(uid):
    return bool(_db.admin_factors(where="user_id = ?", where_args=[uid]))


def set_up_second_step(uid, secret, code, now=None):
    """Keep this authenticator secret for an admin who has none, once `code` proves their
    app holds it. The recovery codes, to show this once (only their SHA-256 is stored), or
    None: a wrong code, not an admin, or another secret set up already. The same secret
    and code again (a double tap, whose first answer the browser dropped) gives fresh
    recovery codes in place of the ones nobody saw."""
    profile = get_profile(uid)
    step = _totp.matching_step(secret, _totp.clean(code), now)
    if step is None or not profile or profile.role != "admin":
        return None
    codes = _totp.new_recovery_codes()
    hashes = json.dumps([_hash(_totp.clean(c)) for c in codes])
    found = _db.admin_factors(where="user_id = ?", where_args=[uid])
    if found:
        if (found[0].secret, found[0].last_step) != (secret, step):
            return None
        _db.admin_factors.update(user_id=uid, recovery_json=hashes)
        return codes
    _db.admin_factors.insert(
        _db.AdminFactor(
            user_id=uid,
            secret=secret,
            last_step=step,
            recovery_json=hashes,
            created_at=_now(),
        )
    )
    return codes


def pass_second_step(uid, code, now=None):
    """Whether this is the admin's authenticator code, newer than the last one used, or an
    unused recovery code. Either way it is used up."""
    code = _totp.clean(code)
    found = _db.admin_factors(where="user_id = ?", where_args=[uid])
    if not found or not code:
        return False
    factor = found[0]
    step = _totp.matching_step(factor.secret, code, now)
    if step is not None:
        return bool(
            _db.db.q(
                "UPDATE admin_factor SET last_step = ? WHERE user_id = ? "
                "AND last_step < ? RETURNING user_id",
                [step, uid, step],
            )
        )
    left = json.loads(factor.recovery_json)
    if _hash(code) not in left:
        return False
    left.remove(_hash(code))
    return bool(  # only if no other request used one meanwhile
        _db.db.q(
            "UPDATE admin_factor SET recovery_json = ? WHERE user_id = ? "
            "AND recovery_json = ? RETURNING user_id",
            [json.dumps(left), uid, factor.recovery_json],
        )
    )


def reset_second_step(uid):
    """Forget an admin's authenticator and recovery codes and sign them out everywhere:
    their next sign-in sets up a new one. False when this isn't a live admin."""
    if uid not in [p.id for p, _ in admins()]:
        return False
    with _db.db.conn:
        _db.admin_factors.delete_where("user_id = ?", [uid])
        sign_out_everywhere(uid)
    return True


def admins():
    """[(profile, whether their second step is set up)] of the live admins, by email."""
    live = _db.profiles(
        where="role = 'admin' AND deleted_at IS NULL AND suspended_at IS NULL",
        order_by="lower(email), id",
    )
    return [(p, has_second_step(p.id)) for p in live]


def staff_by_email(email):
    """(profile, is_coordinator) for whoever signs in to staff pages with this address:
    a coordinator with an org, else an admin. (None, False) when neither is live
    (unknown, deleted or suspended), and for any address that isn't ASCII: Python and
    SQLite lowercase those differently (the Kelvin sign is a "k" only to Python)."""
    if not email.isascii():
        return None, False
    uid = coordinator_by_email(email)
    is_coordinator = bool(uid and coordinator_org_ids(uid))
    if not is_coordinator:
        uid = admin_by_email(email)
    profile = get_profile(uid) if uid else None
    return (profile, is_coordinator) if profile else (None, False)


def metrics_rows():
    """Plain rows for app.metrics.pilot_metrics: no names, phones or emails, only the
    attributes the breakdowns need. Soft-deleted volunteers are included."""
    return fetch_rows(_db.db.q)


def create_login_token(uid):
    """A fresh single-use token for a staff profile's emailed link; only its SHA-256 is
    stored, and it replaces the profile's last one."""
    return _new_login_token("user_id", uid)


def create_email_token(email, channel="", wish=None):
    """A fresh single-use token for a volunteer's emailed link (/login), tied to the
    lowercased address, not to a profile: none is created until the link is used
    (volunteer_for_identity). Only its SHA-256 is stored; it replaces the address's last.
    channel (choices.CHANNELS, anything else is dropped) travels with it, so a link opened
    in another browser still says where the sign-up came from. wish: the like a signed-out
    visitor sent (app/routes/browse.py), a dict that travels the same way."""
    return _new_login_token(
        "email",
        email,
        channel if channel in CHANNELS else None,
        json.dumps(wish) if wish else None,
    )


def drop_expired_tokens():
    """Emailed links past their time go, with what was typed for them (the hourly task)."""
    _db.login_tokens.delete_where("expires_at < ?", [_now()])


def _new_login_token(column, value, channel=None, wish=None):
    """The replacement is one transaction, so two requests at once leave one live token."""
    token = secrets.token_urlsafe(32)
    with _db.db.conn:
        _db.login_tokens.delete_where(
            f"{column} = ? OR expires_at < ?", [value, _now()]
        )
        _db.login_tokens.insert(
            _db.LoginToken(
                token_hash=_hash(token),
                **{column: value},
                channel=channel,
                wish=wish,
                expires_at=(
                    datetime.now(UTC) + timedelta(minutes=TOKEN_MINUTES)
                ).isoformat(timespec="seconds"),
            )
        )
    return token


def peek_login_token(token):
    """The (user id, address) a live, unused token is for, without using it up: the
    confirm pages name the account before the button signs anyone in. (None, None) for
    any other token. The address is a volunteer link's; a staff link's is its profile's."""
    if not 0 < len(token) <= 200:
        return None, None
    rows = _db.db.q(
        "SELECT user_id, email FROM login_token WHERE token_hash = ? "
        "AND used_at IS NULL AND expires_at > ?",
        [_hash(token), _now()],
    )
    return (rows[0]["user_id"], rows[0]["email"]) if rows else (None, None)


def peek_wish(token):
    """The wish a live, unused volunteer's link carries (create_email_token), or None."""
    if not 0 < len(token) <= 200:
        return None
    rows = _db.db.q(
        "SELECT wish FROM login_token WHERE token_hash = ? AND email IS NOT NULL "
        "AND used_at IS NULL AND expires_at > ?",
        [_hash(token), _now()],
    )
    return json.loads(rows[0]["wish"]) if rows and rows[0]["wish"] else None


def consume_login_token(token):
    """User id a staff link's token was issued to, or None. Marks it used in one statement.
    A volunteer's token is left alone: /org/login/verify can't use it up."""
    rows = _db.db.q(
        "UPDATE login_token SET used_at = ? WHERE token_hash = ? AND user_id IS NOT NULL "
        "AND used_at IS NULL AND expires_at > ? RETURNING user_id",
        [_now(), _hash(token), _now()],
    )
    return rows[0]["user_id"] if rows else None


def consume_email_token(token):
    """(address, channel or "") of a volunteer's link, or (None, ""); create_email_token's
    half of consume_login_token, which leaves a staff link's token alone. Its wish is
    erased: peek_wish first."""
    rows = _db.db.q(
        "UPDATE login_token SET used_at = ?, wish = NULL WHERE token_hash = ? AND email IS NOT NULL "
        "AND used_at IS NULL AND expires_at > ? RETURNING email, channel",
        [_now(), _hash(token), _now()],
    )
    return (rows[0]["email"], rows[0]["channel"] or "") if rows else (None, "")


# identity.provider of a volunteer's emailed link: its subject is the lowercased address,
# so the link signs in whoever signed up with that address, as Google's sub does
EMAIL_SIGN_IN = "email"


def volunteer_link_kind(email):
    """What /login's emailed link does for this lowercased ASCII address. "staff": a live
    coordinator's or admin's, who gets their own link (/org/login/verify). "sign-in": a live
    volunteer holds it (email_sign_in_owner). "sign-up": no account holds it. None, and
    nothing is sent: a mailbox (forms.abuse_key, so a +tag or Gmail's dots don't dodge it)
    that a suspended account holds as a verified address, by any way in, live or deleted
    with its hash kept; and, for a sign-up or a join, a staff mailbox (staff_mailbox) that
    isn't this exact live staff address: a +tag of it, or one that can't sign in
    (suspended, or a coordinator without an org). One address, one role, as add_admin and
    claim approval keep it. A volunteer who signed up with an address keeps signing in when
    a +tag or dotted form of it becomes staff's, so such a variant can't lock them out. The
    exact address made staff's does: its staff link comes first, so add_coordinator,
    add_admin and approve_claim refuse it without the admin's confirm
    (_gives_volunteer_staff_links)."""
    if staff_by_email(email)[0]:
        return "staff"
    if mailbox_suspended(email):
        return None
    if identity_owner(EMAIL_SIGN_IN, email):
        return "sign-in"  # signed up before: an address made staff's later doesn't lock out
    if staff_mailbox(email):
        return None  # no sign-up and no join
    return "sign-in" if email_sign_in_owner(email) else "sign-up"


def mailbox_suspended(email):
    """True when a suspended account holds this mailbox (forms.abuse_key, so a +tag or
    Gmail's dots don't dodge it) as a verified address, by any way in: live, through any
    identity (an emailed link's, Google's or Apple's), or deleted with its mailbox hash
    kept as suspended (delete_account). A profile's typed email doesn't count: it is
    unverified, and counting it would let anyone block someone else's address."""
    key = abuse_key(email)
    held = _db.db.q(  # few: only suspended accounts, compared by mailbox below
        "SELECT i.email FROM identity i JOIN profile p ON p.id = i.user_id "
        "WHERE p.suspended_at IS NOT NULL AND p.deleted_at IS NULL "
        "AND coalesce(i.email, '') != ''"
    )
    if any(abuse_key(r["email"]) == key for r in held):
        return True
    kept = _retained_mailbox(email)
    return bool(kept and kept.suspended)


def _retained_mailbox(email):
    """The kept hash of a deleted account's verified address (delete_account), if any."""
    kept = _db.retained_identities(
        where="hash = ?", where_args=[_identity_hash(EMAIL_SIGN_IN, email)]
    )
    return kept[0] if kept else None


def email_sign_in_owner(email):
    """The live profile an emailed link to this lowercased address signs in to: the one
    that signed up with it, else the one it joins (address_holder: a volunteer whose
    Google or Apple account has it). None for a new account (a deleted account's identity
    signs nobody in)."""
    if uid := identity_owner(EMAIL_SIGN_IN, email):
        return uid
    return address_holder(email, EMAIL_SIGN_IN) if email.isascii() else None


def identity_owner(provider, subject):
    """The live profile this exact identity signs in to, else None (a deleted account's
    identity signs nobody in)."""
    where = "provider = ? AND subject = ?"
    for found in _db.identities(where=where, where_args=[provider, subject]):
        if not _db.profiles[found.user_id].deleted_at:
            return found.user_id
    return None


def create_opening(
    coordinator_uid,
    org_id,
    *,
    title,
    about,
    cause,
    lat,
    lon,
    neighborhood,
    starts_at,
    recurrence,
    slots,
    orientation_required,
    notes,
    reply_channel,
    duration_minutes=None,
    skills=(),
    setting="",
    effort="",
    group_size="",
    first_timer_ok=False,
    languages=(),
    screening_required=False,
    screening_kind=None,
    screening_url=None,
    screening_note=None,
    meeting_place=None,
    auto_book=False,
    min_age=ADULT,
):
    """Opening id. min_age: under ADULT opens it to students (_set_min_age). Only an org member may post; the status always starts open. The kind
    of work (setting ... languages) is optional: "" is not said. screening_kind
    (choices.SCREENING_KINDS), screening_url (https) and screening_note are kept only
    when screening_required.

    ValueError without coordinates: an in-person opening needs a place to be ranked.
    """
    _member_of(coordinator_uid, org_id)
    if lat is None or lon is None:
        raise ValueError("an opening needs coordinates")
    if _db.orgs[org_id].deactivated_at:
        raise PermissionError("this org is deactivated")
    with _db.db.conn:
        o = _db.openings.insert(
            _db.Opening(
                org_id=org_id,
                title=title,
                about=about,
                causes=json.dumps([cause]),
                skills=json.dumps(sorted(set(skills))),
                lat=lat,
                lon=lon,
                neighborhood=neighborhood,
                remote=False,
                starts_at=starts_at,
                duration_minutes=duration_minutes,
                recurrence=recurrence,
                slots=slots,
                orientation_required=orientation_required,
                status="open",
                notes=notes,
                reply_channel=reply_channel,
                adult_confirmed=True,
                created_at=_now(),
                setting=setting,
                effort=effort,
                group_size=group_size,
                first_timer_ok=first_timer_ok,
                languages=json.dumps(sorted(set(languages))),
                screening_required=bool(screening_required),
                screening_kind=screening_kind if screening_required else None,
                screening_url=(screening_url or None) if screening_required else None,
                screening_note=(screening_note or None) if screening_required else None,
                meeting_place=meeting_place or None,
                auto_book=bool(auto_book),
            )
        )
        _set_min_age(coordinator_uid, o.id, min_age)
        return o.id


def org_openings(coordinator_uid):
    """{org id: [openings, newest start first]} for the coordinator's own orgs only, each
    read with its next_start as starts_at (a weekly one's next date; nothing is saved)."""
    out = {}
    for org_id in coordinator_org_ids(coordinator_uid):
        out[org_id] = _db.openings(
            where="org_id = ?", where_args=[org_id], order_by="starts_at DESC"
        )
        for o in out[org_id]:
            o.starts_at = next_start(o.starts_at, o.recurrence, o.status)
    return out


def opening_counts(coordinator_uid):
    """{opening id: {"pending": n, "accepted": n}} for the coordinator's own orgs only.

    pending counts the likes their inbox lists as waiting (org_inbox's filters);
    accepted counts the accepted matches that fill the opening (_filling), as the full check does.
    """
    skip, args = _filling("a")
    rows = _db.db.query(
        "SELECT o.id AS id, "
        "(SELECT count(*) FROM match m JOIN profile p ON p.id = m.volunteer_id "
        "WHERE m.opening_id = o.id AND m.status = 'pending' "
        "AND p.deleted_at IS NULL AND p.suspended_at IS NULL "
        "AND coalesce(m.org_blind, 0) = 0 "
        "AND NOT " + _BLOCKED + ") AS pending, "
        "(SELECT count(*) FROM match a WHERE a.opening_id = o.id "
        f"AND a.status = 'accepted'{skip}) AS accepted "
        "FROM opening o "
        "WHERE o.org_id IN (SELECT org_id FROM org_member WHERE user_id = ?)",
        [*args, coordinator_uid],
    )
    return {r["id"]: {"pending": r["pending"], "accepted": r["accepted"]} for r in rows}


def org_waiting(coordinator_uid):
    """What waits for the coordinator's answer (the nav's Inbox badge): the likes, the
    same counts as the dashboard's cards so the two never disagree, the volunteers held
    for screening (screening_waiting: the strip's count; they are confirmed from the
    Inbox), plus the chats owed a reply."""
    pending = sum(c["pending"] for c in opening_counts(coordinator_uid).values())
    held = sum(screening_waiting(coordinator_uid).values())
    return pending + held + len(org_unanswered(coordinator_uid))


def org_to_mark(coordinator_uid):
    """How many shifts started and wait for the coordinator to mark: the Shifts page's
    "to_mark" list (org_shifts), and the nav's Shifts badge."""
    return len(org_shifts(coordinator_uid)["to_mark"])


def org_badges(coordinator_uid):
    """The nonprofit nav's counts: {"inbox": org_waiting, "shifts": org_to_mark}."""
    return {
        "inbox": org_waiting(coordinator_uid),
        "shifts": org_to_mark(coordinator_uid),
    }


def _upcoming_booked(opening_id, now):
    """{match id: [start of each upcoming scheduled shift after now, soonest first]} on the
    opening: what close_opening cancels."""
    booked = {}
    for r in _db.db.query(
        "SELECT match_id, starts_at FROM shift WHERE status = 'scheduled' "
        "AND starts_at > ? AND match_id IN (SELECT id FROM match WHERE opening_id = ?) "
        "ORDER BY starts_at, id",
        [now, opening_id],
    ):
        booked.setdefault(r["match_id"], []).append(r["starts_at"])
    return booked


def booked_matches(coordinator_uid, opening_id):
    """The ids of the matches with a booked shift ahead on the coordinator's own opening,
    blocked ones left out: who has to hear that the place to meet changed."""
    o = coordinator_opening(coordinator_uid, opening_id)
    return [
        i
        for i in _upcoming_booked(opening_id, _local_now())
        if not _blocked_either(_db.matches[i].volunteer_id, o.org_id)
    ]


def opening_to_close(coordinator_uid, opening_id):
    """{"title", "booked": [names]} for the page that asks before close_opening: the
    volunteers with an upcoming booked shift on it, named as the inbox names them
    (org_match_volunteer). PermissionError as coordinator_opening; ValueError when it is
    closed already."""
    o = coordinator_opening(coordinator_uid, opening_id)
    if o.status == "closed":
        raise ValueError("already closed")
    return {
        "title": o.title,
        "booked": [
            org_match_volunteer(coordinator_uid, match_id)
            for match_id in _upcoming_booked(opening_id, _local_now())
        ],
    }


def close_opening(coordinator_uid, opening_id):
    """Close an open or filled opening: its urgent call ends, every upcoming booked shift
    is cancelled (past and completed ones stay), and each volunteer whose shift was
    cancelled gets one line in their chat; volunteers held for screening are released.
    PermissionError as coordinator_opening. The ids of the matches told, of a cancelled
    shift or a released hold, for the caller's notices once this has committed."""
    coordinator_opening(coordinator_uid, opening_id)
    told = []
    now = _local_now()
    with _db.db.conn:
        _db.openings.update(id=opening_id, status="closed")
        _end_urgent(opening_id, "closed")
        booked = _upcoming_booked(opening_id, now)
        _db.db.execute(
            "UPDATE shift SET status = 'cancelled', cancelled_at = ?, cancelled_by = ? "
            "WHERE status = 'scheduled' AND starts_at > ? AND match_id IN "
            "(SELECT id FROM match WHERE opening_id = ?)",
            [_now(), coordinator_uid, now, opening_id],
        )
        o = _db.openings[opening_id]
        org = _db.orgs[o.org_id]
        for match_id, starts in booked.items():
            if _blocked_either(_db.matches[match_id].volunteer_id, o.org_id):
                continue
            first = _match.start_text(starts[0])
            _db.messages.insert(
                match_id=match_id,
                sender_id=SYSTEM_SENDER,
                body=f"{org.name} closed this opening, so your shift on {first} is "
                "cancelled."
                if len(starts) == 1
                else f"{org.name} closed this opening, so your {len(starts)} upcoming "
                f"shifts, from {first}, are cancelled.",
                created_at=_now(),
            )
            told.append(match_id)
        # a volunteer held for screening has no shift to cancel: release them
        for m in _db.matches(
            where="opening_id = ? AND status = 'accepted' AND screening_status = 'pending'",
            where_args=[opening_id],
        ):
            _end_match(m, coordinator_uid, "withdrawn")
            if not _blocked_either(m.volunteer_id, o.org_id):
                _db.messages.insert(
                    match_id=m.id,
                    sender_id=SYSTEM_SENDER,
                    body=f"The opening closed before {org.name} confirmed your screening.",
                    created_at=_now(),
                )
                told.append(m.id)
    return told


# What a coordinator may change on a posted opening, by the words the accepted volunteers
# read in their chat. The org, the place and the repeat never change; reply_channel does,
# unannounced (it is the coordinator's own business). Screening is unannounced too: it
# holds only accepts still to come, and can't change under a held match (update_opening),
# so nothing changes for anyone already accepted.
_OPENING_EDITS = {
    "title": "title",
    "about": "what you'll do",
    "notes": "good to know",
    "meeting_place": "where to meet",
    "slots": "spots",
    "starts_at": "date and time",
    "duration_minutes": "date and time",
    "causes": "cause",
    "orientation_required": "orientation",
    "skills": "kind of work",
    "setting": "kind of work",
    "effort": "kind of work",
    "group_size": "kind of work",
    "first_timer_ok": "kind of work",
    "languages": "kind of work",
    "screening_required": None,
    "screening_kind": None,
    # how to do it: may change under a held match, whose page always shows the latest
    "screening_url": None,
    "screening_note": None,
    "reply_channel": None,
    "auto_book": None,
}


def _held_count(opening_id):
    """Accepted matches on the opening still held for screening (decide)."""
    return _db.matches.count_where(
        "opening_id = ? AND status = 'accepted' AND screening_status = 'pending'",
        [opening_id],
    )


def screening_waiting(coordinator_uid):
    """{opening id: n} of the volunteers held for the nonprofit's screening, on the
    coordinator's own orgs' openings; openings with none are left out."""
    return {
        r["id"]: r["n"]
        for r in _db.db.query(
            "SELECT m.opening_id AS id, count(*) AS n FROM match m "
            "WHERE m.status = 'accepted' AND m.screening_status = 'pending' "
            "AND m.opening_id IN (SELECT o.id FROM opening o WHERE o.org_id IN "
            "(SELECT org_id FROM org_member WHERE user_id = ?)) "
            "GROUP BY m.opening_id",
            [coordinator_uid],
        )
    }


def opening_locks(opening_id):
    """What can't change on this opening now: {"accepted": volunteers accepted, counted as
    the fill does (a demo copy's don't count, or they would push the spots minimum above
    the opening's own spots) plus those held for screening, who each keep a spot
    (_filling), "when" and "cause": True once anyone liked it (the deck
    ranked it by its cause for them, and a liker chose it for its time). For these two
    every match counts, a demo copy's too: they protect the people who planned around
    the opening."""
    liked = _db.matches.count_where("opening_id = ?", [opening_id]) > 0
    return {
        "accepted": _accepted(opening_id, holds=True),
        "when": liked,
        "cause": liked,
        "screening": _held_count(opening_id),
    }


def update_opening(coordinator_uid, opening_id, **new):
    """Change a posted opening: new maps the fields of _OPENING_EDITS (the cause as
    "cause", a slug; skills and languages as lists) to their values. The likes and
    matches stay. The names of the fields that changed, in volunteer words, each once.

    PermissionError as coordinator_opening, and for a deactivated org. ValueError, its
    message plain text for the coordinator: the opening is closed, spots below the
    volunteers accepted, a date, time or cause changed past opening_locks, or screening
    turned on while a last-minute call is open, or off or to another kind while
    volunteers wait for it. Spots
    flip open <-> filled. Accepted volunteers get one line about it in their chat.
    """
    min_age = new.pop("min_age", None)
    if "cause" in new:
        new["causes"] = json.dumps([new.pop("cause")])
    for key in ("skills", "languages"):
        if key in new:
            new[key] = json.dumps(sorted(set(new[key])))
    if unknown := set(new) - set(_OPENING_EDITS):
        raise TypeError(f"not editable: {sorted(unknown)}")
    with _db.db.conn:
        o = coordinator_opening(coordinator_uid, opening_id)
        the_org = _db.orgs[o.org_id]
        if the_org.deactivated_at:
            raise PermissionError("this org is deactivated")
        if o.status == "closed":
            raise ValueError("A closed opening can't be edited. Reopen it first.")
        locks = opening_locks(opening_id)

        # NULL, "" and False all say "not said", and a seed may have stored any of them;
        # a list is compared as the sorted set it is stored as
        def same(key, v):
            now = getattr(o, key)
            if key in ("skills", "languages"):
                now = json.dumps(sorted(set(json.loads(now or "[]"))))
            return (now or None) == (v or None)

        changed = {k for k, v in new.items() if not same(k, v)}
        if "slots" in changed and new["slots"] < locks["accepted"]:
            n = locks["accepted"]
            raise ValueError(
                f"{n} volunteer{'s' if n > 1 else ''} already accepted, "
                f"so there have to be at least {n} spot{'s' if n > 1 else ''}."
            )
        if locks["when"] and changed & {"starts_at", "duration_minutes"}:
            raise ValueError(
                "The date and time can't change once volunteers have liked this opening: "
                "they chose it for that time. Close it and post a new one."
            )
        if locks["cause"] and "causes" in changed:
            raise ValueError("The cause can't change once volunteers have liked it.")
        # a last-minute call can book on a like (_auto_accept): never one that needs
        # the nonprofit's screening first
        if new.get("screening_required") and opening_id in _open_calls():
            raise ValueError(
                "This opening has a last-minute call. Stop it before requiring screening."
            )
        n = locks["screening"]
        # a held volunteer was told which screening: it stays until they are confirmed
        if n and changed & {"screening_required", "screening_kind"}:
            raise ValueError(
                f"{n} volunteer{' is' if n == 1 else 's are'} waiting for you to "
                "confirm their screening. Confirm them first, then screening can "
                "be turned off or changed."
            )
        if min_age is not None:
            _set_min_age(coordinator_uid, opening_id, min_age)
        if not changed:
            return []
        _db.openings.update(id=opening_id, **{k: new[k] for k in changed})
        _sync_fill(opening_id)
        told = sorted({_OPENING_EDITS[k] for k in changed} - {None})
        if told:
            body = f"{the_org.name} updated this opening: {', '.join(told)}."
            for m in _db.matches(
                where="opening_id = ? AND status = 'accepted'", where_args=[opening_id]
            ):
                if not _blocked_either(m.volunteer_id, o.org_id):
                    _db.messages.insert(
                        match_id=m.id,
                        sender_id=SYSTEM_SENDER,
                        body=body,
                        created_at=_now(),
                    )
    return told


def reopen_opening(coordinator_uid, opening_id):
    """A closed opening whose start is still ahead takes volunteers again: open, or
    filled when its accepted volunteers already fill it. ValueError (plain text) for one
    that is not closed or has started. Shifts cancelled by the close stay cancelled."""
    with _db.db.conn:
        o = coordinator_opening(coordinator_uid, opening_id)
        if _db.orgs[o.org_id].deactivated_at:
            raise PermissionError("this org is deactivated")
        if o.status != "closed":
            raise ValueError("This opening is not closed.")
        if next_start(o.starts_at, o.recurrence) <= _local_now():
            raise ValueError("This opening has started, so it can't be reopened.")
        _db.openings.update(id=opening_id, status="open")
        _sync_fill(opening_id)


URGENT_HOURS = 48  # an urgent call is for a shift starting this soon
URGENT_PER_DAY = 3  # urgent calls an org may post in any 24 hours


def _urgent_sweep():
    """Close the open calls whose time came or whose opening is no longer open; a filled
    opening fills its call."""
    _db.db.execute(
        "UPDATE urgent_call SET status = CASE WHEN "
        "(SELECT status FROM opening WHERE id = opening_id) = 'filled' "
        "THEN 'filled' ELSE 'closed' END, ended_at = ? "
        "WHERE status = 'open' AND (starts_at <= ? OR "
        "(SELECT status FROM opening WHERE id = opening_id) != 'open')",
        [_now(), _local_now()],
    )


# a call still open: not filled or stopped, its time ahead, its opening open. Reads go by
# this; _urgent_sweep stamps the others' status and ended_at, on writes and in the task.
_LIVE = (
    "status = 'open' AND starts_at > ? "
    "AND opening_id IN (SELECT id FROM opening WHERE status = 'open')"
)


def _open_calls():
    """{opening id: its open UrgentCall}. Writes nothing."""
    return {
        c.opening_id: c
        for c in _db.urgent_calls(where=_LIVE, where_args=[_local_now()])
    }


def _urgent_found(call_id):
    """How many likes on the call were accepted."""
    skip, args = _filling()
    return _db.matches.count_where(
        f"urgent_call_id = ? AND status = 'accepted'{skip}", [call_id, *args]
    )


def _sync_urgent(call_id):
    """open -> filled once `needed` likes on it were accepted; then the sweep, which fills
    a call whose opening just filled (call_id None: only the sweep)."""
    if call_id is not None:
        call = _db.urgent_calls[call_id]
        if call.status == "open" and _urgent_found(call_id) >= call.needed:
            _db.urgent_calls.update(id=call_id, status="filled", ended_at=_now())
    _urgent_sweep()


def _end_urgent(opening_id, status):
    _db.db.execute(
        "UPDATE urgent_call SET status = ?, ended_at = ? "
        "WHERE opening_id = ? AND status = 'open'",
        [status, _now(), opening_id],
    )


def open_spots(coordinator_uid, opening_id):
    """How many more people the opening can take (slots - accepted), for the call form."""
    o = coordinator_opening(coordinator_uid, opening_id)
    return max(0, o.slots - _accepted(o.id, holds=True))


def post_urgent_call(coordinator_uid, opening_id, starts_at, needed, auto_accept):
    """Post "need `needed` more for `starts_at`" on an open opening; the call's id.

    starts_at: LA wall clock "YYYY-MM-DDTHH:MM", after now and within URGENT_HOURS.
    ValueError, its message one of: "not open" (the opening is filled or closed),
    "screening" (volunteers must clear the nonprofit's screening before a first shift,
    which a call that books on a like would skip), "already" (it has an open call), "time", "needed" (1 to its open spots), "limit"
    (URGENT_PER_DAY calls in the last 24 hours by the org).
    """
    o = coordinator_opening(coordinator_uid, opening_id)
    if _db.orgs[o.org_id].deactivated_at:
        raise PermissionError("no such opening")
    return _post_call(o, starts_at, needed, auto_accept, coordinator_uid)


def _call_refused(o, starts_at, needed):
    """Why post_urgent_call would refuse this call on opening o (its ValueError message),
    or None when it may go up."""
    _urgent_sweep()
    if o.status != "open":
        return "not open"
    if o.screening_required:
        return "screening"
    if o.id in _open_calls():
        return "already"
    now = datetime.now(LA)
    latest = (now + timedelta(hours=URGENT_HOURS)).strftime(_LOCAL_FORMAT)
    if not now.strftime(_LOCAL_FORMAT) < starts_at <= latest:
        return "time"
    if not 1 <= needed <= o.slots - _accepted(o.id, holds=True):
        return "needed"
    since = (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="seconds")
    if (
        _db.urgent_calls.count_where("org_id = ? AND created_at > ?", [o.org_id, since])
        >= URGENT_PER_DAY
    ):
        return "limit"
    return None


def _post_call(o, starts_at, needed, auto_accept, by, refill=False):
    """post_urgent_call's rules and insert, for opening o, posted by `by`."""
    with _db.db.conn:
        refused = _call_refused(o, starts_at, needed)
        if refused:
            raise ValueError(refused)
        return _db.urgent_calls.insert(
            _db.UrgentCall(
                opening_id=o.id,
                org_id=o.org_id,
                starts_at=starts_at,
                needed=needed,
                auto_accept=bool(auto_accept),
                status="open",
                created_by=by,
                created_at=_now(),
                refill=refill,
            )
        ).id


def _refill(m, starts_at):
    """A late cancel's urgent call: 1 person on match m's opening at starts_at, posted
    for the coordinator who accepted m under post_urgent_call's rules, auto-accepting when
    the org's last call did (else not). It counts toward the org's URGENT_PER_DAY. Once
    per opening and time: none when a refill was posted for them before, so a refill's
    own volunteer cancelling again can't send more texts (the org's own calls don't
    count). The UrgentCall, or None when the rules say no (no open spot, another open
    call, the daily limit) or the org is deactivated."""
    o = _db.openings[m.opening_id]
    if _db.orgs[o.org_id].deactivated_at or _db.urgent_calls.count_where(
        "opening_id = ? AND starts_at = ? AND refill = 1", [o.id, starts_at]
    ):
        return None
    last = _db.urgent_calls(
        where="org_id = ?", where_args=[o.org_id], order_by="id DESC", limit=1
    )
    auto = bool(last and last[0].auto_accept)
    try:
        return _db.urgent_calls[
            _post_call(o, starts_at, 1, auto, m.decided_by, refill=True)
        ]
    except ValueError:
        return None


def close_urgent_call(coordinator_uid, opening_id):
    """Stop the opening's open call, if it has one."""
    o = coordinator_opening(coordinator_uid, opening_id)
    with _db.db.conn:
        _end_urgent(o.id, "closed")


def org_urgent_calls(coordinator_uid):
    """{opening id: {"call": its open UrgentCall, "found": accepted likes on it}} for
    the coordinator's own orgs only."""
    mine = coordinator_org_ids(coordinator_uid)
    return {
        oid: {"call": c, "found": _urgent_found(c.id)}
        for oid, c in _open_calls().items()
        if c.org_id in mine
    }


def urgent_when(starts_at, today=None):
    """ "today 9 am", "tomorrow 2:30 pm", or the weekday; today: a date, else now's."""
    start = datetime.fromisoformat(starts_at)
    today = today or datetime.now(LA).date()
    day = {0: "today", 1: "tomorrow"}.get(
        (start.date() - today).days, start.strftime("%a")
    )
    clock = start.strftime("%-I:%M %p" if start.minute else "%-I %p").lower()
    return f"{day} {clock}"


def urgent_label(starts_at, left):
    """ "Last-minute · today 9 am · needs 2": the deck's badge and the org's pill."""
    return f"Last-minute · {urgent_when(starts_at)} · needs {left}"


URGENT_WAVES = 2  # notification waves per call
URGENT_WAVE_GAP = timedelta(minutes=30)  # wave 2 goes out this long after wave 1
URGENT_PER_NEEDED = 3  # a wave notifies up to 3 x the people still needed ...
URGENT_WAVE_MAX = 25  # ... and never more than this many
URGENT_WEEK_MAX = 3  # urgent notices a volunteer gets in 7 days, whatever they picked
URGENT_BUSY = timedelta(
    hours=2
)  # a volunteer with a shift this close to it isn't asked
# a notice in these states counts as given (a deferred or failed one may go again)
_GIVEN = "('pending', 'sent', 'unknown', 'skipped')"


def urgent_waves_due(at):
    """[(call id, waves sent so far, how many to notify)] for the open calls whose next
    wave is due at `at` (UTC): wave 1 at once, wave 2 URGENT_WAVE_GAP after wave 1 while
    still unfilled. Closes the stale calls first (the task's sweep). Nothing is claimed:
    urgent_claim_wave does that once there is someone to notify, so a wave that would
    reach no one (all in their quiet hours, say) waits for a later sweep."""
    _urgent_sweep()
    due = []
    for call in _open_calls().values():
        done = call.waves or 0
        if done >= URGENT_WAVES or (
            done and datetime.fromisoformat(call.wave_at) + URGENT_WAVE_GAP > at
        ):
            continue
        left = call.needed - _urgent_found(call.id)
        if left > 0:
            due.append((call.id, done, min(URGENT_PER_NEEDED * left, URGENT_WAVE_MAX)))
    return due


def urgent_claim_wave(call_id, done, at):
    """Claim the call's next wave (after `done`) at `at`: True for exactly one caller, so
    two sweeps never send the same wave."""
    _db.db.execute(
        "UPDATE urgent_call SET waves = ?, wave_at = ? "
        "WHERE id = ? AND coalesce(waves, 0) = ?",
        [done + 1, at.isoformat(timespec="seconds"), call_id, done],
    )
    return _db.db.conn.changes() == 1


def urgent_recipients(call_id, limit, at):
    """[(volunteer id, "sms" or "email")] to notify about the call at `at` (UTC), best
    fit first (match.score), at most `limit`.

    Eligible: opted in; the call's opening is in their deck (verified org, not blocked by
    them, no cause "not for me", their Only-show choices, not swiped yet); the org hasn't
    blocked them; within their travel minutes of a place; free then (a ticked slot or a
    free date); the window they picked; outside their quiet hours; under their weekly
    cap; not already notified about this call; no shift of theirs within
    URGENT_BUSY of it; their weekly limit of shifts not reached in the call's week; a
    number that never replied STOP, else an email.
    """
    calls = _open_calls()  # read once for every volunteer's deck below
    call = _db.urgent_calls[call_id]
    if calls.get(call.opening_id) != call:
        return []
    o = copy.copy(_db.openings[call.opening_id])
    o.starts_at = call.starts_at
    local = at.astimezone(LA)
    week_ago = (at - timedelta(days=7)).isoformat(timespec="seconds")
    notified = {
        r["recipient_id"]
        for r in _db.db.query(
            f"SELECT recipient_id FROM notification WHERE key LIKE ? AND status IN {_GIVEN}",
            [f"urgent:{call_id}:%"],
        )
    }
    this_week = {
        r["recipient_id"]: r["n"]
        for r in _db.db.query(
            "SELECT recipient_id, count(*) AS n FROM notification WHERE kind = 'urgent' "
            f"AND status IN {_GIVEN} AND sent_at > ? GROUP BY recipient_id",
            [week_ago],
        )
    }
    start = datetime.fromisoformat(call.starts_at)
    busy = {
        r["volunteer_id"]
        for r in _db.db.query(
            "SELECT m.volunteer_id FROM shift h JOIN match m ON m.id = h.match_id "
            "WHERE h.status = 'scheduled' AND h.starts_at > ? AND h.starts_at < ?",
            [
                (start - URGENT_BUSY).strftime(_LOCAL_FORMAT),
                (start + URGENT_BUSY).strftime(_LOCAL_FORMAT),
            ],
        )
    }
    blocked_by_org = {
        b.blocked_user_id
        for b in _db.blocks(
            where="blocked_org_id = ? AND blocked_user_id IS NOT NULL",
            where_args=[call.org_id],
        )
    }
    active = {c.slug for c in _db.causes() if c.active}
    slugs = [s for s in json.loads(o.causes or "[]") if s in active]
    rates = _org_reply_rates()
    ranked = []
    for me in _db.profiles(
        where="role = 'volunteer' AND urgent_on = 1 AND deleted_at IS NULL "
        "AND suspended_at IS NULL AND onboarded_at IS NOT NULL"
    ):
        u = _prefs.urgent(me)
        if (
            me.id in notified
            or me.id in busy
            or me.id in blocked_by_org
            or this_week.get(me.id, 0) >= min(u["per_week"], URGENT_WEEK_MAX)
            or _prefs.quiet_now(u, local.hour)
            or _week(call.starts_at) in _full_weeks(me)
            or (
                u["window"] == "today"
                and call.starts_at[:10] != local.date().isoformat()
            )
        ):
            continue
        channel = (
            "sms"
            if me.phone and not me.sms_opted_out
            else "email"
            if me.email
            else None
        )
        if channel is None:
            continue
        p = _deck_prefs(me)
        if o.id not in {d.id for d, *_ in _deck_openings(me.id, True, p, calls)}:
            continue
        near = None
        if not o.remote:
            near = _match.best_place(p["places"], o.lat, o.lon)  # their full reach
            if near is None:
                continue
        if (
            _match.availability_overlap(
                p["availability"], call.starts_at, "", p["free_dates"]
            )
            < 1
        ):
            continue
        rated = {s: v for s, v in p["causes"].items() if s in active}
        fit = _fit(
            p,
            rated,
            _skills(me),
            _prefs.languages(me),
            o,
            slugs,
            near,
            rates,
        )
        ranked.append((-round(fit, 6), me.id, channel))
    ranked.sort()
    return [(uid, channel) for _, uid, channel in ranked[:limit]]


def urgent_notice(call_id, at):
    """What an urgent call's text or email sent at `at` (UTC) says: org, title, when, how
    many more, the opening's id (for /deck?card=); None once the call is not open."""
    call = _db.urgent_calls[call_id]
    if _open_calls().get(call.opening_id) != call:
        return None
    o = _db.openings[call.opening_id]
    return {
        "org": _db.orgs[call.org_id].name,
        "opening": o.title,
        "opening_id": o.id,
        "when": urgent_when(call.starts_at, at.astimezone(LA).date()),
        "left": call.needed - _urgent_found(call.id),
    }


def auto_accept_notice(match_id):
    """What the org's "accepted automatically" email says, for a like that an urgent call or
    the opening itself accepted; None when the match isn't accepted (or the org must not hear of it)."""
    m = _db.matches[match_id]
    if m.status != "accepted" or m.org_blind:
        return None
    its = _db.shifts(where="match_id = ?", where_args=[m.id])
    if its and all(s.status == "cancelled" for s in its):  # called off since: a retry
        return None
    if not m.urgent_call_id:  # the opening books by itself
        o = _db.openings[m.opening_id]
        if _db.orgs[o.org_id].deactivated_at:
            return None
        booked = _db.shifts(where="match_id = ?", where_args=[m.id], order_by="id")
        return {
            "org_id": o.org_id,
            "opening": o.title,
            "when": _match.start_text(
                booked[0].starts_at if booked else _like_starts_at(m, o)
            ),
            "found": _accepted(o.id),
            "needed": o.slots,
            "call": False,
        }
    call = _db.urgent_calls[m.urgent_call_id]
    org = _db.orgs[call.org_id]
    if org.deactivated_at:
        return None
    return {
        "org_id": org.id,
        "opening": _db.openings[call.opening_id].title,
        "when": urgent_when(call.starts_at),
        "found": _urgent_found(call.id),
        "needed": call.needed,
        "call": True,
    }


def _urgent_off_mac(uid):
    msg = f"urgent-off:{uid}".encode()
    return hmac.new(phone_hash_key().encode(), msg, hashlib.sha256).hexdigest()[:32]


def urgent_off_key(uid):
    """The signed key of an urgent email's unsubscribe link: "<uid>-<HMAC>"."""
    return f"{uid}-{_urgent_off_mac(uid)}"


def urgent_off_volunteer(key):
    """The volunteer an unsubscribe key was made for, or None for a forged or garbled
    one (or a deleted account)."""
    uid, _, mac = key.partition("-")
    if not (
        uid.isascii() and uid.isdigit() and len(uid) < 19
    ) or not hmac.compare_digest(mac.encode(), _urgent_off_mac(int(uid)).encode()):
        return None
    p = get_profile(int(uid))
    return p.id if p and p.role == "volunteer" else None


def urgent_off(key):
    """Turn last-minute calls off for the key's volunteer; False for a bad key."""
    uid = urgent_off_volunteer(key)
    if uid is None:
        return False
    _db.profiles.update(id=uid, urgent_on=False)
    return True


def urgent_email(uid):
    p = get_profile(uid)
    return p.email if p and p.role == "volunteer" else None


# notices to a nonprofit: recipient_id is the org's id, which may equal a volunteer's
_ORG_KINDS = "('likes', 'org-message', 'auto', 'cancel', 'withdrawn')"
# a claim still pending this long after was cut off (the server stopped): nobody sends it
STUCK = timedelta(minutes=15)


def _stuck(at):
    return (datetime.fromisoformat(at) - STUCK).isoformat(timespec="seconds")


def notification_claim(kind, key, recipient_id, at, cutoff=None, max_attempts=5):
    """Reserve one send for `key` at time `at`: the notification id, or None.

    A key sends once. A `failed` send, or one STUCK as pending, is reserved again until it
    has had `max_attempts`; a `deferred` one as often as it takes. With `cutoff` the key is
    a stream: whatever became of a send made before `cutoff`, it is reserved afresh.
    One conditional UPDATE decides, so two callers never both win.
    """
    with _db.db.conn:
        if not _db.notifications(where="key = ?", where_args=[key]):
            return _db.notifications.insert(
                _db.Notification(
                    kind=kind,
                    key=key,
                    recipient_id=recipient_id,
                    sent_at=at,
                    status="pending",
                    attempts=1,
                )
            ).id
        stuck = _stuck(at)
        # A deferred send is reserved again and keeps its attempts.
        _db.db.execute(
            "UPDATE notification SET status = 'pending', sent_at = ?, "
            "attempts = CASE WHEN ? IS NOT NULL AND sent_at < ? THEN 1 "
            "WHEN status = 'deferred' THEN coalesce(attempts, 1) "
            "ELSE coalesce(attempts, 0) + 1 END "
            "WHERE key = ? AND (status = 'deferred' "
            "OR ((status = 'failed' OR (status = 'pending' AND sent_at < ?)) "
            "AND coalesce(attempts, 0) < ?) "
            "OR (? IS NOT NULL AND status != 'cancelled' AND sent_at < ?))",
            [at, cutoff, cutoff, key, stuck, max_attempts, cutoff, cutoff],
        )
        if _db.db.conn.changes() != 1:
            return None
        return _db.notifications(where="key = ?", where_args=[key])[0].id


def notification_done(notification_id, status):
    _db.notifications.update(id=notification_id, status=status)


RETRY_FOR = timedelta(days=3)  # after this a notice is old news


def unsent(at, max_attempts):
    """[(kind, key)] of the notices that didn't go out and may still be tried at `at`
    (UTC): failed with tries left, deferred, or STUCK as pending. Oldest first."""
    stuck, oldest = _stuck(at), datetime.fromisoformat(at) - RETRY_FOR
    return [
        (r["kind"], r["key"])
        for r in _db.db.q(
            "SELECT kind, key FROM notification WHERE sent_at > ? AND (status = 'deferred' "
            "OR ((status = 'failed' OR (status = 'pending' AND sent_at < ?)) "
            "AND coalesce(attempts, 0) < ?)) ORDER BY sent_at, id",
            [oldest.isoformat(timespec="seconds"), stuck, max_attempts],
        )
    ]


def superseded(key):
    """True when a later notice of the same event ("<name>:<id>:<UTC time>") exists: it says
    what is true now, so the earlier one isn't tried again."""
    stem = key.split(":", 2)
    first = f"{stem[0]}:{stem[1]}:"
    return bool(
        _db.db.q(
            "SELECT 1 FROM notification WHERE key > ? AND substr(key, 1, ?) = ? LIMIT 1",
            [key, len(first), first],
        )
    )


def sms_number(uid):
    """The volunteer's phone, or None when they opted out, were deleted, or are no volunteer."""
    p = get_profile(uid)
    if not p or p.role != "volunteer" or p.sms_opted_out or not p.phone:
        return None
    return p.phone


def sms_opted_out(uid):
    """The number replied STOP: remember it so nothing texts it again."""
    _db.profiles.update(id=uid, sms_opted_out=1)


def match_notice(match_id):
    """{"volunteer_id", "org_id", "org", "opening", "status", "screening_pending",
    "silent", "meeting_place", "org_off", "closed", "gone", "lost"} of a match, or None.
    meeting_place is for a booked volunteer's notices only. gone: the volunteer's account
    was deleted or suspended, so the org's pages no longer show them. lost: when each shift
    still ahead that the end of this match cancelled was to start."""
    try:
        m = _db.matches[match_id]
        o = _db.openings[m.opening_id]
        org = _db.orgs[o.org_id]
    except NotFoundError:
        return None
    return {
        "volunteer_id": m.volunteer_id,
        "org_id": org.id,
        "org": org.name,
        "opening": o.title,
        "status": m.status,
        # held for the nonprofit's screening (decide): no shift was ever booked
        "screening_pending": m.screening_status == "pending",
        # a blocked volunteer's like never reaches the org; a deactivated org sends nothing
        "silent": bool(m.org_blind or org.deactivated_at),
        "meeting_place": o.meeting_place,
        "org_off": bool(org.deactivated_at),
        "closed": o.status == "closed",
        "gone": get_profile(m.volunteer_id) is None,
        "lost": _lost_shifts(m, org),
    }


def _lost_shifts(m, org):
    """The starts of the shifts ahead that match m lost at once: when the org was
    deactivated, when the match ended (_end_match leaves cancelled_at empty) or, on a match
    still accepted, when the opening closed. Never one cancelled by itself before that."""
    rows = _db.db.q(
        "SELECT starts_at, cancelled_at, cancelled_by FROM shift WHERE match_id = ? "
        "AND status = 'cancelled' AND starts_at > ? ORDER BY starts_at",
        [m.id, _local_now()],
    )
    if m.status != "accepted":
        off = org.deactivated_at
        return [
            r["starts_at"]
            for r in rows
            if r["cancelled_at"] is None or (off and r["cancelled_at"] >= off)
        ]
    rows = [r for r in rows if r["cancelled_by"] != m.volunteer_id]
    last = max((r["cancelled_at"] or "" for r in rows), default="")
    return [r["starts_at"] for r in rows if (r["cancelled_at"] or "") == last]


def org_pending_count(org_id):
    return _db.db.execute(
        "SELECT count(*) FROM match JOIN opening ON opening.id = match.opening_id "
        "WHERE opening.org_id = ? AND match.status = 'pending' "
        "AND coalesce(match.org_blind, 0) = 0",
        [org_id],
    ).fetchone()[0]


def active_org_name(org_id):
    """The org's name, or None once it is deactivated (or for no such org)."""
    rows = _db.orgs(where="id = ? AND deactivated_at IS NULL", where_args=[org_id])
    return rows[0].name if rows else None


def org_coordinator_emails(org_id):
    """[(coordinator's id, address)] of everyone who runs this org."""
    return [
        (p.id, p.email)
        for m in _db.org_members(where="org_id = ?", where_args=[org_id])
        if (p := get_profile(m.user_id)) and p.email
    ]


def due_reminders(first, last):
    """[(shift id, volunteer id)] of scheduled shifts of accepted matches starting between
    `first` and `last` (LA wall clock, "YYYY-MM-DDTHH:MM"), inclusive."""
    return [
        (r[0], r[1])
        for r in _db.db.execute(
            "SELECT shift.id, match.volunteer_id FROM shift "
            "JOIN match ON match.id = shift.match_id "
            "WHERE shift.status = 'scheduled' AND match.status = 'accepted' "
            "AND shift.starts_at BETWEEN ? AND ? ORDER BY shift.starts_at, shift.id",
            [first, last],
        )
    ]


def shift_notice(shift_id):
    """match_notice's keys and the shift's "match_id", "starts_at", "shift_status",
    "by_volunteer" (they cancelled it themselves) and "ahead", or None."""
    try:
        sh = _db.shifts[shift_id]
    except NotFoundError:
        return None
    info = match_notice(sh.match_id)
    return info and {
        **info,
        "match_id": sh.match_id,
        "starts_at": sh.starts_at,
        "shift_status": sh.status,
        "by_volunteer": sh.cancelled_by == info["volunteer_id"],
        "ahead": sh.starts_at > _local_now(),
    }


# --- trust and safety: reports, blocks, suspension, org verification, deletion ---------------

REASONS = [
    ("harassment", "Harassment"),
    ("no_show_pattern", "A pattern of no-shows"),
    ("unsafe", "I felt unsafe"),
    ("inappropriate_profile", "Inappropriate photo or profile"),
    ("spam", "Spam"),
    ("other", "Something else"),
]
MAX_DETAILS = 1000


def _org_blocked_volunteer(volunteer_id, org_id):
    """True when a coordinator of this org blocked the volunteer."""
    return bool(
        _db.blocks.count_where(
            "blocked_user_id = ? AND blocked_org_id = ?", [volunteer_id, org_id]
        )
    )


def _volunteer_blocked_org(volunteer_id, org_id):
    """True when the volunteer blocked the org."""
    return bool(
        _db.blocks.count_where(
            "blocker_id = ? AND blocked_user_id IS NULL AND blocked_org_id = ?",
            [volunteer_id, org_id],
        )
    )


def _blocked_either(volunteer_id, org_id):
    """True when a block stands either way between the volunteer and the org."""
    return _org_blocked_volunteer(volunteer_id, org_id) or _volunteer_blocked_org(
        volunteer_id, org_id
    )


def _match_and_opening(match_id):
    if not _is_id(match_id):
        raise PermissionError("no such match")
    try:
        m = _db.matches[match_id]
        return m, _db.openings[m.opening_id]
    except NotFoundError:
        raise PermissionError("no such match") from None


def _end_match(m, by, pending_to):
    """Close one pending or accepted match: pending becomes `pending_to` (declined or
    withdrawn), accepted becomes withdrawn, and its future shifts are cancelled."""
    if m.status == "pending" and pending_to == "declined":
        _db.matches.update(id=m.id, status="declined", decided_at=_now(), decided_by=by)
    elif m.status in ("pending", "accepted"):
        _db.matches.update(id=m.id, status="withdrawn", withdrawn_at=_now())
    else:
        return
    _db.db.execute(
        "UPDATE shift SET status = 'cancelled' "
        "WHERE match_id = ? AND status = 'scheduled' AND starts_at > ?",
        [m.id, _local_now()],
    )
    _sync_fill(m.opening_id)


def _checked_report_text(reason, details):
    if reason not in {r for r, _ in REASONS}:
        raise ValueError("choose a reason")
    if not isinstance(details, str) or len(details.strip()) > MAX_DETAILS:
        raise ValueError(f"details can be up to {MAX_DETAILS} characters")
    if BIDI.search(details):  # reordering characters can make a report read wrong
        raise ValueError("details hold a character we can't show")
    return details.strip()


REPORTS_PER_DAY = 10  # per reporter


def _add_report(reporter_id, match_id, reason, details, *, user_id=None, org_id=None):
    since = (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="seconds")
    if (
        _db.reports.count_where(
            "reporter_id = ? AND created_at > ?", [reporter_id, since]
        )
        >= REPORTS_PER_DAY
    ):
        raise ValueError(
            f"you can send {REPORTS_PER_DAY} reports a day; try again tomorrow"
        )
    if _db.reports.count_where(
        "reporter_id = ? AND match_id = ? AND status = 'open'", [reporter_id, match_id]
    ):
        return  # already open: a repeat adds nothing
    _db.reports.insert(
        _db.Report(
            reporter_id=reporter_id,
            target_user_id=user_id,
            target_org_id=org_id,
            match_id=match_id,
            reason=reason,
            details=details,
            status="open",
            created_at=_now(),
        )
    )


def org_match_volunteer(coordinator_uid, match_id):
    """The name the org sees of the volunteer on a match of the coordinator's org ("Sam
    L.", "Sam Lee" once accepted); PermissionError otherwise. A match its inbox doesn't
    list as theirs to see (org_inbox's rule: a like dropped unseen, withdrawn before a
    decision, a suspended or deleted volunteer) or one under a block either way shows
    BLOCKED_NAME: ids are sequential, and a report or block page must not name anyone
    the inbox wouldn't."""
    m, o = _match_and_opening(match_id)
    _member_of(coordinator_uid, o.org_id)
    p = _db.profiles[m.volunteer_id]
    listed = (
        not p.deleted_at
        and not p.suspended_at
        and not m.org_blind
        and (
            m.status in ("pending", "accepted", "declined")
            or (m.status == "withdrawn" and m.decided_at)
        )
    )
    if not listed or _match_blocked(m):
        return BLOCKED_NAME
    return volunteer_name(p.display_name, p.last_name, m.status == "accepted")


def report_org(uid, match_id, reason, details=""):
    """A volunteer reports the org of their own match. PermissionError for any other id,
    ValueError for a reason that is not one of REASONS or details over 1000 characters."""
    m, o = _match_and_opening(match_id)
    if m.volunteer_id != uid:
        raise PermissionError("not your match")
    details = _checked_report_text(reason, details)
    _add_report(uid, match_id, reason, details, org_id=o.org_id)


def report_volunteer(coordinator_uid, match_id, reason, details=""):
    """A coordinator reports the volunteer of a match of their org. Same errors."""
    m, o = _match_and_opening(match_id)
    _member_of(coordinator_uid, o.org_id)
    details = _checked_report_text(reason, details)
    _add_report(coordinator_uid, match_id, reason, details, user_id=m.volunteer_id)


def _add_block(**cols):
    try:
        _db.blocks.insert(_db.Block(created_at=_now(), **cols))
    except apsw.ConstraintError:
        pass  # already blocked


def _end_matches_at_org(volunteer_id, org_id, by, pending_to):
    """_end_match on each of the volunteer's pending and accepted matches at this org. The
    ids of those that were accepted, for the caller's notices."""
    return _end_matches(
        where="volunteer_id = ? AND status IN ('pending', 'accepted') "
        "AND opening_id IN (SELECT id FROM opening WHERE org_id = ?)",
        where_args=[volunteer_id, org_id],
        by=by,
        pending_to=pending_to,
    )


def _end_matches(where, where_args, by, pending_to):
    """_end_match on each match; the ids of those that were accepted."""
    ended = _db.matches(where=where, where_args=where_args)
    for m in ended:
        _end_match(m, by, pending_to)
    return [m.id for m in ended if m.status == "accepted"]


def block_org(uid, match_id):
    """A volunteer blocks the org of their own match: its openings leave their deck, their
    pending and accepted matches with it are withdrawn and their future shifts cancelled,
    and chat is read-only. The ids of the accepted ones, for the org's notices."""
    with _db.db.conn:
        m, o = _match_and_opening(match_id)
        if m.volunteer_id != uid:
            raise PermissionError("not your match")
        _add_block(blocker_id=uid, blocked_org_id=o.org_id)
        return _end_matches_at_org(uid, o.org_id, uid, "withdrawn")


def block_volunteer(coordinator_uid, match_id):
    """A coordinator blocks a match's volunteer for their org: their pending likes there are
    declined, an accepted match is withdrawn, and their future likes are silently dropped.
    The ids of the accepted ones, for the volunteer's notices."""
    with _db.db.conn:
        m, o = _match_and_opening(match_id)
        _member_of(coordinator_uid, o.org_id)
        _add_block(
            blocker_id=coordinator_uid,
            blocked_user_id=m.volunteer_id,
            blocked_org_id=o.org_id,
        )
        return _end_matches_at_org(
            m.volunteer_id, o.org_id, coordinator_uid, "declined"
        )


def _admin(uid):
    p = get_profile(uid)
    if not p or p.role != "admin":
        raise PermissionError("admins only")


def _volunteer(uid):
    """The volunteer's own profile; PermissionError for anyone else."""
    p = get_profile(uid)
    if p is None or p.role != "volunteer":
        raise PermissionError("not a volunteer")
    return p


def admin_blocks(admin_uid):
    """Every block, for the admin who may lift it: first names and org names only."""
    _admin(admin_uid)
    return [
        {
            "id": r["id"],
            "created_at": r["created_at"],
            "org": r["org"],
            "kind": "coordinator" if r["blocked_user_id"] else "volunteer",
            "volunteer": _first_name(r["vol"]),
        }
        for r in _db.db.query(
            "SELECT b.id, b.created_at, b.blocked_user_id, g.name AS org, "
            "(SELECT display_name FROM profile WHERE id = coalesce(b.blocked_user_id, b.blocker_id)) AS vol "
            "FROM block b JOIN org g ON g.id = b.blocked_org_id ORDER BY b.id DESC"
        )
    ]


def unblock(admin_uid, block_id):
    """Lift a block. Admin only; matches the block ended stay ended."""
    _admin(admin_uid)
    if not _is_id(block_id) or not _db.blocks.count_where("id = ?", [block_id]):
        raise LookupError("no such block")
    b = _db.blocks[block_id]
    _db.blocks.delete(block_id)
    if b.blocked_user_id:
        _refresh_retained(b.blocked_user_id)


def admin_reports(admin_uid):
    """Open reports, oldest first, with the least context a decision needs: the match, the
    opening, the reason, the details, and first names. No phones, emails or places."""
    _admin(admin_uid)
    out = []
    for r in _db.db.query(
        "SELECT r.id, r.match_id, r.reason, r.details, r.created_at, r.target_user_id, "
        "r.target_org_id, o.title, g.name AS org, "
        "(SELECT display_name FROM profile WHERE id = r.reporter_id) AS reporter, "
        "(SELECT display_name FROM profile WHERE id = m.volunteer_id) AS volunteer, "
        "(SELECT suspended_at FROM profile WHERE id = r.target_user_id) AS suspended, "
        "(SELECT photo_key FROM profile WHERE id = r.target_user_id) AS photo_key, "
        "g.deactivated_at "
        "FROM report r JOIN match m ON m.id = r.match_id "
        "JOIN opening o ON o.id = m.opening_id JOIN org g ON g.id = o.org_id "
        "WHERE r.status = 'open' ORDER BY r.id"
    ):
        by_volunteer = r["target_org_id"] is not None
        out.append(
            {
                "id": r["id"],
                "match_id": r["match_id"],
                "opening": r["title"],
                "org": r["org"],
                "reason": dict(REASONS).get(r["reason"], r["reason"]),
                "details": r["details"] or "",
                "created_at": r["created_at"],
                "reporter": _first_name(r["reporter"]),
                "by": "volunteer" if by_volunteer else "coordinator",
                "target": r["org"] if by_volunteer else _first_name(r["volunteer"]),
                "target_user_id": r["target_user_id"],
                "target_org_id": r["target_org_id"],
                "suspended": bool(r["suspended"]),
                "deactivated": bool(r["deactivated_at"]),
                "photo_key": r["photo_key"],  # the reported volunteer's, for review
            }
        )
    return out


def _open_report(admin_uid, report_id):
    _admin(admin_uid)
    if not _is_id(report_id):
        raise LookupError("no such report")
    found = _db.reports(where="id = ? AND status = 'open'", where_args=[report_id])
    if not found:
        raise LookupError("no such open report")
    return found[0]


def _resolve(admin_uid, where, args, status):
    _db.db.execute(
        f"UPDATE report SET status = ?, resolved_by = ?, resolved_at = ? "
        f"WHERE status = 'open' AND {where}",
        [status, admin_uid, _now(), *args],
    )


def dismiss_report(admin_uid, report_id):
    """Close one report with no action. LookupError unless it is open."""
    with _db.db.conn:
        r = _open_report(admin_uid, report_id)
        _resolve(admin_uid, "id = ?", [report_id], "dismissed")
        if r.target_user_id:
            _refresh_retained(r.target_user_id)


def suspend_target(admin_uid, report_id):
    """Suspend the reported user: they cannot sign in, every session ends, a volunteer's
    pending and accepted matches are withdrawn. Every open report on them is actioned. The
    ids of the accepted ones, for the orgs' notices."""
    with _db.db.conn:
        r = _open_report(admin_uid, report_id)
        uid = r.target_user_id
        if uid is None:
            raise ValueError("this report names an org, not a user")
        if _db.profiles[uid].role == "admin":
            raise PermissionError("an admin cannot be suspended here")
        _db.db.execute(
            "UPDATE profile SET suspended_at = ?, "
            "session_version = coalesce(session_version, 1) + 1 WHERE id = ?",
            [_now(), uid],
        )
        ended = _end_matches(
            "volunteer_id = ? AND status IN ('pending', 'accepted')",
            [uid],
            admin_uid,
            "withdrawn",
        )
        _resolve(admin_uid, "target_user_id = ?", [uid], "actioned")
        _refresh_retained(uid, suspended=True)  # a deleted account cannot come back
        return ended


def remove_reported_photo(admin_uid, report_id):
    """Delete the reported volunteer's photo (they may add another); this report is
    actioned. ValueError for a report on an org."""
    with _db.db.conn:
        r = _open_report(admin_uid, report_id)
        if r.target_user_id is None:
            raise ValueError("this report names an org, not a user")
        _drop_photo(_db.profiles[r.target_user_id].photo_key)
        _db.profiles.update(id=r.target_user_id, photo_key=None)
        _resolve(admin_uid, "id = ?", [report_id], "actioned")


def deactivate_target_org(admin_uid, report_id):
    """Deactivate the reported org: its openings close, every pending match is declined and
    every accepted one withdrawn (chat read-only, future shifts cancelled, no texts), it leaves
    every deck and cannot post, accept, schedule, mark or message. Every open report on it is
    actioned. The ids of the accepted matches, for the volunteers' notices."""
    with _db.db.conn:
        r = _open_report(admin_uid, report_id)
        org_id = r.target_org_id
        if org_id is None:
            raise ValueError("this report names a user, not an org")
        _db.db.execute(
            "UPDATE org SET deactivated_at = ? WHERE id = ?", [_now(), org_id]
        )
        _db.db.execute(
            "UPDATE shift SET status = 'cancelled', cancelled_at = ?, cancelled_by = ? "
            "WHERE status = 'scheduled' AND starts_at > ? AND match_id IN "
            "(SELECT m.id FROM match m JOIN opening o ON o.id = m.opening_id "
            "WHERE o.org_id = ?)",
            [_now(), admin_uid, _local_now(), org_id],
        )
        ended = _end_matches(
            "status IN ('pending', 'accepted') AND opening_id IN "
            "(SELECT id FROM opening WHERE org_id = ?)",
            [org_id],
            admin_uid,
            "declined",  # pending declined, accepted withdrawn
        )
        _db.db.execute(
            "UPDATE opening SET status = 'closed' WHERE org_id = ?", [org_id]
        )
        _resolve(admin_uid, "target_org_id = ?", [org_id], "actioned")
        return ended


def admin_orgs(admin_uid):
    """Every org with its EIN and verification state, for /admin/orgs. Admin only."""
    _admin(admin_uid)
    return [
        {
            "id": o.id,
            "name": o.name,
            "ein": o.ein or "",
            "verified": bool(o.verified_at),
            "deactivated": bool(o.deactivated_at),
        }
        for o in _db.orgs(order_by="id")
    ]


def _check_ein(ein):
    if not (isinstance(ein, str) and len(ein) == 9 and ein.isascii() and ein.isdigit()):
        raise ValueError("an EIN is nine digits")


def verify_org(org_id, ein):
    """Mark an org verified under this EIN (nine digits). Admin-only entry point, used by the
    admin page and scripts/verify_org.py. LookupError for an unknown org; ValueError for a
    malformed EIN or one another org already carries."""
    if not _is_id(org_id) or not org_exists(org_id):
        raise LookupError(f"no org {org_id}")
    _check_ein(ein)
    try:
        _db.db.execute(
            "UPDATE org SET ein = ?, verified_at = ? WHERE id = ?",
            [ein, _now(), org_id],
        )
    except apsw.ConstraintError:
        raise ValueError("another org already has that EIN") from None


def upsert_imported_org(ein, name, city, zip_code, ntee_code, cause, lat, lon):
    """scripts/import_orgs.py's one write: "created" or "updated", keyed by EIN.

    A new org is unverified and unclaimed, with intro "cold" and its one cause. An org that
    already exists gets only its ProPublica record refreshed (name, city, ZIP, NTEE code,
    place): its cause, intro, about and verification stay as an admin left them.
    ValueError for a malformed EIN or an unknown cause.
    """
    _check_ein(ein)
    if not (isinstance(name, str) and name.strip()):
        raise ValueError("a name")
    if not _db.causes(where="slug = ?", where_args=[cause]):
        raise ValueError(f"no cause {cause!r}")
    record = {
        "name": name.strip(),
        "city": city,
        "zip": zip_code,
        "ntee_code": ntee_code,
        "lat": lat,
        "lon": lon,
    }
    found = _db.orgs(where="ein = ?", where_args=[ein])
    if found:
        _db.orgs.update(id=found[0].id, **record)
        return "updated"
    _db.orgs.insert(
        _db.Org(
            ein=ein,
            causes=json.dumps([cause]),
            intro="cold",
            created_at=_now(),
            **record,
        )
    )
    return "created"


CLAIM_LIMITS = {"org_name": 200, "name": 80, "email": 254}  # name: as a coordinator's


def submit_claim(ein, org_name, name, email, phone=""):
    """A pending ClaimRequest from the public claim page. Nothing is checked against the orgs
    and nothing is reported back, so the page can't reveal which EINs exist or are claimed.
    A repeat of a pending request (same EIN and email) is dropped. ValueError for a
    malformed EIN or an over-long or empty field (the route has checked them already)."""
    _check_ein(ein)
    fields = {"org_name": org_name, "name": name, "email": email.strip().lower()}
    for key, limit in CLAIM_LIMITS.items():
        if not 0 < len(fields[key]) <= limit:
            raise ValueError(key)
    if hidden_chars(fields["org_name"]) or hidden_chars(fields["name"]):
        raise ValueError("a hidden or special character")
    if _db.claim_requests(
        where="status = 'pending' AND ein = ? AND email = ?",
        where_args=[ein, fields["email"]],
    ):
        return
    _db.claim_requests.insert(
        _db.ClaimRequest(
            ein=ein, phone=phone, status="pending", created_at=_now(), **fields
        )
    )


def _live_members(org_id):
    """[{"name", "role"}] of an org's members who can still sign in, oldest first."""
    return [
        {"name": r["display_name"] or "(no name yet)", "role": r["role"]}
        for r in _db.db.q(
            "SELECT p.display_name, m.role FROM org_member m JOIN profile p "
            "ON p.id = m.user_id WHERE m.org_id = ? AND p.deleted_at IS NULL "
            "AND p.suspended_at IS NULL ORDER BY m.id",
            [org_id],
        )
    ]


def live_holders(email):
    """Ids of the live (not deleted) profiles whose address is this lowercased one: where
    mail to it goes, a volunteer's (urgent_email) and staff's alike (profile.email)."""
    return {
        r["id"]
        for r in _db.db.q(
            "SELECT id FROM profile WHERE lower(email) = ? AND deleted_at IS NULL",
            [email],
        )
    }


def _mixes_demo(org_id, email):
    """Whether adding this address would put a demo address (config.demo_address) and
    another in one org's team, deleted members included, as _hidden_in_demo counts them:
    anyone may sign in as a demo address, so they must never see a tester's likes."""
    emails = _db.db.q(
        "SELECT p.email FROM org_member m JOIN profile p ON p.id = m.user_id "
        "WHERE m.org_id = ?",
        [org_id],
    )
    demo = demo_address(email)
    return any(demo_address(r["email"] or "") != demo for r in emails)


def _members_text(members):
    return ", ".join(f"{m['name']} ({m['role']})" for m in members)


def _claim_org(ein):
    found = _db.orgs(where="ein = ?", where_args=[ein])
    return found[0] if found else None


def admin_claims(admin_uid):
    """Pending claims, oldest first, each beside the org its EIN names (None when no org
    has that EIN) and the people who can already sign in to it."""
    _admin(admin_uid)
    out = []
    for c in _db.claim_requests(where="status = 'pending'", order_by="id"):
        org = _claim_org(c.ein)
        out.append(
            {
                "id": c.id,
                "ein": c.ein,
                "org_name": c.org_name,
                "name": c.name,
                "email": c.email,
                "phone": c.phone or "",
                "created_at": c.created_at,
                "org": {
                    "name": org.name,
                    "city": org.city or "",
                    "ntee": org.ntee_code or "",
                    "verified": bool(org.verified_at),
                    "deactivated": bool(org.deactivated_at),
                }
                if org
                else None,
                "members": _live_members(org.id) if org else [],
                "suspended": mailbox_suspended(c.email),
                "volunteer": _gives_volunteer_staff_links(c.email),
            }
        )
    return out


def _pending_claim(claim_id):
    found = (
        _db.claim_requests(where="id = ? AND status = 'pending'", where_args=[claim_id])
        if _is_id(claim_id)
        else []
    )
    if not found:
        raise LookupError(f"no pending claim {claim_id}")
    return found[0]


def approve_claim(admin_uid, claim_id, confirm_claimed=False, confirm_volunteer=False):
    """Admin approval: the only way a claimant gets membership. Creates or links the
    coordinator, adds them to the org (owner when it has no live owner, else coordinator),
    verifies the org if it is not yet, and returns (profile id, email, org name) for the
    approval email.

    LookupError for a claim that is not pending; ValueError when no org has the EIN, the org
    is deactivated, the address is an admin's or a suspended coordinator's, the org
    already has someone who can sign in (an owner or a coordinator) and confirm_claimed is
    false, a volunteer signs in with the address (_gives_volunteer_staff_links) and
    confirm_volunteer is false, or a suspended account holds its mailbox
    (mailbox_suspended), confirmed or not."""
    _admin(admin_uid)
    c = _pending_claim(claim_id)
    org = _claim_org(c.ein)
    if org is None:
        raise ValueError("no org has that EIN; import it or reject the request")
    if org.deactivated_at:
        raise ValueError("that org is deactivated")
    members = _live_members(org.id)
    if members and not confirm_claimed:
        raise ValueError(
            f"already claimed by {_members_text(members)}: confirm to add another person"
        )
    if _db.profiles(
        where="role = 'coordinator' AND lower(email) = ? AND suspended_at IS NOT NULL "
        "AND deleted_at IS NULL",
        where_args=[c.email],
    ):
        raise ValueError("that address belongs to a suspended coordinator")
    if mailbox_suspended(c.email):
        raise ValueError("that address belongs to a suspended volunteer: decline it")
    if demo_matches() and _mixes_demo(org.id, c.email):
        raise ValueError(
            "on staging a nonprofit's team is all demo addresses or none, and this "
            "claim would mix them: decline it"
        )
    if not confirm_volunteer and _gives_volunteer_staff_links(c.email):
        raise ValueError(
            "this person already volunteers with this address: read the warning, tick "
            '"Yes, make it a coordinator sign-in", then tap Approve again'
        )
    has_owner = any(m["role"] == "owner" for m in members)
    with _db.db.conn:
        existing = coordinator_by_email(c.email)
        uid = add_coordinator(
            c.email,
            org.id,
            "coordinator" if has_owner else "owner",
            # a name from before claims were checked, unfit to show: they add their own
            name=""
            if existing or len(c.name) > CLAIM_LIMITS["name"] or hidden_chars(c.name)
            else c.name,
            phone="" if existing else (c.phone or ""),
            allow_volunteer=confirm_volunteer,
        )
        if not org.verified_at:
            _db.orgs.update(id=org.id, verified_at=_now())
        _db.claim_requests.update(
            id=c.id,
            status="approved",
            org_id=org.id,
            decided_at=_now(),
            decided_by=admin_uid,
        )
    return uid, c.email, org.name


def reject_claim(admin_uid, claim_id):
    """Record a rejection; the claimant's email, for the notice. LookupError for a claim
    that is not pending."""
    _admin(admin_uid)
    c = _pending_claim(claim_id)
    _db.claim_requests.update(
        id=c.id, status="rejected", decided_at=_now(), decided_by=admin_uid
    )
    return c.email


def claim_for_approval(admin_uid, claim_id):
    """(EIN, typed org name, {"name", "city"} of the org with that EIN or None) of a
    pending claim. With None, approving imports the org from ProPublica first
    (app/org_import.py, outside the data lock). LookupError when the claim is not pending."""
    _admin(admin_uid)
    c = _pending_claim(claim_id)
    org = _claim_org(c.ein)
    return (
        c.ein,
        c.org_name,
        {"name": org.name, "city": org.city or ""} if org else None,
    )


CLAIM_KEEP_DAYS = 90


def scrub_decided_claims(days=CLAIM_KEEP_DAYS):
    """Blank the name, email and phone of claims decided more than `days` ago. How many."""
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    return len(
        _db.db.q(
            "UPDATE claim_request SET name = NULL, email = NULL, phone = NULL "
            "WHERE status != 'pending' AND decided_at < ? "
            "AND (name IS NOT NULL OR email IS NOT NULL OR phone IS NOT NULL) RETURNING id",
            [cutoff],
        )
    )


def verify_org_as(admin_uid, org_id, ein):
    """verify_org for the admin page: PermissionError unless admin_uid is an admin."""
    _admin(admin_uid)
    verify_org(org_id, ein)


PLACEHOLDER = "[message removed]"


def _phone_hash(phone):
    return hmac.new(phone_hash_key().encode(), phone.encode(), "sha256").hexdigest()


def _identity_hash(provider, subject):
    """An emailed link's identity is hashed by its mailbox (forms.abuse_key), so a kept
    suspension or block can't be dodged with a +tag or Gmail's dots."""
    if provider == EMAIL_SIGN_IN:
        subject = abuse_key(subject)
    key = f"{provider}:{subject}".encode()
    return hmac.new(phone_hash_key().encode(), key, "sha256").hexdigest()


def _retained_identity(claims):
    kept = _db.retained_identities(
        where="hash = ?", where_args=[_identity_hash(claims.provider, claims.subject)]
    )
    return kept[0] if kept else None


# What a deleted account leaves behind when a block, a report or a suspension must outlive
# it: keyed hashes of its phone and of its provider sign-ins
RETAINED = ("retained_phone_hash", "retained_identity_hash")


def _blocks_against(uid):
    return [
        [b.blocker_id, b.blocked_org_id]
        for b in _db.blocks(where="blocked_user_id = ?", where_args=[uid])
    ]


def _reports_against(uid):
    return _db.reports.count_where(
        "target_user_id = ? AND status IN ('open', 'actioned')", [uid]
    )


def _retain(table, key_hash, uid, suspended):
    """Keep a keyed hash of a deleted account's phone or sign-in only when a block, a
    report that is open or actioned, a suspension, a parent's no or having been a student
    must outlive the account. Never the number or the subject."""
    blocks, reports = _blocks_against(uid), _reports_against(uid)
    teen = teen_of(uid)
    # a mark from an account deleted before this one stays: replacing it would undo it
    was = _db.db.q(
        f"SELECT reason, created_at, profile_id FROM {table} WHERE hash = ?", [key_hash]
    )
    before = set(was[0]["reason"].split(", ")) if was else set()
    student = teen is not None or WAS_STUDENT in before
    no = NO_FROM_PARENT in before or (
        teen is not None and teen.status in ("refused", "withdrawn")
    )
    if not (blocks or reports or suspended or no or student):
        return
    if STUDENT_MARKS & before and was[0]["profile_id"] != uid:
        # the same person's earlier account: its other student-only hashes follow this
        # one, so clearing the student (student_turned_18) reaches them all
        only = [NO_FROM_PARENT, WAS_STUDENT, f"{NO_FROM_PARENT}, {WAS_STUDENT}"]
        for t in RETAINED:
            _db.db.execute(
                f"UPDATE {t} SET profile_id = ? "
                "WHERE profile_id = ? AND reason IN (?, ?, ?)",
                [uid, was[0]["profile_id"], *only],
            )
    reason = ", ".join(
        x
        for x, on in (
            ("block", blocks),
            ("report", reports),
            ("suspended", suspended),
            (NO_FROM_PARENT, no),
            (WAS_STUDENT, student),
        )
        if on
    )
    _db.db.execute(
        f"INSERT OR REPLACE INTO {table} "
        "(hash, profile_id, reason, blocks_json, suspended, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            key_hash,
            uid,
            reason,
            json.dumps(blocks),
            int(suspended),
            # the four years count from the first account that said "student"
            was[0]["created_at"] if (no or student) and teen is None else _now(),
        ],
    )


def _retain_phone(uid, phone, suspended):
    _retain("retained_phone_hash", _phone_hash(phone), uid, suspended)


def _retain_identity(uid, provider, subject, suspended):
    _retain("retained_identity_hash", _identity_hash(provider, subject), uid, suspended)


def _refresh_retained(uid, suspended=False):
    """After a report is dismissed, a block lifted or a deleted account suspended: bring the
    kept hashes of profile `uid` in line, or drop them when nothing needs them any more."""
    rows = [
        (table, row)
        for table in RETAINED
        for row in _db.db.q(
            f"SELECT hash, suspended, reason FROM {table} WHERE profile_id = ?", [uid]
        )
    ]
    if not rows:
        return
    blocks, reports = _blocks_against(uid), _reports_against(uid)
    for table, row in rows:
        sus = bool(row["suspended"]) or suspended
        if blocks or sus or reports or STUDENT_MARKS & set(row["reason"].split(", ")):
            _db.db.execute(
                f"UPDATE {table} SET blocks_json = ?, suspended = ? WHERE hash = ?",
                [json.dumps(blocks), int(sus), row["hash"]],
            )
        else:
            _db.db.execute(f"DELETE FROM {table} WHERE hash = ?", [row["hash"]])


def delete_account(uid):
    """A volunteer deletes their own account.

    Soft-deleted, with every personal column scrubbed (kept: the answers the metrics group
    by), and their photos deleted. Pending and accepted matches are withdrawn and future
    shifts cancelled, their
    message bodies are replaced, texts still queued for them are cancelled, their
    screenings are deleted (the rows, each match's screening status, and the chat's
    system lines about it), and every session ends. They can sign up again later as a
    new profile (a student's sign-in, not as an adult: _student_refusal). The ids of the
    accepted matches this ended, for the orgs' notices.
    """
    with _db.db.conn:
        try:
            p = _db.profiles[uid] if _is_id(uid) else None
        except NotFoundError:
            p = None
        if p is None or p.role != "volunteer":
            raise PermissionError("not a volunteer")
        if p.deleted_at:
            return []
        if p.phone:
            _retain_phone(uid, p.phone, bool(p.suspended_at))
        for i in _db.identities(where="user_id = ?", where_args=[uid]):
            _retain_identity(uid, i.provider, i.subject, bool(p.suspended_at))
            if i.provider != EMAIL_SIGN_IN and i.email:  # Google's or Apple's, verified
                # so an emailed-link sign-up to that address brings them back too
                _retain_identity(uid, EMAIL_SIGN_IN, i.email, bool(p.suspended_at))
        ended = _end_matches(
            "volunteer_id = ? AND status IN ('pending', 'accepted')",
            [uid],
            uid,
            "withdrawn",
        )
        _db.db.execute(
            "UPDATE message SET body = ? WHERE sender_id = ?", [PLACEHOLDER, uid]
        )
        _db.db.execute(
            "UPDATE notification SET status = 'cancelled' WHERE recipient_id = ? "
            f"AND kind NOT IN {_ORG_KINDS} "
            "AND status IN ('pending', 'failed', 'deferred')",
            [uid],
        )
        _db.db.execute("DELETE FROM login_token WHERE user_id = ?", [uid])
        # a link sent to the account's address must not sign it up again once deleted
        _db.db.execute(
            "DELETE FROM login_token WHERE email IN (SELECT subject FROM identity "
            "WHERE user_id = ? AND provider = ?)",
            [uid, EMAIL_SIGN_IN],
        )
        _db.db.execute("DELETE FROM identity WHERE user_id = ?", [uid])
        _db.db.execute("DELETE FROM place WHERE user_id = ?", [uid])
        _db.db.execute("DELETE FROM teen WHERE user_id = ?", [uid])  # the parent's too
        _drop_saved(uid)
        # certificates carry the name and every shift: withdrawn, and nothing left to read
        _db.db.execute(
            "UPDATE certificate SET withdrawn_at = coalesce(withdrawn_at, ?), "
            "snapshot = NULL, signature = NULL WHERE volunteer_id = ?",
            [_now(), uid],
        )
        # a screening names the org, its kind and the date: nothing of it stays, on
        # the match or in the lines decide, confirm_screening and close_opening wrote
        _db.db.execute("DELETE FROM screening WHERE volunteer_id = ?", [uid])
        _db.db.execute(
            "UPDATE match SET screening_status = NULL WHERE volunteer_id = ?", [uid]
        )
        _db.db.execute(
            "UPDATE message SET body = ? WHERE sender_id = ? "
            "AND match_id IN (SELECT id FROM match WHERE volunteer_id = ?) "
            "AND (body LIKE 'Screening confirmed%' "
            "OR body LIKE '% needs to confirm your screening%' "
            "OR body LIKE '% confirmed your screening.')",
            [PLACEHOLDER, SYSTEM_SENDER, uid],
        )
        _db.db.execute(
            "DELETE FROM photo WHERE owner_kind = 'volunteer' AND owner_id = ?", [uid]
        )
        _db.db.execute(
            "UPDATE profile SET deleted_at = ?, phone = NULL, email = NULL, "
            "display_name = NULL, contact_phone = NULL, lat = NULL, lon = NULL, "
            "neighborhood = NULL, other_causes = NULL, language_other = NULL, "
            "free_dates = NULL, verified_hours = NULL, name_changed_at = NULL, "
            "last_name = NULL, pronouns = NULL, bio = NULL, interests = NULL, "
            "photo_key = NULL, "
            "session_version = coalesce(session_version, 1) + 1 WHERE id = ?",
            [_now(), uid],
        )
        return ended


def remove_coordinator(email):
    """Admin-only entry point (scripts/remove_coordinator.py): delete a coordinator's account.

    Soft-deleted and scrubbed like a volunteer's, taken out of every org, signed out at
    once. Their messages stay: they are the org's side of the record. LookupError when there
    is no such coordinator."""
    uid = coordinator_by_email(email)
    if not uid:
        raise LookupError(f"no coordinator {email}")
    with _db.db.conn:
        _db.db.execute(
            "UPDATE claim_request SET name = NULL, email = NULL, phone = NULL "
            "WHERE lower(email) = ?",
            [email.strip().lower()],
        )
        _db.db.execute("DELETE FROM org_member WHERE user_id = ?", [uid])
        _db.db.execute("DELETE FROM login_token WHERE user_id = ?", [uid])
        _db.db.execute(
            "UPDATE profile SET deleted_at = ?, email = NULL, display_name = NULL, "
            "contact_phone = NULL, session_version = coalesce(session_version, 1) + 1 "
            "WHERE id = ?",
            [_now(), uid],
        )
    return uid


# --- photos ------------------------------------------------------------------------------


def store_photo(owner_kind, owner_id, processed):
    """Insert a re-encoded picture (photos.Processed) under a new random key; the key.
    Callers point a row at it (scripts/demo.py too, for the orgs it seeds)."""
    key = _photos.new_key()
    _db.photos.insert(
        _db.Photo(
            key=key,
            owner_kind=owner_kind,
            owner_id=owner_id,
            full=processed.full,
            thumb=processed.thumb,
            sha256=hashlib.sha256(processed.full).hexdigest(),
            created_at=_now(),
        )
    )
    return key


def _drop_photo(key):
    if key:
        _db.db.execute("DELETE FROM photo WHERE key = ?", [key])


def set_volunteer_photo(uid, processed):
    """The volunteer's photo becomes this one, under a new key; the old one is deleted."""
    with _db.db.conn:
        p = _volunteer(uid)
        key = store_photo("volunteer", uid, processed)
        _db.profiles.update(id=uid, photo_key=key)
        _drop_photo(p.photo_key)
    return key


def remove_volunteer_photo(uid):
    with _db.db.conn:
        p = _volunteer(uid)
        _drop_photo(p.photo_key)
        _db.profiles.update(id=uid, photo_key=None)


def coordinator_org(coordinator_uid, org_id):
    """An org this coordinator belongs to; PermissionError for any other id."""
    if not _is_id(org_id):
        raise PermissionError("no such org")
    _member_of(coordinator_uid, org_id)
    return _db.orgs[org_id]


def set_org_picture(coordinator_uid, org_id, which, processed):
    """The org's logo or photo (which: logo | photo) becomes this one; the old one goes."""
    column = {"logo": "logo_key", "photo": "photo_key"}[which]
    with _db.db.conn:
        org = coordinator_org(coordinator_uid, org_id)
        key = store_photo(f"org_{which}", org_id, processed)
        _db.orgs.update(id=org_id, **{column: key})
        _drop_photo(getattr(org, column))
    return key


def set_org_details(
    coordinator_uid,
    org_id,
    about,
    website,
    confirms_hours,
    address="",
    email="",
    calfresh=False,
    medi_cal=False,
):
    """About text, website (https, or None), whether the org can confirm volunteer hours
    (and says they can be used for CalFresh or Medi-Cal, kept only when it does), and the street address and contact email its hours certificates print, of an org this
    coordinator belongs to."""
    with _db.db.conn:
        coordinator_org(coordinator_uid, org_id)
        _db.orgs.update(
            id=org_id,
            about=about,
            website=website,
            confirms_hours=confirms_hours,
            calfresh_hours=confirms_hours and calfresh,
            medi_cal_hours=confirms_hours and medi_cal,
            street_address=address or None,
            hours_email=email or None,
        )


def coordinator_opening(coordinator_uid, opening_id):
    """An opening of one of the coordinator's orgs; PermissionError for any other id."""
    if not _is_id(opening_id):
        raise PermissionError("no such opening")
    try:
        o = _db.openings[opening_id]
    except NotFoundError:
        raise PermissionError("no such opening") from None
    _member_of(coordinator_uid, o.org_id)
    return o


def opening_card(coordinator_uid, opening_id):
    """deck()'s card of the coordinator's own opening, as it looks to someone it has no
    special reasons for: its causes and "Confirms your hours", no distance."""
    o = coordinator_opening(coordinator_uid, opening_id)
    org = _db.orgs[o.org_id]
    slugs = json.loads(o.causes or "[]")
    return {
        "id": o.id,
        "title": o.title,
        "org": org.name,
        "slugs": slugs,
        "starts_at": o.starts_at,
        "duration_minutes": o.duration_minutes,
        "neighborhood": o.neighborhood,
        "slots": o.slots,
        "remote": bool(o.remote),
        "distance": None,
        "about": o.about,
        "orientation": o.orientation_required,
        "screening": (o.screening_kind or "other") if o.screening_required else None,
        "why": [
            {"text": label, "slug": slug}
            for label, slug in zip(cause_labels(slugs), slugs, strict=True)
        ]
        + _confirms_hours(org),
        "photo": o.photo_key or org.photo_key,
        "logo": org.logo_key,
        "event_url": o.event_url,
        "booked": BOOKS_ITSELF if _books_itself(o) else None,
    }


def set_opening_photo(coordinator_uid, opening_id, processed):
    with _db.db.conn:
        o = coordinator_opening(coordinator_uid, opening_id)
        key = store_photo("opening", opening_id, processed)
        _db.openings.update(id=opening_id, photo_key=key)
        _drop_photo(o.photo_key)
    return key


def set_opening_link(coordinator_uid, opening_id, url):
    """The event's page as the org advertises it (https, checked by the caller), or None."""
    with _db.db.conn:
        coordinator_opening(coordinator_uid, opening_id)
        _db.openings.update(id=opening_id, event_url=url)


def dismiss_photo_nudge(uid):
    _db.profiles.update(id=uid, photo_nudge_dismissed_at=_now())


def _sees_volunteer(viewer, volunteer_id):
    """A volunteer's photo is theirs, an admin's, and a coordinator's whose org can see one
    of their matches in its inbox (pending, accepted, declined, or withdrawn after the org
    decided), not org_blind, and with no block between them either way. Not once the org is
    deactivated, or the student's parent said no or withdrew."""
    if viewer.id == volunteer_id or viewer.role == "admin":
        return True
    if viewer.role != "coordinator":
        return False
    return bool(
        _db.db.execute(
            "SELECT 1 FROM match m JOIN opening o ON o.id = m.opening_id "
            "JOIN org_member om ON om.org_id = o.org_id AND om.user_id = ? "
            "WHERE m.volunteer_id = ? AND coalesce(m.org_blind, 0) = 0 "
            "AND (m.status IN ('pending', 'accepted', 'declined') "
            "OR (m.status = 'withdrawn' AND m.decided_at IS NOT NULL)) "
            f"AND NOT {_ORG_OFF} "
            "AND NOT EXISTS (SELECT 1 FROM teen t WHERE t.user_id = m.volunteer_id "
            "AND t.status IN ('refused', 'withdrawn')) "
            "AND NOT EXISTS (SELECT 1 FROM block b WHERE b.blocked_user_id = ? "
            "AND b.blocked_org_id = o.org_id) "
            "AND NOT EXISTS (SELECT 1 FROM block b WHERE b.blocker_id = ? "
            "AND b.blocked_user_id IS NULL AND b.blocked_org_id = o.org_id) LIMIT 1",
            [viewer.id, volunteer_id, volunteer_id, volunteer_id],
        ).fetchone()
    )


def photo_for(viewer_uid, key, thumb=False):
    """(JPEG bytes, ETag, a volunteer's?) of the photo `key` when this signed-in viewer
    may see it, else None: a photo they may not see and one that doesn't exist look the
    same."""
    viewer = get_profile(viewer_uid) if _is_id(viewer_uid) else None
    if viewer is None or not _photos.is_key(key):
        return None
    row = _db.db.execute(
        f"SELECT owner_kind, owner_id, {'thumb' if thumb else 'full'}, sha256 "
        "FROM photo WHERE key = ?",
        [key],
    ).fetchone()
    if row is None:
        return None
    kind, owner_id, jpeg, sha = row
    # An org's logo and photo and an opening's photo are public to anyone signed in.
    if kind == "volunteer":
        owner = get_profile(owner_id)  # None once deleted or suspended
        if (owner is None and viewer.role != "admin") or not _sees_volunteer(
            viewer, owner_id
        ):
            return None
    return jpeg, f'"{sha}{"-t" if thumb else ""}"', kind == "volunteer"


RATE_KEEP_SECONDS = 24 * 3600  # the longest window in app/security.py


def rate_take(keys, now, record=True):
    """The first key that already holds `limit` events within its window, counting nothing;
    else None, after counting one event under every key (unless `record` is False).
    keys: [(key, limit, window_seconds)].
    """
    _db.db.execute("DELETE FROM rate_event WHERE at < ?", [now - RATE_KEEP_SECONDS])
    for key, limit, window in keys:
        (row,) = _db.db.q(
            "SELECT count(*) AS n FROM rate_event WHERE key = ? AND at > ?",
            [key, now - window],
        )
        if row["n"] >= limit:
            return key
    if record:
        with _db.db.conn:
            for key, _, _ in keys:
                _db.rate_events.insert(key=key, at=now)
    return None


def rate_forget(keys):
    """Drop every event counted under these keys."""
    for key in keys:
        _db.rate_events.delete_where("key = ?", [key])


# --- the demo: development, test and a preview only (config.demo_matches) -------------

# Stand-in coordinators the demo seed gives every org but the demo coordinator's: nobody
# signs in as them, and their orgs say yes to a like by themselves (demo_accept_due).
DEMO_TEAM_DOMAIN = "team.demo.causematch.test"
DEMO_ACCEPT_AFTER = timedelta(seconds=4)  # how long a demo team takes to say yes
DEMO_ACCEPT_WITHIN = timedelta(hours=1)  # a like older than this is left pending
DEMO_WELCOME = "Hi {}! Thanks for signing up. We'll see you there, and you can ask us anything here."
DEMO_COPIES = 200  # demo volunteers kept at once; past it the oldest is reused
# Their numbers: exchange 000 is no real number, and the sign-in form refuses it
DEMO_PHONE_PREFIX = "+1310000"


# The demo seed's own volunteers (demo_seed: ME_PHONE, 0101 to 0103, STUDENT_PHONE)
DEMO_SEEDED_PHONES = frozenset(f"+1310555010{n}" for n in range(5))


def _hidden_in_demo(uid, org_id):
    """While config.demo_matches is on, anyone may sign in as a demo org's coordinator
    (the one-tap button, a demo address's on-page link): a like from someone who is not a
    demo person (a tester with their own address or number) at an org with a member at a
    demo address (config.demo_address) is made blind, like a blocked one, so no demo org
    ever sees their name, photo or count. An org claimed on the preview by a tester's own
    address sees them, so the whole journey can be rehearsed. Off: False, as
    production."""
    if not demo_matches():
        return False
    phone = (get_profile(uid) or _db.profiles[uid]).phone or ""
    if phone.startswith(DEMO_PHONE_PREFIX) or phone in DEMO_SEEDED_PHONES:
        return False
    members = _db.db.q(  # deleted members too: once a demo org, always one
        "SELECT p.email FROM org_member m JOIN profile p ON p.id = m.user_id "
        "WHERE m.org_id = ?",
        [org_id],
    )
    return any(demo_address(r["email"] or "") for r in members)


def is_demo_volunteer(uid):
    """True for a demo copy (new_demo_volunteer): only its likes are auto-accepted."""
    p = get_profile(uid)
    return bool(p and (p.phone or "").startswith(DEMO_PHONE_PREFIX))


def demo_team(org_id):
    """The org's stand-in demo coordinator (an address at DEMO_TEAM_DOMAIN), else None."""
    rows = _db.db.q(
        "SELECT p.id FROM org_member m JOIN profile p ON p.id = m.user_id "
        "WHERE m.org_id = ? AND p.email LIKE ? AND p.deleted_at IS NULL "
        "ORDER BY p.id LIMIT 1",
        [org_id, f"%@{DEMO_TEAM_DOMAIN}"],
    )
    return rows[0]["id"] if rows else None


def _drop_demo_volunteer(uid):
    """One demo volunteer and every row of theirs, gone; the openings they held reopen."""
    held = {
        m.opening_id for m in _db.matches(where="volunteer_id = ?", where_args=[uid])
    }
    theirs = "(SELECT id FROM match WHERE volunteer_id = ?)"
    for sql, n in (
        (f"DELETE FROM message WHERE match_id IN {theirs}", 1),
        (f"DELETE FROM shift WHERE match_id IN {theirs}", 1),
        ("DELETE FROM match WHERE volunteer_id = ?", 1),
        ("DELETE FROM swipe WHERE volunteer_id = ?", 1),
        ("DELETE FROM place WHERE user_id = ?", 1),
        ("DELETE FROM teen WHERE user_id = ?", 1),
        ("DELETE FROM saved_like WHERE volunteer_id = ?", 1),
        ("DELETE FROM certificate WHERE volunteer_id = ?", 1),
        ("DELETE FROM screening WHERE volunteer_id = ?", 1),
        ("DELETE FROM photo WHERE owner_kind = 'volunteer' AND owner_id = ?", 1),
        ("DELETE FROM deck_empty WHERE volunteer_id = ?", 1),
        (
            f"DELETE FROM notification WHERE recipient_id = ? AND kind NOT IN {_ORG_KINDS}",
            1,
        ),
        ("DELETE FROM report WHERE reporter_id = ? OR target_user_id = ?", 2),
        ("DELETE FROM block WHERE blocker_id = ? OR blocked_user_id = ?", 2),
        ("DELETE FROM profile WHERE id = ?", 1),
    ):
        _db.db.execute(sql, [uid] * n)
    for opening_id in held:
        _sync_fill(opening_id)


def new_demo_volunteer():
    """A new, empty volunteer profile for one visitor of a demo (demo_seed fills it in),
    under a number nobody can sign in with. With DEMO_COPIES of them already, the oldest is
    dropped and its number reused, so a busy preview stays bounded. A copy is signed in
    once, when it is made, so the oldest is also the one least recently signed in. Demo
    only."""
    if not demo_matches():
        raise PermissionError("demo and preview only")
    with _db.db.conn:
        taken = _db.profiles(
            where="phone LIKE ? AND deleted_at IS NULL",
            where_args=[DEMO_PHONE_PREFIX + "%"],
            order_by="id",
        )
        used = {p.phone for p in taken}
        phone = next(
            (
                f"{DEMO_PHONE_PREFIX}{n:04d}"
                for n in range(DEMO_COPIES)
                if f"{DEMO_PHONE_PREFIX}{n:04d}" not in used
            ),
            None,
        )
        if phone is None:
            phone = taken[0].phone
            _drop_demo_volunteer(taken[0].id)
        return _db.profiles.insert(
            _db.Profile(
                role="volunteer", phone=phone, session_version=1, created_at=_now()
            )
        ).id


def arrive_with_history(uid, coordinator_uid):
    """The history a demo copy arrives with (demo_seed.demo_volunteer): a match accepted
    15 days ago on the coordinator's org's first opening, whatever that opening's status
    now, and one shift 14 days ago, completed with its hours confirmed. Both already seen,
    takeover and Matches tab. The match.

    Rows written here, not through swipe and decide: the history must not depend on what
    the opening is today (filled, closed, carrying an urgent call) nor leave an upcoming
    shift behind. Skipping them is safe for a copy: demo mode keeps copies out of every
    fill count, org_blind and urgent_call_id stay NULL, and neither sends a notification.
    One transaction, so a failure leaves none of it. PermissionError outside a demo and
    for anyone but a demo copy."""
    if not demo_matches() or not is_demo_volunteer(uid):
        raise PermissionError("demo and preview only")
    with _db.db.conn:
        (org_id,) = coordinator_org_ids(coordinator_uid)
        first = _db.openings(
            where="org_id = ?", where_args=[org_id], order_by="id", limit=1
        )
        if not first:
            raise LookupError("the coordinator's org has no opening")
        first = first[0]
        long_ago = (datetime.now(UTC) - timedelta(days=15)).isoformat(
            timespec="seconds"
        )
        _db.swipes.insert(
            _db.Swipe(
                volunteer_id=uid, opening_id=first.id, liked=True, created_at=long_ago
            )
        )
        m = _db.matches.insert(
            _db.Match(
                opening_id=first.id,
                volunteer_id=uid,
                status="accepted",
                created_at=long_ago,
                decided_at=long_ago,
                decided_by=coordinator_uid,
            )
        )
        saw_new_matches(uid, new_matches(uid))
        saw_matches(uid)
        minutes = first.duration_minutes
        _db.shifts.insert(
            _db.Shift(
                match_id=m.id,
                starts_at=(datetime.now(LA) - timedelta(days=14)).strftime(
                    "%Y-%m-%dT09:00"
                ),
                duration_minutes=minutes,
                confirmed_minutes=minutes,
                status="completed",
                kind="added",
                created_by=coordinator_uid,
                created_at=_now(),
                marked_at=_now(),
                marked_by=coordinator_uid,
            )
        )
        return m


def demo_accept_due(uid):
    """Demo only, and a demo copy's likes only (an ordinary volunteer of a preview waits
    like anyone), else []: the volunteer's likes made DEMO_ACCEPT_AFTER to
    DEMO_ACCEPT_WITHIN ago, on openings of an org a demo team runs, are accepted by that
    team with a welcome message, so a like turns into a match while the visitor watches.
    [{"id", "org"}] of the matches accepted now. Production never runs it: with
    CAUSEMATCH_DEMO_MATCHES set it refuses to start."""
    if not demo_matches() or not is_demo_volunteer(uid):
        return []
    now = datetime.now(UTC)
    due = _db.matches(
        where="volunteer_id = ? AND status = 'pending' AND NOT coalesce(org_blind, 0) "
        "AND created_at BETWEEN ? AND ?",
        where_args=[
            uid,
            (now - DEMO_ACCEPT_WITHIN).isoformat(timespec="seconds"),
            (now - DEMO_ACCEPT_AFTER).isoformat(timespec="seconds"),
        ],
        order_by="id",
    )
    first = _first_name(_db.profiles[uid].display_name)
    accepted = []
    for m in due:
        org_id = _db.openings[m.opening_id].org_id
        team = demo_team(org_id)
        if team is None:
            continue
        try:
            decide(team, m.id, True)
        except (PermissionError, ValueError):
            continue  # blocked, full or decided meanwhile: it stays as it is
        send_message(team, m.id, DEMO_WELCOME.format(first))
        accepted.append({"id": m.id, "org": _db.orgs[org_id].name})
    return accepted


DEMO_REPLY = "Thanks, {}! We're looking forward to it. See you there."


def demo_reply(uid, match_id):
    """Demo only: a demo copy's first message in a chat with a stand-in org gets one
    friendly reply from that org's stand-in coordinator (never Pat's org, a real
    volunteer, or production). The message sent, else None; once per match: it answers
    only while the team has said nothing since the volunteer's first message."""
    if not demo_matches() or not is_demo_volunteer(uid):
        return None
    m = _db.matches[match_id]
    team = demo_team(_db.openings[m.opening_id].org_id)
    if team is None or m.volunteer_id != uid:
        return None
    first = _db.messages(
        where="match_id = ? AND sender_id = ?",
        where_args=[match_id, uid],
        order_by="id",
        limit=1,
    )
    if not first or _db.messages.count_where(
        "match_id = ? AND sender_id = ? AND id > ?", [match_id, team, first[0].id]
    ):
        return None
    return send_message(
        team, match_id, DEMO_REPLY.format(_first_name(_db.profiles[uid].display_name))
    )


_epoch = None  # this database's session epoch, once read (session_epoch)


def session_epoch():
    """This database's epoch (app/db.py DatabaseEpoch), made on first use. Every sign-in
    writes it into the session and every request compares it (app/auth.py), so a session
    made on a database since replaced signs nobody in. Kept in the process after the first
    read: no query per request. demo_seed.reset_preview forgets it (forget_session_epoch)."""
    global _epoch
    if _epoch is None:
        _db.db.execute(
            "INSERT OR IGNORE INTO database_epoch (id, value, created_at) VALUES (1, ?, ?)",
            [secrets.token_urlsafe(16), _db.now()],
        )
        (_epoch,) = _db.db.execute(
            "SELECT value FROM database_epoch WHERE id = 1"
        ).fetchone()
    return _epoch


def forget_session_epoch():
    """The next session_epoch reads the database again (or makes a new epoch there)."""
    global _epoch
    _epoch = None


# One apsw connection is shared by every request and websocket thread; apsw
# raises ThreadingViolationError when two threads use it at once. SQLite allows a single
# writer anyway, so every public function here runs under one re-entrant lock.
_lock = threading.RLock()


def _serialized(fn):
    @functools.wraps(fn)
    def run(*args, **kwargs):
        with _lock:
            return fn(*args, **kwargs)

    return run


for _name, _fn in list(globals().items()):
    if (
        inspect.isfunction(_fn)
        and _fn.__module__ == __name__
        and not _name.startswith("_")
    ):
        globals()[_name] = _serialized(_fn)
