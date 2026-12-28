import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import (
    PANTRY,
    coordinator_for,
    deck_titles,
    org_sign_in,
    uid_of,
    volunteer,
)
from starlette.testclient import TestClient

from app import data, geo, notify
from app.db import (
    Shift,
    blocks,
    causes,
    matches,
    messages,
    notifications,
    openings,
    orgs,
    profiles,
    shifts,
)
from app.routes.org import ADULT_SCREENED, SCREENING_REQUIRED, opening_fields
from main import app

LA = ZoneInfo("America/Los_Angeles")


def future(days=10):
    return (datetime.now(LA) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")


def form(oid, **over):
    f = {
        "org_id": str(oid),
        "title": "Saturday fridge restock",
        "about": "Unload and shelve donated produce.",
        "cause": "food-insecurity",
        "zip": "90012",
        "neighborhood": "Chinatown",
        "starts_at": future(),
        "recurrence": "weekly",
        "duration_minutes": "180",
        "slots": "5",
        "orientation_required": "no",
        "notes": "Closed-toe shoes.",
        "adult_only_ok": "1",
        "reply_channel": "email",
    }
    f.update(over)
    return f


def post(c, **over):
    return c.post(
        "/org/openings/new", data=form(c.org_id, **over), follow_redirects=False
    )


def test_posted_opening_reaches_deck(coord, user):
    r = post(coord, starts_at=future(2))
    dash = coord.get(r.headers["location"])
    assert "Posted. We'll tell you when a volunteer likes it." in dash.text
    assert "Saturday fridge restock" in dash.text and "open" in dash.text
    # in the deck whatever its rank: a weekday or an afternoon fits this volunteer's
    # Saturday and Sunday mornings less well, so it is not always the card shown
    (card,) = [
        c
        for c in data.deck(uid_of(user), 50)
        if c["title"] == "Saturday fridge restock"
    ]
    assert card["org"] == "Westside Pantry Collective"
    page = user.get(
        f"/deck?card={card['id']}"
    )  # on top, as an urgent call's link puts it
    assert "Saturday fridge restock" in page.text
    assert "Westside Pantry Collective" in page.text


def test_closing_removes_it_from_the_deck(coord, user):
    post(coord, starts_at=future(2))
    assert "Saturday fridge restock" in deck_titles(user)  # positive control
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    assert (
        coord.post(f"/org/openings/{o.id}/close", follow_redirects=False).status_code
        == 303
    )
    assert openings[o.id].status == "closed"
    assert "Saturday fridge restock" not in deck_titles(user)
    assert "Sort and pack pantry boxes" in deck_titles(user)  # positive control


def test_stored_opening_fields(coord):
    post(coord)
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    assert (o.org_id, o.status, o.slots, o.recurrence) == (
        coord.org_id,
        "open",
        5,
        "weekly",
    )
    assert o.causes == '["food-insecurity"]' and o.adult_confirmed and o.lat and o.lon


def test_a_mistake_is_said_under_its_field(coord):
    """And the cursor is put there; the page keeps every other answer."""
    page = post(coord, starts_at="2020-01-01T09:00").text
    field = page[page.index('name="starts_at"') :]
    assert field.index('id="error-starts_at"') < field.index("How long is a shift?")
    assert re.search(r'name="starts_at"[^>]*autofocus', page)
    assert "alert-error" not in page and "Saturday fridge restock" in page
    page = post(coord, adult_only_ok="").text  # a checkbox: under its row
    assert 'aria-describedby="homeless-note error-adult_only_ok"' in page


def test_the_card_shown_after_posting_is_only_for_ones_own_opening(coord):
    mine = post(coord).headers["location"]
    assert "This is the card volunteers see" in coord.get(mine).text
    other = next(o.id for o in openings() if o.org_id != coord.org_id)
    for bad in (other, 10**9, "x"):
        page = coord.get(f"/org?posted={bad}")
        assert page.status_code == 200 and "card volunteers see" not in page.text


@pytest.mark.parametrize(
    "over",
    [
        {"cause": "homelessness-services"},  # inactive
        {"cause": "nonsense"},
        {"zip": "10001"},
        {"zip": "92101"},  # San Diego
        {"zip": "94103"},  # San Francisco
        {"zip": "00000"},
        {"starts_at": future(400)},
        {"starts_at": "2027-03-14T02:30"},  # skipped by the spring-forward clock change
        {"reply_channel": "text"},  # the coordinator has no phone
        {"reply_channel": "either"},
        {"starts_at": "2020-01-01T09:00"},
        {"starts_at": "tomorrow"},
        {"starts_at": ""},
        {"slots": "0"},
        {"slots": "201"},
        {"slots": "five"},
        {"slots": "٣"},
        {"recurrence": "daily"},
        {"duration_minutes": "45"},
        {"duration_minutes": ""},
        {"orientation_required": "maybe"},
        {"reply_channel": "pigeon"},
        {"adult_only_ok": ""},
        {"title": ""},
        {"title": "x" * 101},
        {"about": "x" * 1001},
        {"notes": "x" * 501},
        {"neighborhood": "x" * 81},
        {"org_id": ""},
        {"org_id": "abc"},
    ],
)
def test_invalid_opening_rejected(homelessness_off, coord, over):
    r = post(coord, **over)
    assert r.status_code == 200  # form shown again with an error
    assert "uk-alert" in r.text or 'role="alert"' in r.text
    assert openings(where="title = ?", where_args=["Saturday fridge restock"]) == []


def test_inactive_cause_not_offered(homelessness_off, coord):
    html = coord.get("/org/openings/new").text
    assert 'value="food-insecurity"' in html
    assert 'value="homelessness-services"' not in html  # (its note stays, hidden)


def test_cause_deactivated_after_form_loaded_is_rejected(coord):
    causes.update({"slug": "food-insecurity", "active": False})
    assert post(coord).status_code == 200
    assert openings(where="title = ?", where_args=["Saturday fridge restock"]) == []


def test_non_string_form_value_is_400(coord):
    r = coord.post(
        "/org/openings/new",
        data={k: v for k, v in form(coord.org_id).items() if k != "title"},
        files={"title": ("a.txt", b"hi")},
    )
    assert r.status_code == 400


def test_no_mass_assignment(coord):
    other = orgs()[1].id
    post(
        coord,
        status="filled",
        id="999",
        lat="1",
        lon="2",
        adult_confirmed="0",
        causes='["x"]',
    )
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    assert o.status == "open" and o.id != 999 and o.org_id == coord.org_id != other
    assert o.lat != 1 and o.causes == '["food-insecurity"]'


def test_org_b_cannot_post_for_org_a(coord):
    _, email_b = coordinator_for(1)
    b = TestClient(app)
    org_sign_in(b, email_b)
    r = b.post("/org/openings/new", data=form(coord.org_id), follow_redirects=False)
    assert r.status_code == 403
    assert openings(where="title = ?", where_args=["Saturday fridge restock"]) == []


def test_org_b_cannot_close_org_a_opening(coord):
    post(coord)
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    _, email_b = coordinator_for(1)
    b = TestClient(app)
    org_sign_in(b, email_b)
    assert b.get(f"/org/openings/{o.id}/close").status_code == 403
    assert (
        b.post(f"/org/openings/{o.id}/close", follow_redirects=False).status_code == 403
    )
    assert openings[o.id].status == "open"
    assert (
        b.post("/org/openings/99999/close", follow_redirects=False).status_code == 403
    )


def test_org_b_dashboard_does_not_list_org_a_openings(coord):
    post(coord)
    _, email_b = coordinator_for(1)
    b = TestClient(app)
    org_sign_in(b, email_b)
    html = b.get("/org").text
    assert "Saturday fridge restock" not in html and orgs()[1].name in html


def test_coordinator_of_two_orgs_picks_the_org(coord):
    data_org2 = orgs()[2].id
    from app import data

    data.add_coordinator("coord0@example.org", data_org2)
    html = coord.get("/org/openings/new").text
    assert orgs()[0].name in html and orgs()[2].name in html
    assert (
        coord.post(
            "/org/openings/new", data=form(data_org2), follow_redirects=False
        ).status_code
        == 303
    )
    assert (
        openings(where="title = ?", where_args=["Saturday fridge restock"])[0].org_id
        == data_org2
    )


def test_opening_latlon_never_rendered(coord, user):
    post(coord, starts_at=future(2))
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    pages = [
        coord.get("/org").text,
        coord.get("/org/openings/new").text,
        user.get("/deck").text,
    ]
    for html in pages:
        for v in (o.lat, o.lon, f"{o.lat:.2f}", f"{o.lon:.2f}"):
            assert str(v) not in html
    from app.db import orgs as org_table

    for org in org_table():  # org coordinates too
        assert str(org.lat) not in pages[2]


def test_create_opening_requires_membership():
    from app import data

    uid, _ = coordinator_for(0)
    with pytest.raises(PermissionError):
        data.create_opening(
            uid,
            orgs()[1].id,
            title="t",
            about="a",
            cause="food-insecurity",
            lat=1.0,
            lon=2.0,
            neighborhood="n",
            starts_at=future(),
            recurrence="weekly",
            slots=1,
            orientation_required="no",
            notes="",
            reply_channel="email",
        )
    foreign = next(o for o in openings() if o.org_id != orgs()[0].id)
    with pytest.raises(PermissionError):
        data.close_opening(uid, foreign.id)


@pytest.mark.parametrize(
    "zip_code,place",
    [
        ("90012", "Downtown Los Angeles"),
        ("90401", "Santa Monica"),
        ("90232", "Culver City"),
        ("91101", "Pasadena"),
        ("90704", "Avalon"),
    ],
)
def test_any_los_angeles_county_zip_is_accepted_for_an_opening(coord, zip_code, place):
    assert post(coord, zip=zip_code, title=place).status_code == 303
    (o,) = openings(where="title = ?", where_args=[place])
    assert (o.lat, o.lon) == geo.zip_latlon(zip_code)


@pytest.mark.parametrize("zip_code", ["90012-1234", "9001A", "9001", " "])
def test_a_malformed_zip_asks_for_five_digits(coord, zip_code):
    r = post(coord, zip=zip_code)
    assert r.status_code == 200 and "five-digit ZIP code" in r.text
    assert "must be in Los Angeles County" not in r.text  # not blamed on the area
    assert openings(where="title = ?", where_args=["Saturday fridge restock"]) == []


@pytest.mark.parametrize("zip_code", ["94103", "00000"])
def test_a_zip_outside_the_county_is_refused_and_says_so(coord, zip_code):
    r = post(coord, zip=zip_code)
    assert r.status_code == 200 and "Los Angeles County" in r.text
    assert openings(where="title = ?", where_args=["Saturday fridge restock"]) == []


class _Frozen(datetime):
    """18:00 UTC is 11:00 in Los Angeles (PDT)."""

    @classmethod
    def now(cls, tz=None):
        base = datetime(2026, 10, 20, 18, 0, tzinfo=ZoneInfo("UTC"))
        return base.astimezone(tz) if tz else base.replace(tzinfo=None)


def test_future_check_uses_los_angeles_time(coord, monkeypatch):
    monkeypatch.setattr("app.routes.org.datetime", _Frozen)
    # UTC wall clock reads 18:00 and LA reads 11:00: only an LA comparison passes both.
    assert post(coord, starts_at="2026-10-20T12:00").status_code == 303  # LA now + 1h
    assert (
        post(coord, starts_at="2026-10-20T10:00", title="Past").status_code == 200
    )  # LA now - 1h
    assert (
        post(coord, starts_at="2026-10-20T17:00", title="Mid").status_code == 303
    )  # before UTC now
    titles = {o.title for o in openings()}
    assert "Past" not in titles and "Mid" in titles


def test_date_window_is_a_year_and_dst_gap_is_rejected(coord, monkeypatch):
    monkeypatch.setattr("app.routes.org.datetime", _Frozen)
    assert post(coord, starts_at="2027-10-19T10:00").status_code == 303
    assert post(coord, starts_at="2027-10-22T10:00", title="Far").status_code == 200
    assert post(coord, starts_at="2027-03-14T02:30", title="Gap").status_code == 200
    assert post(coord, starts_at="2027-03-14T03:30", title="After").status_code == 303


def test_huge_opening_id_is_refused_like_any_unknown_id(coord):
    r = coord.post(
        "/org/openings/99999999999999999999999/close", follow_redirects=False
    )
    assert r.status_code == 403  # the same answer as for an id that does not exist


def test_name_is_required_before_posting(coord):
    from app.db import profiles

    profiles.update(id=profiles(where="role = 'coordinator'")[0].id, display_name="")
    assert "Add your name" in coord.get("/org").text
    assert (
        coord.get("/org/openings/new", follow_redirects=False).headers["location"]
        == "/org"
    )
    assert (
        post(coord).status_code == 303
        and coord.get("/org").text.count("Saturday fridge") == 0
    )
    assert openings(where="title = ?", where_args=["Saturday fridge restock"]) == []
    r = coord.post(
        "/org/details",
        data={"name": "Maria Lopez, coordinator", "phone": ""},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert post(coord).status_code == 303
    assert "Maria Lopez, coordinator" in coord.get("/org/organization").text


def test_details_form_asks_no_phone_and_keeps_a_stored_one_for_text(coord):
    from app.db import profiles

    uid = profiles(where="role = 'coordinator'")[0].id
    form = coord.get("/org/openings/new").text  # no phone: email is the only way
    assert "Reaching you" not in form and 'name="reply_channel"' in form
    assert re.search(r'<input[^>]*type="hidden"[^>]*name="reply_channel"', form)
    assert 'name="phone"' not in coord.get("/org/organization").text
    empty = coord.post("/org/details", data={"name": " "})
    assert "Enter your name" in empty.text
    assert coord.post("/org/details", files={"name": ("a", b"x")}).status_code == 400
    assert profiles[uid].display_name == "Pat Doe, coordinator"
    ok = coord.post(
        "/org/details",
        data={"name": "Maria", "phone": "(310) 555-0123"},
        follow_redirects=False,
    )
    assert ok.status_code == 303 and not profiles[uid].contact_phone  # ignored
    # a number stored before the field went stays, with Text beside it
    profiles.update(id=uid, contact_phone="+13105550123")
    coord.post("/org/details", data={"name": "Maria"}, follow_redirects=False)
    assert profiles[uid].contact_phone == "+13105550123"
    assert "Reaching you" in coord.get("/org/openings/new").text
    reply = (
        coord.get("/org/openings/new")
        .text.split('name="reply_channel"')[1]
        .split("</select>")[0]
    )
    assert "Text" in reply and "Either" in reply
    assert post(coord, reply_channel="text").status_code == 303


def test_details_live_on_the_organization_page_once_named(coord):
    dash, org = coord.get("/org").text, coord.get("/org/organization").text
    assert "Your details" not in dash and 'action="/org/details"' not in dash
    assert "Your details" in org and 'value="/org/organization"' in org
    bad = coord.post(
        "/org/details",
        data={"name": " ", "phone": "", "back": "/org/organization"},
    )
    assert "Enter your name" in bad.text and "Your details" in bad.text
    assert "<h1" in bad.text and "Organization" in bad.text
    r = coord.post(
        "/org/details",
        data={"name": "Maria", "phone": "", "back": "/org/organization"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/org/organization"
    r = coord.post(
        "/org/details",
        data={"name": "Maria", "phone": "", "back": "https://evil.example"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/org"


def test_volunteer_cannot_post_details(user):
    assert (
        user.post(
            "/org/details", data={"name": "x"}, follow_redirects=False
        ).status_code
        == 403
    )


def test_no_inline_handlers_on_org_pages(coord):
    for path in ("/org", "/org/openings/new", "/org/inbox"):
        assert "onclick" not in coord.get(path).text


def test_posted_skills_are_stored_and_ranked(coord, user):
    r = coord.post(
        "/org/openings/new",
        data=form(coord.org_id, skills=["car", "admin"], starts_at=future(2)),
        follow_redirects=False,
    )
    assert r.status_code == 303
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    assert o.skills == '["admin", "car"]'


def test_an_opening_can_ask_for_a_creative_skill(coord):
    r = post(coord, skills=["music"], starts_at=future(2))
    assert r.status_code == 303
    o = openings(where="title = ?", where_args=["Saturday fridge restock"])[0]
    assert o.skills == '["music"]'
    assert 'name="skills" value="music"' in coord.get("/org/openings/new").text


def test_posted_opening_without_skills_stores_none(coord):
    post(coord)
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    assert o.skills == "[]"


@pytest.mark.parametrize(
    "skills", [["telepathy"], ["car", "admin", "media", "physical"], ["car", "bogus"]]
)
def test_unknown_or_too_many_skills_are_rejected(coord, skills):
    r = coord.post(
        "/org/openings/new",
        data=form(coord.org_id, skills=skills),
        follow_redirects=False,
    )
    assert r.status_code == 200 and "wasn't recognized" in r.text
    assert openings(where="title = ?", where_args=["Saturday fridge restock"]) == []


def test_opening_form_offers_the_shared_skills(coord):
    from app.choices import SKILLS

    html = coord.get("/org/openings/new").text
    for _, label in SKILLS:
        assert label in html


def test_every_seeded_opening_skill_is_a_shared_choice():
    from app.choices import SKILLS

    shared = {v for v, _ in SKILLS}
    import json

    for o in openings():
        assert set(json.loads(o.skills)) <= shared, o.title


# --- homelessness services (2026-10-15: active, group shifts only) ---------------------------


NOTE = "Homelessness services: group shifts only"


def test_homelessness_services_is_offered_and_its_opening_reaches_the_deck(coord, user):
    page = coord.get("/org/openings/new").text
    assert "Homelessness services" in page
    # the note is in the page, read with the checkbox, and shows for that cause
    assert NOTE in page and 'id="homeless-note"' in page
    assert re.search(r'name="adult_only_ok"[^>]*aria-describedby="homeless-note"', page)
    assert not re.search(r'<form[^>]*class="[^"]*\bcm-homeless\b', page)
    r = post(
        coord,
        cause="homelessness-services",
        title="Serve dinner at the shelter",
        starts_at=future(1),
    )
    assert r.status_code == 303
    assert "Serve dinner at the shelter" in deck_titles(user)


def test_a_homelessness_opening_still_needs_the_adults_only_confirmation(coord):
    r = post(coord, cause="homelessness-services", adult_only_ok="")
    assert r.status_code == 200 and ("uk-alert" in r.text or 'role="alert"' in r.text)
    # the redrawn form shows what qualifies, with or without :has()
    assert re.search(r'<form[^>]*class="[^"]*\bcm-homeless\b', r.text)
    assert NOTE in r.text and "unless the opening requires your screening" in r.text
    assert openings(where="title = ?", where_args=["Saturday fridge restock"]) == []


def test_a_screening_opening_stores_its_kind_and_its_card_says_so(coord, user):
    """The nonprofit's own screening: the flag and its kind are stored, the adults box
    reads the screened wording, and the deck card and sheet tell the volunteer."""
    page = coord.get("/org/openings/new").text
    assert SCREENING_REQUIRED in page and ADULT_SCREENED in page
    r = post(coord, screening="1")  # no kind
    assert r.status_code == 200 and "which screening" in r.text
    assert re.search(r'class="[^"]*\bcm-adult-box\b[^"]*\bcm-screening\b', r.text)
    assert post(coord, title="Plain one").status_code == 303
    r = post(coord, starts_at=future(2), screening="1", screening_kind="live_scan")
    assert r.status_code == 303
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    assert (o.screening_required, o.screening_kind, o.adult_confirmed) == (
        True,
        "live_scan",
        True,
    )
    plain = openings(where="title = ?", where_args=["Plain one"])[0]
    assert not plain.screening_required and plain.screening_kind is None
    html = user.get(f"/deck?card={o.id}").text
    assert "Screening required" in html
    assert "complete Live Scan fingerprinting first." in html
    assert "Screening required" not in user.get(f"/deck?card={plain.id}").text
    # the edit form can turn it on (and off) for now
    assert (
        edit(coord, plain, screening="1", screening_kind="training").status_code == 303
    )
    assert (
        openings[plain.id].screening_required,
        openings[plain.id].screening_kind,
    ) == (
        True,
        "training",
    )


def test_a_screening_link_is_https_and_goes_when_screening_does(coord):
    steps = {
        "screening": "1",
        "screening_kind": "background_check",
        "screening_note": "Fill in the form.",
    }
    r = post(coord, **steps, screening_url="javascript:alert(1)")
    assert r.status_code == 200 and "starting with https://" in r.text
    assert post(coord, **steps, screening_url="https://example.org/check").is_redirect
    (o,) = openings(
        where="screening_url IS NOT NULL AND title = ?",
        where_args=["Saturday fridge restock"],
    )
    assert (o.screening_url, o.screening_note) == (
        "https://example.org/check",
        "Fill in the form.",
    )
    assert "https://example.org/check" in coord.get(f"/org/openings/{o.id}/edit").text
    off = {**steps, "screening": "", "screening_url": "https://example.org/check"}
    assert edit(coord, o, **off).is_redirect
    assert (openings[o.id].screening_url, openings[o.id].screening_note) == (None, None)


def test_kind_of_work_fields_are_optional_and_stored(coord):
    post(coord)
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    assert (o.setting, o.effort, o.group_size, o.first_timer_ok, o.languages) == (
        "",
        "",
        "",
        False,
        "[]",
    )
    post(
        coord,
        title="Trail day",
        setting="outdoor",
        effort="active",
        group_size="big",
        first_timer_ok="1",
        languages=["es", "ko"],
    )
    (o,) = openings(where="title = ?", where_args=["Trail day"])
    assert (o.setting, o.effort, o.group_size, o.first_timer_ok, o.languages) == (
        "outdoor",
        "active",
        "big",
        True,
        '["es", "ko"]',
    )


@pytest.mark.parametrize(
    "over",
    [
        {"setting": "underwater"},
        {"effort": "extreme"},
        {"group_size": "crowd"},
        {"first_timer_ok": "yes"},
        {"languages": ["klingon"]},
    ],
)
def test_kind_of_work_unknown_values_are_rejected(coord, over):
    r = post(coord, **over)
    assert r.status_code == 200 and "wasn't recognized" in r.text
    assert openings(where="title = ?", where_args=["Saturday fridge restock"]) == []


def test_kind_of_work_form_offers_the_fields(coord):
    html = coord.get("/org/openings/new").text
    for name in ("setting", "effort", "group_size", "first_timer_ok", "languages"):
        assert f'name="{name}"' in html
    assert "Good for first-timers" in html and "Spanish" in html


# --- what an opening and a coordinator's name may hold ------------------------------------


@pytest.mark.parametrize(
    "over",
    [
        {"title": "Pantry\u200b sorting"},  # zero-width space
        {"about": "Sort cans \u202ereversed"},  # right-to-left override
        {"neighborhood": "Echo Park\u3164"},  # Hangul filler
        {"notes": "Bring gloves\x07"},
    ],
)
def test_an_opening_refuses_hidden_characters(coord, over):
    before = openings.count
    r = post(coord, **over)
    assert "hidden or special characters" in r.text
    assert openings.count == before


def test_an_opening_keeps_line_breaks_in_its_text(coord):
    r = post(coord, about="Sort cans.\nStack boxes.", notes="Gloves.\nWater.")
    assert r.status_code == 303


def test_a_coordinator_name_refuses_hidden_characters(coord):
    r = coord.post("/org/details", data={"name": "Maria\u202e, lead", "phone": ""})
    assert "hidden or special characters" in r.text


# --- a shorter form ----------------------------------------------------------------------


def test_minimal_post_fills_at_most_nine_inputs(coord):
    """What a coordinator must still choose or type: required fields with no preset value.
    12 before; 9 now. Recurrence has no preset (it decides who the opening fits), so the
    plan's 8 was traded for an honest answer."""
    html = coord.get("/org/openings/new").text
    assert (
        'type="hidden" name="org_id"' in html or 'name="org_id" type="hidden"' in html
    )
    assert "More details (optional)" in html and 'href="/org"' in html
    blank = 0
    html = html.split("More details (optional)")[0]  # the rest is folded and optional
    for tag in re.findall(r"<(?:input|textarea)[^>]*>", html):
        # the adults-only box was always needed; the browser now says so too
        if "required" in tag and "hidden" not in tag and "adult_only_ok" not in tag:
            blank += 1
    for sel in re.findall(r"<select.*?</select>", html, re.DOTALL):
        if 'name="reply_channel"' in sel:
            assert "selected" in re.sub(r'<option[^>]*value=""[^>]*>', "", sel)
        else:
            blank += 1
            if 'name="recurrence"' in sel:  # chosen, never preset
                assert "selected" not in re.sub(r'<option[^>]*value=""[^>]*>', "", sel)
    assert blank <= 9, blank


def test_the_form_shows_the_zips_neighborhood_before_posting(coord):
    """static/zip.js asks this as the ZIP is typed and fills an empty Neighborhood, which
    the coordinator can still change; a well-known area wins a near tie (Palms, not
    Reynier Village)."""
    assert coord.get("/org/zip?zip=90034").json() == {"neighborhood": "Palms"}
    for junk in ("00000", "9003", "abcde", "<b>"):
        assert coord.get(f"/org/zip?zip={junk}").json() == {"neighborhood": ""}
    assert 'src="/static/zip.js"' in coord.get("/org/openings/new").text


def test_empty_neighborhood_is_filled_from_the_zip(coord):
    assert post(coord, neighborhood="").status_code == 303
    (o,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    assert o.neighborhood == geo.zip_neighborhood("90012") != ""
    assert post(coord, title="Typed one", neighborhood="Echo Park").status_code == 303
    assert openings(where="title = ?", where_args=["Typed one"])[0].neighborhood == (
        "Echo Park"
    )


def test_urgent_link_only_within_48_hours(coord):
    post(coord, title="Far away", starts_at=future(8))
    post(coord, title="Tomorrow", starts_at=future(1))
    far = openings(where="title = ?", where_args=["Far away"])[0]
    near = openings(where="title = ?", where_args=["Tomorrow"])[0]
    page = coord.get("/org").text
    assert f"/org/openings/{near.id}/urgent" in page
    assert f"/org/openings/{far.id}/urgent" not in page
    assert near.starts_at in coord.get(f"/org/openings/{near.id}/urgent").text


def test_the_needs_you_strip_is_absent_when_nothing_waits(coord):
    html = coord.get("/org").text
    assert "Needs you" not in html and "to mark" not in html


def pantry():
    return openings(where="title = ?", where_args=[PANTRY])[0]


def edit(c, o, **over):
    """Post the edit form of opening o as its page sends it (prefilled), with changes."""
    f = {k: v for k, v in opening_fields(o).items() if v not in ("", False, None)}
    f["duration_minutes"] = f.get("duration_minutes", "180")
    return c.post(
        f"/org/openings/{o.id}/edit", data={**f, **over}, follow_redirects=False
    )


def test_demo_copies_accepted_beyond_the_spots_do_not_block_an_edit(coord, monkeypatch):
    monkeypatch.setattr(data, "demo_matches", lambda *_: True)
    o = pantry()
    openings.update(id=o.id, slots=1)
    for i in range(3):  # visitors' copies fill nothing, so any number can be accepted
        v = volunteer()
        profiles.update(id=v.uid, phone=f"{data.DEMO_PHONE_PREFIX}{i:04d}")
        data.decide(coordinator_for(0)[0], data.swipe(v.uid, o.id, True).id, True)
    assert 'min="1"' in coord.get(f"/org/openings/{o.id}/edit").text
    r = edit(coord, o, title="Pantry boxes, new location")
    assert r.status_code == 303 and openings[o.id].title == "Pantry boxes, new location"


def test_editing_a_title_keeps_the_matches_and_tells_the_accepted(coord):
    o = pantry()
    accepted, waiting = volunteer(), volunteer()
    keep = data.swipe(accepted.uid, o.id, True)
    data.decide(coordinator_for(0)[0], keep.id, True)
    data.swipe(waiting.uid, o.id, True)
    data.send_message(accepted.uid, keep.id, "Is there parking?")
    page = coord.get(f"/org/openings/{o.id}/edit")
    assert page.status_code == 200 and PANTRY in page.text
    r = edit(coord, o, title="Pantry boxes, new location")
    assert r.status_code == 303 and r.headers["location"] == "/org"
    assert openings[o.id].title == "Pantry boxes, new location"
    assert sorted(m.status for m in matches()) == ["accepted", "pending"]
    (line,) = [m for m in messages() if m.sender_id == data.SYSTEM_SENDER]
    assert line.match_id == keep.id
    assert line.body == "Westside Pantry Collective updated this opening: title."
    # the line neither answers the volunteer's question nor reads as a person's message
    assert [u["id"] for u in data.org_unanswered(coordinator_for(0)[0])] == [keep.id]
    assert data.list_messages(accepted.uid, keep.id)[-1]["sender"] == ""


def test_spots_cannot_go_below_the_accepted_and_the_time_is_locked(coord):
    o = pantry()
    for _ in range(2):
        m = data.swipe(volunteer().uid, o.id, True)
        data.decide(coordinator_for(0)[0], m.id, True)
    r = edit(coord, o, slots="1")
    assert r.status_code == 200 and "at least 2 spots" in r.text
    assert openings[o.id].slots == o.slots
    assert edit(coord, o, slots="2").status_code == 303 and openings[o.id].slots == 2
    assert openings[o.id].status == "filled"  # the two accepted fill it
    # the time is not asked once someone is accepted, and the data layer refuses it
    page = coord.get(f"/org/openings/{o.id}/edit").text
    assert 'name="starts_at"' not in page and "chose it for that time" in page
    edit(coord, o, starts_at=future(30))
    assert openings[o.id].starts_at == o.starts_at
    with pytest.raises(ValueError, match="date and time"):
        data.update_opening(coordinator_for(0)[0], o.id, starts_at=future(30))


def test_reopening_a_closed_opening_restores_it_and_its_fill(coord):
    o = pantry()
    data.update_opening(coordinator_for(0)[0], o.id, slots=1)
    m = data.swipe(volunteer().uid, o.id, True)
    data.decide(coordinator_for(0)[0], m.id, True)
    coord.post(f"/org/openings/{o.id}/close")
    assert openings[o.id].status == "closed"
    assert f"/org/openings/{o.id}/reopen" in coord.get("/org").text
    coord.post(f"/org/openings/{o.id}/reopen")
    assert (
        openings[o.id].status == "filled"
    )  # its one accepted volunteer fills it again
    coord.post(f"/org/openings/{o.id}/close")
    openings.update(
        id=o.id, starts_at="2020-01-01T09:00", recurrence="one_time"
    )  # started: no way back
    coord.post(f"/org/openings/{o.id}/reopen")
    assert openings[o.id].status == "closed"
    assert f"/org/openings/{o.id}/reopen" not in coord.get("/org").text


def test_a_weekly_opening_closed_after_its_first_date_can_be_reopened(coord):
    o = pantry()
    openings.update(id=o.id, starts_at="2020-01-01T09:00", recurrence="weekly")
    coord.post(f"/org/openings/{o.id}/close")
    assert openings[o.id].status == "closed"
    assert f"/org/openings/{o.id}/reopen" in coord.get("/org").text
    coord.post(f"/org/openings/{o.id}/reopen")
    assert openings[o.id].status == "open"
    rolled = data.next_start("2020-01-01T09:00", "weekly")
    assert rolled > data._local_now() and rolled.endswith("T09:00")
    (shown,) = [
        x for x in data.org_openings(coordinator_for(0)[0])[o.org_id] if x.id == o.id
    ]
    assert shown.starts_at == rolled  # the dashboard shows next week's date, not 2020's


def test_closing_a_filled_opening_cancels_the_booked_shift_and_tells_them(
    coord, monkeypatch
):
    told = []
    monkeypatch.setattr(notify, "on_new_message", lambda *a: told.append(a))
    o = pantry()
    data.update_opening(coordinator_for(0)[0], o.id, slots=1)
    m = data.swipe(volunteer("Ana").uid, o.id, True)
    data.decide(coordinator_for(0)[0], m.id, True)
    assert openings[o.id].status == "filled"
    past = shifts.insert(  # a shift already held: the close leaves it be
        Shift(
            match_id=m.id,
            starts_at="2020-01-01T09:00",
            duration_minutes=180,
            status="scheduled",
            kind="added",
            created_by=coordinator_for(0)[0],
            created_at="2020-01-01T00:00:00",
        )
    )
    close = f"/org/openings/{o.id}/close"
    assert f'href="{close}"' in coord.get("/org").text  # under More, filled too
    page = coord.get(close).text
    assert "Ana has an upcoming shift" in page and "cancels their upcoming" in page
    before = messages.count_where("match_id = ?", [m.id])
    assert coord.post(close, follow_redirects=False).status_code == 303
    (s,) = shifts(where="match_id = ? AND id != ?", where_args=[m.id, past.id])
    assert s.status == "cancelled"
    assert shifts[past.id].status == "scheduled"  # past shifts and their hours stay
    (line,) = messages(where="match_id = ?", where_args=[m.id])[before:]
    assert "Jan 1" not in line.body and "1 upcoming" not in line.body
    assert line.sender_id == data.SYSTEM_SENDER
    assert line.body.startswith(f"{orgs[o.org_id].name} closed this opening, so your")
    assert told == [(m.id, data.SYSTEM_SENDER)]  # the new-message notice
    post(coord)  # nobody booked on it: one line says so
    (empty,) = openings(where="title = ?", where_args=["Saturday fridge restock"])
    page = coord.get(f"/org/openings/{empty.id}/close").text
    assert "Nobody has an upcoming shift on it." in page


def test_closing_tells_nobody_blocked_either_way(coord):
    o = pantry()
    data.update_opening(coordinator_for(0)[0], o.id, slots=2)
    org_blocked, vol_blocked = volunteer("Ana"), volunteer("Bo")
    ms = []
    for v in (org_blocked, vol_blocked):
        m = data.swipe(v.uid, o.id, True)
        data.decide(coordinator_for(0)[0], m.id, True)
        ms.append(m)
    # a block made after they were booked, in each direction (the close still cancels)
    blocks.insert(
        blocker_id=coordinator_for(0)[0],
        blocked_user_id=org_blocked.uid,
        blocked_org_id=o.org_id,
        created_at="2026-01-01T00:00:00",
    )
    blocks.insert(
        blocker_id=vol_blocked.uid, blocked_org_id=o.org_id, created_at="2026-01-01"
    )
    before = [messages.count_where("match_id = ?", [m.id]) for m in ms]
    assert (
        coord.post(f"/org/openings/{o.id}/close", follow_redirects=False).status_code
        == 303
    )
    assert [messages.count_where("match_id = ?", [m.id]) for m in ms] == before
    assert all(
        s.status == "cancelled"
        for m in ms
        for s in shifts(where="match_id = ?", where_args=[m.id])
    )


def test_the_time_is_locked_once_anyone_has_liked_it(coord):
    o = pantry()
    when = future(30)
    free = edit(coord, o, starts_at=when)  # nobody liked it yet: the time moves
    assert free.status_code == 303 and openings[o.id].starts_at == when
    data.swipe(volunteer().uid, o.id, True)  # pending, not accepted
    assert 'name="starts_at"' not in coord.get(f"/org/openings/{o.id}/edit").text
    edit(coord, openings[o.id], starts_at=future(40))
    assert openings[o.id].starts_at == when
    with pytest.raises(ValueError, match="date and time"):
        data.update_opening(coordinator_for(0)[0], o.id, starts_at=future(40))
    with pytest.raises(TypeError, match="org_id"):
        data.update_opening(coordinator_for(0)[0], o.id, org_id=2)


def test_a_weekly_start_rolls_on_the_same_weekday_and_wall_clock_time(monkeypatch):
    monkeypatch.setattr(
        data, "_local_now", lambda: "2026-11-05T10:00"
    )  # after DST ends
    assert data.next_start("2026-10-27T09:00", "weekly") == "2026-11-10T09:00"
    assert data.next_start("2026-10-29T10:00", "weekly") == "2026-11-05T10:00"  # now
    assert data.next_start("2026-10-27T09:00", "one_time") == "2026-10-27T09:00"
    assert data.next_start("2026-10-27T09:00", "weekly", "closed") == "2026-10-27T09:00"
    assert data.next_start("2026-12-01T09:00", "weekly") == "2026-12-01T09:00"


def test_a_weekly_roll_onto_a_skipped_wall_time_moves_on_to_the_next_valid_one(
    monkeypatch,
):
    # Sunday 2027-03-14 02:30 does not exist in Los Angeles: the clocks go 02:00 to 03:00
    monkeypatch.setattr(data, "_local_now", lambda: "2027-03-10T10:00")
    assert data.next_start("2027-03-07T02:30", "weekly") == "2027-03-14T03:30"
    assert data.next_start("2027-02-28T02:30", "weekly") == "2027-03-14T03:30"
    assert data.next_start("2027-03-07T09:00", "weekly") == "2027-03-14T09:00"


def test_where_to_meet_shows_only_through_a_booked_shift_ahead(coord):
    place = "12 Example St; side door,\nfree parking"
    o = openings[
        int(
            post(coord, starts_at=future(2), meeting_place=place)
            .headers["location"]
            .split("posted=")[1]
        )
    ]
    assert o.meeting_place == place
    assert "12 Example St" in coord.get(f"/org/openings/{o.id}/edit").text
    v = volunteer()
    seen = lambda: [
        p
        for p in ("/deck", f"/deck?card={o.id}", "/matches", "/history")
        if "12 Example St" in v.get(p).text
    ]
    assert seen() == []
    m = data.swipe(v.uid, o.id, True)
    assert seen() == [] and "12 Example St" not in str(data.deck(volunteer().uid, 50))
    data.decide(coordinator_for(0)[0], m.id, True)
    assert seen() == ["/matches", "/history"]
    shift = data.my_matches(v.uid)[0]["shift"]
    assert "12 Example St" in v.get(f"/chat/{m.id}").text
    assert "12 Example St" in v.get(f"/shifts/{shift['id']}/confirm").text
    ics = v.get(f"/shifts/{shift['id']}.ics").text.replace("\r\n ", "")
    assert "LOCATION:12 Example St\\; side door\\,\\, free parking" in ics
    # a new door reaches whoever is booked, by email too
    edit(coord, openings[o.id], meeting_place="99 Example Ave")
    assert "99 Example Ave" in v.get("/matches").text
    assert any("where to meet" in x.body for x in messages())
    assert notifications.count_where("kind = 'place'") == 1
    data.withdraw(v.uid, m.id)
    assert "99 Example Ave" not in "".join(
        v.get(p).text for p in ("/matches", "/history", f"/chat/{m.id}")
    )
