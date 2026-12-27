"""Students, 14 to 17: a parent's yes, an opening's minimum age, and the permission form."""

import itertools
from datetime import datetime, timedelta

import pytest
from conftest import coordinator_for, make_opening

from app import data
from app.db import Profile, messages, profiles, screenings, shifts, teens

PARENT = "robin.parent@example.org"


_n = itertools.count(1)


def new_student(group="16-17", parent=PARENT):
    """A student who has signed up; nobody has answered yet."""
    email = f"student{next(_n)}@example.org"
    uid = profiles.insert(Profile(role="volunteer", email=email, session_version=1)).id
    data.save_onboarding(
        uid,
        display_name="Ari",
        email=email,
        lat=34.03,
        lon=-118.42,
        radius_km=60,
        causes=[c.slug for c in data.active_causes()],
        teen=(group, parent),
    )
    return uid


@pytest.fixture
def student():
    return new_student()


def open_to(age, title="Students welcome", **fields):
    fields = {
        "causes": [data.active_causes()[0].slug],
        "lat": 34.03,
        "lon": -118.42,
        "neighborhood": "Mar Vista",
        "starts_at": (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%dT10:00"),
        **fields,
    }
    o = make_opening(title, **fields)
    if age < 18:
        data.update_opening(coordinator_for()[0], o.id, min_age=age)
    return o


def deck_ids(uid):
    return {c["id"] for c in data.deck(uid, 500)}


def test_no_like_before_the_parent_agrees_and_none_on_an_adult_opening(student):
    ok, adult, sixteen = open_to(16), open_to(18, "Adults"), open_to(14, "Any student")
    younger = new_student("14-15")
    assert deck_ids(student) >= {ok.id, sixteen.id} and adult.id not in deck_ids(
        student
    )
    assert sixteen.id in deck_ids(younger) and ok.id not in deck_ids(younger)
    with pytest.raises(data.NeedsParent):
        data.swipe(student, ok.id, True)
    data.parent_agree(data.parent_key(student), "Robin Parent")
    data.parent_agree(data.parent_key(younger), "Robin Parent")
    assert data.swipe(student, ok.id, True).status == "pending"
    for uid, o in ((student, adult), (younger, ok)):  # by id, past the deck
        with pytest.raises(LookupError):
            data.swipe(uid, o.id, True)


def test_first_shift_waits_for_the_permission_form(student):
    data.parent_agree(data.parent_key(student), "Robin Parent")
    pat = coordinator_for()[0]
    plain = open_to(16)
    screened = open_to(
        16, "Screened", screening_required=True, screening_kind="background_check"
    )
    first, second = (data.swipe(student, o.id, True) for o in (plain, screened))
    data.decide(pat, first.id, True)
    data.decide(pat, second.id, True)
    assert not shifts(where="match_id IN (?, ?)", where_args=[first.id, second.id])
    assert (
        "parent permission form"
        in messages(where="match_id = ?", where_args=[first.id])[-1].body
    )
    data.confirm_screening(pat, first.id)
    assert len(shifts(where="match_id = ?", where_args=[first.id])) == 1
    # the form is not the background check: the other opening still waits for that
    assert not shifts(where="match_id = ?", where_args=[second.id])
    data.confirm_screening(pat, second.id)
    assert len(shifts(where="match_id = ?", where_args=[second.id])) == 1
    assert {
        s.kind for s in screenings(where="volunteer_id = ?", where_args=[student])
    } == {
        "parent_form",
        "background_check",
    }


def test_parent_withdraws_and_the_student_cannot_look_for_another_yes(student):
    key = data.parent_key(student)
    data.parent_agree(key, "Robin Parent")
    pat, o, other = coordinator_for()[0], open_to(16), open_to(16, "Another")
    m = data.swipe(student, o.id, True)
    data.decide(pat, m.id, True)
    data.confirm_screening(pat, m.id)
    assert data.parent_stop(key) == [(m.id, "accepted")]
    assert data.match_notice(m.id)["status"] == "withdrawn"
    assert shifts(where="match_id = ?", where_args=[m.id])[0].status == "cancelled"
    with pytest.raises(data.NeedsParent):
        data.swipe(student, other.id, True)
    with pytest.raises(ValueError):
        data.correct_parent(student, "someone.else@example.org")


def test_parent_link_is_signed_and_ends_when_the_address_is_corrected(student):
    old = data.parent_key(student)
    data.correct_parent(student, "right.parent@example.org")
    assert data.parent_view(old) is None and not data.parent_agree(old, "Robin Parent")
    assert data.parent_stop(f"{student}-{'0' * 64}") is None
    assert data.parent_view(data.parent_key(student))["status"] == "waiting"
    with pytest.raises(ValueError):  # their own mailbox, written another way
        own = profiles[student].email
        data.correct_parent(student, own.replace("@", "+mom@"))


def test_switch_off_keeps_a_student_locked(student, monkeypatch):
    data.parent_agree(data.parent_key(student), "Robin Parent")
    ok, adult = open_to(16), open_to(18, "Adults")
    monkeypatch.delenv("CAUSEMATCH_TEENS")
    assert adult.id not in deck_ids(student)
    with pytest.raises(data.NeedsParent):
        data.swipe(student, ok.id, True)
    with pytest.raises(ValueError):
        new_student()
    with pytest.raises(ValueError):
        open_to(16, "Late")


def test_deleting_the_account_erases_the_parent(student):
    data.delete_account(student)
    assert not teens(where="user_id = ?", where_args=[student])
