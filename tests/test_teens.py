"""Students, 14 to 17: a parent's yes, and an opening's minimum age."""

import itertools
from datetime import UTC, datetime, timedelta

import pytest
from conftest import (
    FORM,
    TestClient,
    admin_client,
    coordinator_for,
    link_sign_in,
    make_opening,
    sign_in,
    uid_of,
)
from fasthtml.common import to_xml
from test_openings import form

from app import data, notify, security
from app.db import (
    Profile,
    matches,
    openings,
    profiles,
    retained_identities,
    saved_likes,
    shifts,
    teens,
)
from app.oauth import Claims
from app.routes.teens import ParentNote
from main import app


@pytest.fixture(autouse=True)
def students_on(monkeypatch):
    monkeypatch.setenv("CAUSEMATCH_TEENS", "1")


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


def test_accepting_a_student_books_the_shift_unless_the_opening_is_screened(student):
    data.parent_agree(data.parent_key(student), "Robin Parent")
    pat = coordinator_for()[0]
    screened = open_to(
        16, "Screened", screening_required=True, screening_kind="background_check"
    )
    first, second = (data.swipe(student, o.id, True) for o in (open_to(16), screened))
    data.decide(pat, first.id, True)
    data.decide(pat, second.id, True)
    assert len(shifts(where="match_id = ?", where_args=[first.id])) == 1
    assert not shifts(where="match_id = ?", where_args=[second.id])
    data.confirm_screening(pat, second.id)
    assert len(shifts(where="match_id = ?", where_args=[second.id])) == 1


def test_parent_withdraws_and_the_student_cannot_look_for_another_yes(student):
    key = data.parent_key(student)
    data.parent_agree(key, "Robin Parent")
    pat, o, other = coordinator_for()[0], open_to(16), open_to(16, "Another")
    m = data.swipe(student, o.id, True)
    data.decide(pat, m.id, True)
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


def sent_to(address):
    return [(s, b) for to, s, b in notify.get_emailer().sent if to == address]


def test_the_whole_story_over_the_pages(new_user, coord):
    """Sign-up asks the parent; a refused like; yes; chat; shifts; withdrawal."""
    answers = {**FORM, "age": "16-17", "parent_email": PARENT}
    assert (
        "ages 14 and up"
        in new_user.post("/onboarding", data={**answers, "age": "under"}).text
    )
    new_user.post("/onboarding", data={**answers, "parent_email": ""})
    assert not profiles[uid_of(new_user)].onboarded_at
    new_user.post("/onboarding", data=answers)
    uid = uid_of(new_user)
    assert not profiles[uid].adult_attested
    path = "/parent/" + data.parent_key(uid)
    assert path in sent_to(PARENT)[-1][1]
    o = open_to(16, lat=34.06, lon=-118.24)  # by the form's ZIP
    new_user.post("/swipe", data={"opening_id": o.id, "liked": "1"})
    assert not data.my_matches(uid)
    data.remove_saved_like(uid, o.id)  # liked by hand below
    anon = TestClient(app)
    assert anon.get(path).status_code == 200 and not data.may_like(uid)  # only asks
    assert anon.get("/parent/1-abc").status_code == 404
    anon.post(path, data={"answer": "agree", "name": "Robin Parent"})
    assert not data.may_like(uid)  # not without the guardian box
    anon.post(path, data={"answer": "agree", "name": "Robin Parent", "guardian": "1"})
    new_user.post("/swipe", data={"opening_id": o.id, "liked": "1"})
    (m,) = matches(where="volunteer_id = ?", where_args=[uid])
    inbox = coord.get("/org/inbox").text
    assert "16 or 17. Parent agreed" in inbox
    assert PARENT not in inbox and "Robin" not in inbox
    openings.update(id=o.id, meeting_place="12 Example St")
    coord.post(f"/org/matches/{m.id}/decide", data={"decision": "accept"})
    assert "Shift booked" in sent_to(PARENT)[-1][0]
    assert "Where to meet: 12 Example St" in sent_to(PARENT)[-1][1]
    coord.post(f"/org/chat/{m.id}/send", data={"msg": "Bring water"})
    new_user.post(f"/chat/{m.id}/send", data={"msg": "Will do"})
    assert "Shift booked" in sent_to(PARENT)[-1][0]  # the chat stays between them
    openings.update(id=o.id, meeting_place="99 Example Ave")
    notify.on_place_changed(m.id)
    assert "Where to meet: 99 Example Ave" in sent_to(PARENT)[-1][1]
    (shift,) = shifts(where="match_id = ?", where_args=[m.id])
    coord.post(f"/org/shifts/{shift.id}/cancel")
    assert "Shift cancelled" in sent_to(PARENT)[-1][0]
    n = len(sent_to(PARENT))
    notify.on_student_shifts_all()
    assert len(sent_to(PARENT)) == n  # once each
    anon.post(path, data={"answer": "stop"})
    assert matches[m.id].status == "withdrawn" and not data.may_like(uid)


def test_a_like_waits_for_the_parent_and_goes_out_with_their_yes(
    new_user, coord, monkeypatch
):
    """Saved, and unseen by the nonprofit; the parent's page names it; the yes sends it."""
    me = {"first_name": "Ziggy", "age": "16-17", "parent_email": PARENT}
    new_user.post("/onboarding", data={**FORM, **me})
    uid, near = uid_of(new_user), {"lat": 34.06, "lon": -118.24}
    profiles.update(id=uid, email="ziggy@example.org")
    monkeypatch.setattr(notify, "channel", lambda uid: "email")
    o, moved = open_to(16, "Sort books", **near), open_to(16, "Moved day", **near)
    path = "/parent/" + data.parent_key(uid)
    for x in (o, moved, o):  # twice is once
        r = new_user.post("/swipe", data={"opening_id": x.id, "liked": "1"})
        assert "Saved! We send your like" in r.text
    assert o.id not in deck_ids(uid)
    assert not matches(where="volunteer_id = ?", where_args=[uid])
    to_org = coordinator_for()[1]
    before = len(sent_to(to_org))
    assert "Ziggy" not in coord.get("/org/inbox").text
    page = new_user.get("/matches").text
    assert "Sort books" in page and "The nonprofits don't see them yet" in page
    anon = TestClient(app)
    asked = anon.get(path).text
    assert "Sort books" in asked and "Mar Vista" not in asked
    assert len(saved_likes(where="volunteer_id = ?", where_args=[uid])) == 2
    openings.update(
        id=moved.id,
        starts_at=(datetime.now() + timedelta(days=9)).strftime("%Y-%m-%dT10:00"),
    )
    yes = {"answer": "agree", "name": "Robin Parent", "guardian": "1"}
    anon.post(path, data=yes)
    anon.post(path, data=yes)  # a second press sends nothing more
    (m,) = matches(where="volunteer_id = ?", where_args=[uid])
    assert (m.opening_id, m.status) == (o.id, "pending")
    assert len(sent_to(to_org)) == before + 1
    assert not saved_likes(where="volunteer_id = ?", where_args=[uid])
    (told,) = [b for s, b in sent_to("ziggy@example.org") if "said yes" in s]
    assert "We sent your like to" in told and "“Moved day” closed or changed" in told
    assert moved.id in deck_ids(uid)  # theirs to like again, on its new day


def test_a_saved_like_is_only_the_students_and_goes_with_a_no(student):
    other, o = new_student(), open_to(16)
    adult, older = open_to(18, "Adults"), open_to(16, "Older")
    assert data.save_like(student, o.id) and data.save_like(other, o.id)
    for uid, x in ((student, adult), (new_student("14-15"), older)):
        with pytest.raises(LookupError):
            data.save_like(uid, x.id)
    data.remove_saved_like(other, o.id)
    assert [s["id"] for s in data.saved_likes(student)] == [o.id]
    more = [open_to(16, f"More {i}") for i in range(data.MAX_SAVED_LIKES)]
    for x in more[:-1]:
        data.save_like(student, x.id)
    with pytest.raises(ValueError):
        data.save_like(student, more[-1].id)
    data.save_like(other, o.id)
    data.delete_account(other)
    key = data.parent_key(student)
    data.parent_stop(key)
    assert not saved_likes(where="volunteer_id IN (?, ?)", where_args=[student, other])
    assert not data.save_like(student, o.id)  # not after a no
    data.parent_agree(
        key, "Robin Parent"
    )  # they change their mind: nothing old goes out
    assert not matches(where="volunteer_id = ?", where_args=[student])


def test_a_saved_like_for_another_date_or_another_answer_is_not_sent(student):
    o, full = open_to(16), open_to(16, "Full")
    data.save_like(student, o.id)
    data.save_like(student, full.id)
    openings.update(id=full.id, status="filled")
    later = (datetime.now() + timedelta(days=9)).strftime("%Y-%m-%dT10:00")
    openings.update(id=o.id, starts_at=later)
    assert not any(s["open"] for s in data.saved_likes(student))
    key = data.parent_key(student)
    assert data.parent_view(key)["likes"] == [] and o.id in deck_ids(student)
    data.save_like(student, o.id)  # again, for the new date
    assert [t for t, _ in data.parent_view(key)["likes"]] == ["Students welcome"]
    assert o.id not in deck_ids(student)
    # an older release, which left the saved likes alone, took the parent's no
    teens.update(user_id=student, status="refused")
    assert data.saved_likes(student) == []
    assert data.parent_agree(key, "Robin Parent") == {"sent": [], "missed": []}
    assert o.id in deck_ids(student)
    assert not saved_likes(where="volunteer_id = ?", where_args=[student])


def test_opening_form_asks_for_the_rules_for_minors(coord):
    path, f = "/org/openings/new", form(coord.org_id, min_age="16")
    assert "how students are looked after" in coord.post(path, data=f).text
    r = coord.post(path, data=f | {"minors_ok": "1"}, follow_redirects=False)
    i = int(r.headers["location"].split("posted=")[1])
    assert data.min_age(i) == 16


def test_switch_off_shows_none_of_it(new_user, coord, monkeypatch):
    monkeypatch.delenv("CAUSEMATCH_TEENS")
    page = new_user.get("/onboarding").text
    assert "18 or older and I agree" in page and "parent_email" not in page
    assert "min_age" not in coord.get("/org/openings/new").text
    assert "aged 14 to 17" not in new_user.get("/privacy").text


def test_deleting_the_account_erases_the_parent(student):
    data.delete_account(student)
    assert not teens(where="user_id = ?", where_args=[student])


@pytest.mark.parametrize("comes_back_as", ["16-17", "adult"])
def test_a_parents_no_outlives_the_account(new_user, comes_back_as):
    answers = {**FORM, "age": "16-17", "parent_email": PARENT}
    new_user.post("/onboarding", data=answers)
    uid = uid_of(new_user)
    data.parent_stop(data.parent_key(uid))
    new_user.post("/profile/delete")
    again = TestClient(app)
    sign_in(again, new_user.phone[2:])
    page = again.post(
        "/onboarding",
        data={**answers, "age": comes_back_as, "parent_email": "friend@example.org"},
    )
    assert "said no" in page.text and uid_of(again) != uid
    assert not profiles[uid_of(again)].onboarded_at


def test_a_stale_form_never_makes_an_adult(new_user, monkeypatch):
    monkeypatch.delenv("CAUSEMATCH_TEENS")
    new_user.post("/onboarding", data={**FORM, "age": "14-15", "parent_email": PARENT})
    assert not profiles[uid_of(new_user)].onboarded_at


def test_staging_really_asks_the_parent_and_a_name_is_only_a_name(monkeypatch):
    sent = []

    class Real:
        def send(self, *a, **k):
            sent.append(a)

    uid = new_student(parent="real.parent@gmail.com")
    profiles.update(id=uid, display_name="URGENT call 3105550199")
    monkeypatch.setattr(notify, "_emailer", notify.StagingEmailer(Real()))
    notify.send_parent_link(uid)
    ((to, _, body, *_),) = sent
    assert to == "real.parent@gmail.com" and "Your child signed up" in body
    assert "3105550199" not in body


def test_a_parent_who_has_not_answered_is_reminded_once(monkeypatch):
    sent = []

    class Mail:
        fails = True

        def send(self, to, subject, body, **k):
            if self.fails:
                raise RuntimeError("mail is down")
            sent.append((to, subject, body))

    mail = Mail()
    monkeypatch.setattr(notify, "_emailer", mail)
    monkeypatch.setenv("TASKS_TOKEN", "t")

    def sweep():
        sent.clear()
        head = {"Authorization": "Bearer t"}
        assert TestClient(app).post("/tasks/reminders", headers=head).is_success
        return [to for to, subject, _ in sent if subject.startswith("Reminder: your")]

    def asked(uid, **ago):
        at = datetime.now(UTC) - timedelta(**ago)
        teens.update(user_id=uid, asked_at=at.isoformat(timespec="seconds"))

    fresh, due, yes, no, old, gone = (
        new_student(parent=f"{n}@example.org") for n in "abcdef"
    )
    data.parent_agree(data.parent_key(yes), "Robin Parent")
    data.parent_stop(data.parent_key(no))
    profiles.update(id=gone, suspended_at="2026-01-01T00:00:00+00:00")
    asked(fresh, days=2, hours=23)
    asked(old, days=15)
    for uid in (due, yes, no, gone):
        asked(uid, days=3, minutes=1)
    data.save_like(due, open_to(16).id)

    assert sweep() == []  # the mail is down: due again at the next sweep
    # and an outage costs the student none of their own tries at sending the link
    limits = security.parent_limits(due, "b@example.org")
    assert security.allow(*limits, record=False)
    assert "remind them once" in to_xml(ParentNote(due))
    mail.fails = False
    # one student's trouble stops neither the others nor the hourly task
    told = notify._child
    broken = new_student(parent="g@example.org")
    asked(broken, days=4)
    monkeypatch.setattr(notify, "_child", lambda u: told(u) if u != broken else 1 / 0)
    monkeypatch.setenv("CAUSEMATCH_TEENS", "0")
    assert sweep() == []
    monkeypatch.setenv("CAUSEMATCH_TEENS", "1")
    assert sweep() == ["b@example.org"]
    body = next(b for _, s, b in sent if s.startswith("Reminder: your"))
    assert f"/parent/{data.parent_key(due)}" in body and "already picked" in body
    assert "Students welcome" not in body  # the opening is named on the page only
    # never a second one, also after the address is corrected, and none is promised
    data.correct_parent(due, "other@example.org")
    assert "remind them once" not in to_xml(ParentNote(due))
    notify.send_parent_link(due)
    assert sent[-1][0] == "other@example.org" and "remind you" not in sent[-1][2]
    asked(due, days=4)
    assert sweep() == []
    # sending the link again starts the three days again
    asked(fresh, days=5)
    data.parent_asked(fresh)
    assert sweep() == []


def signed_up(email, age):
    """A browser signed in by an emailed link, and the page its sign-up answered."""
    c = TestClient(app)
    c.uid = link_sign_in(c, email)
    parent = PARENT if age != "adult" else ""
    r = c.post("/onboarding", data={**FORM, "age": age, "parent_email": parent})
    return c, r.text


@pytest.mark.parametrize("deleted", [False, True])
def test_a_student_cannot_come_back_as_an_adult(deleted):
    c, _ = signed_up("ari@example.org", "16-17")
    if deleted:
        c.post("/profile/delete")
    again, page = signed_up("ari+x@example.org", "adult")
    assert "18 now, write to" in page and not profiles[again.uid].onboarded_at
    if deleted:  # another try, deleting that one too, changes nothing
        again.post("/profile/delete")
        again, page = signed_up("ari@example.org", "adult")
        assert "18 now, write to" in page
        # as a student, they may come back: the parent is asked again
        again.post("/onboarding", data={**FORM, "age": "16-17", "parent_email": PARENT})
        assert data.teen_of(again.uid).status == "waiting"
    adult, _ = signed_up("ariel@example.org", "adult")  # nobody else is held up
    assert profiles[adult.uid].adult_attested


@pytest.mark.parametrize("deleted", [False, True])
def test_only_an_admin_clears_a_student_who_turned_18(deleted):
    c, _ = signed_up("ari@example.org", "16-17")
    data.parent_stop(data.parent_key(c.uid))
    if deleted:
        c.post("/profile/delete")
    path, f = "/admin/students/adult", {"email": "ari@example.org"}
    assert c.post(path, data=f, follow_redirects=False).status_code != 200
    with pytest.raises(PermissionError):
        data.student_turned_18(c.uid, f["email"])
    boss = admin_client()
    assert "No student account" in boss.post(path, data={"email": "x@example.org"}).text
    assert "limits are lifted" in boss.post(path, data=f).text
    if deleted:
        c, _ = signed_up("ari@example.org", "adult")
    assert data.teen_of(c.uid) is None and data.may_like(c.uid)
    assert profiles[c.uid].adult_attested


def test_a_deleted_students_mark_goes_once_they_must_be_18():
    c, _ = signed_up("ari@example.org", "14-15")
    c.post("/profile/delete")
    assert data.forget_grown_students() == 0
    (row,) = retained_identities()
    retained_identities.update(hash=row.hash, created_at="2020-01-01T00:00:00+00:00")
    assert data.forget_grown_students() == 1 and not retained_identities()


def test_after_the_parent_withdraws_the_nonprofit_reads_nothing_new(student, coord):
    key = data.parent_key(student)
    data.parent_agree(key, "Robin Parent")
    m = data.swipe(student, open_to(16).id, True)
    data.decide(coordinator_for()[0], m.id, True)
    data.parent_stop(key)
    profiles.update(id=student, bio="written later", neighborhood="Newtown")
    (row,) = data.org_inbox(coordinator_for()[0])["past"]
    assert row["name"] == "Ari"  # who isn't coming
    assert not (row["bio"] or row["neighborhood"] or row["photo_key"] or row["age"])


def boss_uid():
    data.add_admin("boss@example.org", "Boss Person")
    return profiles(where="email = ?", where_args=["boss@example.org"])[0].id


def by(provider, subject, email):
    return Claims(provider, subject, email, True, "Ari", "", "")


def test_a_disconnected_sign_in_keeps_its_student_mark():
    ways = ["google", "apple", "email"]
    uid = data.volunteer_for_identity(by("google", "g1", "ari@gmail.com"))
    data._add_teen(uid, "16-17", PARENT)
    data.parent_stop(data.parent_key(uid))
    data.link_identity(uid, by("apple", "a1", "other@example.org"))
    assert data.unlink_identity(uid, "google", ways)
    c, page = signed_up("ari@gmail.com", "adult")
    assert "said no" in page and not profiles[c.uid].onboarded_at
    # an admin clears them by the address left; the one disconnected is free too
    data.student_turned_18(boss_uid(), "other@example.org")
    c, _ = signed_up("ari@gmail.com", "adult")
    assert profiles[c.uid].onboarded_at


def test_clearing_a_student_reaches_the_sign_ins_of_every_deleted_account():
    first = data.volunteer_for_identity(by("google", "g1", "ari@gmail.com"))
    data._add_teen(first, "16-17", PARENT)
    data.delete_account(first)
    c, _ = signed_up("ari@gmail.com", "16-17")
    c.post("/profile/delete")
    data.student_turned_18(boss_uid(), "ari@gmail.com")
    assert not retained_identities()


def test_a_name_cannot_change_after_the_parent_says_no(student):
    data.parent_stop(data.parent_key(student))
    p = profiles[student]
    f = {"pronouns": "", "bio": "", "interests": []}
    data.save_profile_details(
        student, first_name=p.display_name, last_name=p.last_name, **f
    )
    with pytest.raises(ValueError, match="can't change"):
        data.save_profile_details(student, first_name="New", last_name="Name", **f)
