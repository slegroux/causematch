"""Openings before signing up, the like that signs you up, and openings that book by
themselves."""

import json
import re

import pytest
from conftest import (
    PANTRY,
    TestClient,
    coordinator,
    last_link_token,
    make_opening,
    pantry_opening,
    uid_of,
    volunteer,
)

from app import data, notify, prefs
from app.db import (
    login_tokens,
    matches,
    openings,
    orgs,
    profiles,
    shifts,
    swipes,
    teens,
)
from main import app

ZIP = "90025"
FORM = {
    "first_name": "Riley",
    "email": "riley@example.org",
    "zip": ZIP,
    "consent": "1",
    "age": "adult",
}


@pytest.fixture
def teens_on(monkeypatch):
    monkeypatch.setenv("CAUSEMATCH_TEENS", "1")


def near(client, zip_code=ZIP):
    return client.post("/openings", data={"zip": zip_code})


def shown(client, opening_id):
    """The hidden fields of an opening's page: what its card promised."""
    page = client.get(f"/openings/{opening_id}").text
    return {"books": "1"} if 'name="books"' in page else {}


def like(client, opening_id, **fields):
    """Like signed out, then open the emailed link and press its button in another
    browser: (the confirm page, where it lands, that browser)."""
    sent = client.post(
        f"/openings/{opening_id}", data={**FORM, **shown(client, opening_id), **fields}
    )
    assert "Check your email" in sent.text, sent.text
    other = TestClient(app)
    page = other.get(f"/login/verify?token={last_link_token()}")
    return page.text, other.post("/login/verify", follow_redirects=False), other


def test_a_zip_code_shows_openings_and_nothing_private(user):
    o = pantry_opening()
    openings.update(
        id=o.id, meeting_place="Blue door, 12 Hidden Alley", notes="Ring at 9 Side Road"
    )
    data.swipe(uid_of(volunteer("Zelda")), o.id, True)
    c = TestClient(app)
    page = near(c).text
    one = c.get(f"/openings/{o.id}").text
    assert PANTRY in page and PANTRY in one
    for secret in (
        "Hidden Alley",
        "Side Road",
        "Zelda",
        str(o.lat),
        str(o.lon),
        "/photos/",
    ):
        assert secret not in page + one
    assert "Los Angeles County" in near(c, "10001").text
    openings.update(id=o.id, status="closed")
    assert PANTRY not in c.get("/openings").text
    assert c.get(f"/openings/{o.id}", follow_redirects=False).status_code in (302, 303)
    # the signed-in go to their own deck
    assert user.get("/openings", follow_redirects=False).headers["location"] == "/deck"


def test_a_like_signs_up_and_reaches_the_nonprofit():
    o = pantry_opening()
    c = TestClient(app)
    near(c)
    before = profiles.count
    page, r, _ = like(c, o.id)
    assert "Riley" in page and PANTRY in page and "Sign up and like it" in page
    assert r.headers["location"] == f"/deck?like={o.id}"
    (m,) = matches(where="opening_id = ?", where_args=[o.id])
    p = profiles[m.volunteer_id]
    assert (p.display_name, p.adult_attested, m.status) == ("Riley", True, "pending")
    assert p.onboarded_at and profiles.count == before + 1
    assert all(t.wish is None for t in login_tokens())  # erased once used
    # the same person again, already signed up: only a like, and the name stays
    second = make_opening(
        "Paint the fence",
        causes=json.loads(o.causes),
        lat=o.lat,
        lon=o.lon,
        neighborhood=o.neighborhood,
        starts_at=o.starts_at,
    ).id
    page, r, _ = like(c, second, first_name="Someone")
    assert "Someone" not in page and "Sign in and like it" in page
    assert profiles.count == before + 1 and profiles[p.id].display_name == "Riley"


def test_nothing_is_made_before_the_link_is_used():
    o = pantry_opening()
    c = TestClient(app)
    before = profiles.count
    known = c.post(f"/openings/{o.id}", data=FORM)
    assert "Check your email" in known.text and profiles.count == before
    assert not swipes(where="opening_id = ?", where_args=[o.id])
    (t,) = login_tokens(where="wish IS NOT NULL")
    login_tokens.update(token_hash=t.token_hash, expires_at="2020-01-01T00:00:00+00:00")
    data.drop_expired_tokens()
    assert not login_tokens(where="wish IS NOT NULL")
    for bad in ({"consent": ""}, {"email": "x"}, {"first_name": ""}, {"zip": "10001"}):
        r = c.post(f"/openings/{o.id}", data={**FORM, **bad})
        assert "Check your email" not in r.text


def test_a_student_needs_the_age_and_a_parents_yes_first(teens_on, monkeypatch):
    o = pantry_opening()
    c = TestClient(app)
    student = {"age": "16-17", "parent_email": "parent@example.org"}
    r = c.post(f"/openings/{o.id}", data={**FORM, **student})
    assert "18 and over" in r.text and "Check your email" not in r.text
    data._db.opening_ages.insert(opening_id=o.id, min_age=16)
    openings.update(id=o.id, auto_book=True)  # never by itself for students
    own = c.post(
        f"/openings/{o.id}",
        data={**FORM, **student, "parent_email": "riley+mum@example.org"},
    )
    assert "Check your email" not in own.text
    under = c.post(f"/openings/{o.id}", data={**FORM, "age": "under"})
    assert "ages 14 and up" in under.text
    asked = []
    monkeypatch.setattr(notify, "send_parent_link", asked.append)
    page, r, _ = like(c, o.id, **student)
    assert "parent@example.org" in page
    assert r.headers["location"] == "/deck?saved=yes"  # it waits for the parent's yes
    (t,) = teens()
    assert [s["id"] for s in data.saved_likes(t.user_id)] == [o.id]
    assert t.status == "waiting" and asked == [t.user_id]
    assert not matches(where="volunteer_id = ?", where_args=[t.user_id])


def test_an_opening_that_books_itself_books_the_like_until_it_is_full(monkeypatch):
    o = pantry_opening()
    openings.update(id=o.id, auto_book=True, slots=1)
    told = []
    monkeypatch.setattr(notify, "on_auto_accepted", told.append)
    page, r, booked = like(TestClient(app), o.id)
    assert "Sign up and book it" in page
    (m,) = matches(where="opening_id = ?", where_args=[o.id])
    assert r.headers["location"] == f"/chat/{m.id}?notice=in" and told == [m.id]
    assert booked.get(r.headers["location"]).status_code == 200
    (s,) = shifts(where="match_id = ?", where_args=[m.id])
    assert (m.status, s.status, s.starts_at) == ("accepted", "scheduled", o.starts_at)
    assert openings[o.id].status == "filled"
    # a second like that was on its way: the statement alone never overfills
    late = matches.insert(
        opening_id=o.id, volunteer_id=uid_of(volunteer("Late")), status="pending"
    )
    openings.update(id=o.id, status="open")
    data._auto_book(late, openings[o.id])
    assert matches[late.id].status == "pending"
    assert data.auto_accept_notice(m.id)["opening"] == PANTRY


@pytest.mark.parametrize(
    "why", ["screening", "students", "busy", "blocked", "old card"]
)
def test_an_opening_that_books_itself_still_waits_for_a_yes(why, monkeypatch):
    o = pantry_opening()
    openings.update(id=o.id, auto_book=True)
    uid = uid_of(volunteer("Sam"))
    if why == "screening":
        openings.update(id=o.id, screening_required=True)
    if why == "students":
        data._db.opening_ages.insert(opening_id=o.id, min_age=16)
    if why == "busy":
        monkeypatch.setattr(data, "MAX_AUTO_BOOKED", 0)
    if why == "blocked":
        monkeypatch.setattr(data, "_org_blocked_volunteer", lambda *a: True)
    card = next(c for c in data.deck(uid, limit=50) if c["id"] == o.id)
    # a blocked volunteer reads what anyone reads: a block must not show
    assert bool(card["booked"]) == (why in ("blocked", "old card"))
    assert "while spots last" in data.BOOKS_ITSELF
    # an old card, drawn before the box was ticked, promised nothing
    m = data.swipe_created(uid, o.id, True, books=why != "old card")
    assert m.status == "pending"
    assert not shifts(where="match_id = ?", where_args=[m.id])


def test_the_nonprofit_ticks_it_when_posting():
    c = coordinator()
    o = pantry_opening()
    html = c.get(f"/org/openings/{o.id}/edit").text
    assert "Book volunteers automatically" in html and not openings[o.id].auto_book
    fields = {
        k: v
        for k, v in re.findall(r'name="(\w+)"[^>]*?value="([^"]*)"', html)
        if k in ("title", "slots", "starts_at", "adult_only_ok")
    }
    f = {
        **fields,
        "about": o.about or "Sort boxes",
        "notes": "",
        "orientation_required": o.orientation_required or "",
        "reply_channel": o.reply_channel or "",
        "duration_minutes": str(o.duration_minutes or ""),
        "cause": json.loads(o.causes)[0],
        "adult_only_ok": "1",
        "auto_book": "1",
    }
    r = c.post(f"/org/openings/{o.id}/edit", data=f, follow_redirects=False)
    assert r.status_code == 303, re.findall(r'role="alert"[^>]*>([^<]*)', r.text)
    assert openings[o.id].auto_book


def test_benefit_filter_shows_only_nonprofits_that_name_it(teens_on):
    o = pantry_opening()
    c = TestClient(app)
    near(c)
    orgs.update(id=o.org_id, confirms_hours=True, calfresh_hours=True)

    def show(program, **more):
        r = c.post(
            "/openings",
            data={"program": program, **more},
            follow_redirects=False,
        )
        # the choice is never in an address, so never in a server's log
        assert "calfresh" not in r.headers["location"]
        return c.get(r.headers["location"]).text

    link = f'href="/openings/{o.id}"'
    assert link in show("calfresh")
    assert link not in show("medi_cal")
    assert link in show("")
    assert "for high school students" in show("calfresh", students="1")
    # a nonprofit that no longer confirms hours doesn't count
    orgs.update(id=o.org_id, confirms_hours=False)
    assert link not in show("calfresh")
    assert c.post("/openings", data={"program": "x"}).status_code == 400


def test_a_student_is_sent_from_an_adults_only_opening_to_their_own_list(teens_on):
    o = pantry_opening()  # 18 and over
    c = TestClient(app)
    assert "See high school openings" in c.get("/welcome").text
    c.post("/openings", data={"zip": "90026", "students": "1"})
    page = c.get(f"/openings/{o.id}").text
    assert "This one is for 18 and over." in page  # shown once they pick their age
    assert 'name="parent_email"' not in page  # nothing to ask a parent for
    r = c.post(f"/openings/{o.id}", data={**FORM, "age": "16-17"})
    assert "Please give your parent" not in r.text
    assert "This one is for 18 and over." in r.text
    assert 'href="/openings?students=1"' in r.text

    assert not teens()


def test_the_button_says_book_only_where_one_tap_books(teens_on):
    o = pantry_opening()
    c = TestClient(app)
    near(c)
    page = c.get(f"/openings/{o.id}").text
    assert "Book this shift" not in page and ">Like<" in page
    openings.update(id=o.id, auto_book=True)
    page = c.get(f"/openings/{o.id}").text
    assert "Book this shift" in page and ">Like<" not in page
    assert "Book this shift" in c.get("/openings").text
    # open to students, whose likes wait: never, even on a call that books adults at once
    data._db.opening_ages.insert(opening_id=o.id, min_age=16)
    assert "Book this shift" not in c.get(f"/openings/{o.id}").text


@pytest.mark.parametrize("why", ["busy", "blocked"])
def test_a_booking_that_waits_says_so_the_same_way_for_everyone(why, user, monkeypatch):
    o = pantry_opening()
    openings.update(id=o.id, auto_book=True)
    if why == "busy":  # their last free shift went since the card was drawn
        monkeypatch.setattr(data, "MAX_AUTO_BOOKED", 0)
    else:
        monkeypatch.setattr(data, "_org_blocked_volunteer", lambda *a: True)
    r = user.post(
        "/swipe",
        data={"opening_id": o.id, "liked": "1", "books": "1"},
        headers={"HX-Request": "true"},
    )
    assert "Not booked yet: " in r.text and "answers this one" in r.text
    assert "Liked!" not in r.text


def test_a_shared_link_shows_the_card_whatever_the_preferences(user, monkeypatch):
    uid = uid_of(user)
    real = data._deck_prefs
    none = {c.slug: prefs.NO for c in data.active_causes()}
    monkeypatch.setattr(data, "_deck_prefs", lambda p: {**real(p), "causes": none})
    o = pantry_opening()
    r = user.get(f"/openings/{o.id}", follow_redirects=False)
    assert r.headers["location"] == f"/deck?card={o.id}&shared=1"
    assert PANTRY not in user.get(f"/deck?card={o.id}").text
    assert PANTRY in user.get(r.headers["location"]).text
    vote = {"opening_id": o.id, "liked": "1"}
    user.post("/swipe", data=vote)
    assert not matches(where="volunteer_id = ?", where_args=[uid])
    user.post("/swipe", data={**vote, "chosen": "1"})
    (m,) = matches(where="volunteer_id = ?", where_args=[uid])
    assert m.opening_id == o.id
    page = user.get(r.headers["location"]).text  # answered already
    assert "already answered it" in page


def test_the_nonprofit_copies_the_link_of_an_open_opening():
    o = pantry_opening()
    c = coordinator()
    copied = f'/openings/{o.id}"'
    assert "Copy link" in c.get("/org").text and copied in c.get("/org").text
    # their own link opens the page everyone sees, not their dashboard
    assert PANTRY in c.get(f"/openings/{o.id}", follow_redirects=False).text
    openings.update(id=o.id, status="closed")
    assert copied not in c.get("/org").text
