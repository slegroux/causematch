"""Shifts: made on accept, scheduled again by a coordinator, marked after they start."""

import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from conftest import (
    PANTRY,
    ROOT,
    coordinator,
    coordinator_for,
    make_opening,
    pantry_opening,
    volunteer,
)

from app import data, notify
from app.db import matches, openings, orgs, shifts

LA = ZoneInfo("America/Los_Angeles")
FMT = "%Y-%m-%dT%H:%M"


# A fixed instant, clear of both DST changes, so no test depends on the day it runs.
NOW = datetime(2026, 10, 15, 9, 0, tzinfo=LA)
OPENING_START = "2026-10-22T09:00"


class Clock:
    def __init__(self, monkeypatch):
        self.at = NOW
        self.monkeypatch = monkeypatch

    def freeze(self):
        """Stop the clock here. After sign-in: login tokens expire on the real clock."""
        self.monkeypatch.setattr(data, "_local_now", lambda: self.at.strftime(FMT))
        self.monkeypatch.setattr(
            data, "_now", lambda: self.at.astimezone(UTC).isoformat(timespec="seconds")
        )

    def advance(self, **delta):
        self.at += timedelta(**delta)

    def local(self, **delta):
        return (self.at + timedelta(**delta)).strftime(FMT)


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


@pytest.fixture
def world(clock):
    """Volunteer A with a pending match on org 0's opening; coordinators of org 0 and 1."""

    w = SimpleNamespace()
    w.a, w.b = volunteer("Zelda"), volunteer("Bianca")
    w.org0, w.org1 = coordinator(0), coordinator(1)
    w.opening = pantry_opening()
    openings.update(id=w.opening.id, starts_at=OPENING_START)
    w.opening = openings[w.opening.id]
    assert w.opening.org_id == orgs()[0].id
    clock.freeze()  # before the like: on the real clock the opening has passed
    w.match = data.swipe(w.a.uid, w.opening.id, True)
    return w


@pytest.fixture
def accepted(world):
    data.decide(world.org0.uid, world.match.id, True)
    return world


def shifts_of(match):
    return shifts(where="match_id = ?", where_args=[match.id], order_by="starts_at")


def test_accept_creates_the_first_shift_at_the_openings_start(accepted):
    [s] = shifts_of(accepted.match)
    assert (s.starts_at, s.status) == (accepted.opening.starts_at, "scheduled")


def test_decline_and_pending_make_no_shift(world):
    assert shifts.count == 0
    data.decide(world.org0.uid, world.match.id, False)
    assert shifts.count == 0


def test_add_shift_for_another_orgs_match_is_refused(accepted, clock):
    with pytest.raises(PermissionError):
        data.add_shift(accepted.org1.uid, accepted.match.id, clock.local(days=3))
    assert shifts.count == 1


def test_add_shift_needs_an_accepted_match(world, clock):
    with pytest.raises(ValueError, match="not accepted"):
        data.add_shift(world.org0.uid, world.match.id, clock.local(days=3))


def test_add_shift_in_the_past_is_refused(accepted, clock):
    for bad in (clock.local(days=-1), clock.local()):
        with pytest.raises(ValueError, match="future"):
            data.add_shift(accepted.org0.uid, accepted.match.id, bad)
    assert shifts.count == 1


def test_add_shift_is_limited_to_366_days_and_to_real_times(accepted, clock):
    uid, mid = accepted.org0.uid, accepted.match.id
    with pytest.raises(ValueError, match="12 months"):
        data.add_shift(uid, mid, clock.local(days=367))
    for junk in ("", "tomorrow", "2030-02-30T10:00", None, 5):
        with pytest.raises(ValueError):
            data.add_shift(uid, mid, junk)
    data.add_shift(uid, mid, clock.local(days=366))
    assert shifts.count == 2


def test_a_second_shift_on_the_same_match_is_recorded_once(accepted, clock):
    when = clock.local(days=3)
    s = data.add_shift(accepted.org0.uid, accepted.match.id, when)
    assert (s.match_id, s.starts_at, s.status) == (accepted.match.id, when, "scheduled")
    with pytest.raises(ValueError, match="already"):
        data.add_shift(accepted.org0.uid, accepted.match.id, when)
    assert len(shifts_of(accepted.match)) == 2


def test_complete_before_the_start_is_refused(accepted, clock):
    [s] = shifts_of(accepted.match)
    with pytest.raises(ValueError, match="not started"):
        data.complete_shift(accepted.org0.uid, s.id, True)
    assert shifts[s.id].status == "scheduled"


def test_complete_marks_the_status_and_who(accepted, clock):
    [s] = shifts_of(accepted.match)
    clock.at = datetime.fromisoformat(s.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    done = data.complete_shift(accepted.org0.uid, s.id, True)
    assert (done.status, done.marked_by) == ("completed", accepted.org0.uid)
    assert done.marked_at
    with pytest.raises(PermissionError):
        data.complete_shift(accepted.org1.uid, s.id, False)


def test_one_correction_within_seven_days_then_no_more(accepted, clock):
    [s] = shifts_of(accepted.match)
    clock.at = datetime.fromisoformat(s.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    uid = accepted.org0.uid
    data.complete_shift(uid, s.id, True)
    clock.advance(days=6)
    assert data.complete_shift(uid, s.id, False).status == "no_show"
    with pytest.raises(ValueError, match="corrected"):
        data.complete_shift(uid, s.id, True)
    assert shifts[s.id].status == "no_show"


def test_a_mark_after_seven_days_is_refused(accepted, clock):
    [s] = shifts_of(accepted.match)
    clock.at = datetime.fromisoformat(s.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    data.complete_shift(accepted.org0.uid, s.id, True)
    clock.advance(days=7, minutes=1)
    with pytest.raises(ValueError, match="7 days"):
        data.complete_shift(accepted.org0.uid, s.id, False)
    assert shifts[s.id].status == "completed"
    # marking the same result again is harmless
    assert data.complete_shift(accepted.org0.uid, s.id, True).status == "completed"


def test_withdraw_cancels_future_shifts_but_not_past_completed_ones(accepted, clock):
    uid, mid = accepted.org0.uid, accepted.match.id
    [first] = shifts_of(accepted.match)
    later = data.add_shift(uid, mid, clock.local(days=30))
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    data.complete_shift(uid, first.id, True)
    data.withdraw(accepted.a.uid, mid)
    assert shifts[first.id].status == "completed"
    assert shifts[later.id].status == "cancelled"
    assert matches[mid].status == "withdrawn"


def test_withdraw_leaves_a_past_unmarked_shift_to_be_marked(accepted, clock):
    [first] = shifts_of(accepted.match)
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    data.withdraw(accepted.a.uid, accepted.match.id)
    assert shifts[first.id].status == "scheduled"
    assert data.complete_shift(accepted.org0.uid, first.id, False).status == "no_show"


def test_cancelled_shift_cannot_be_marked(accepted, clock):
    [first] = shifts_of(accepted.match)
    data.withdraw(accepted.a.uid, accepted.match.id)
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    assert shifts[first.id].status == "cancelled"
    with pytest.raises(ValueError, match="cancelled"):
        data.complete_shift(accepted.org0.uid, first.id, True)


def test_volunteer_history_shows_only_their_own(accepted, clock):
    other = data.swipe(accepted.b.uid, accepted.opening.id, True)
    data.decide(accepted.org0.uid, other.id, True)
    data.add_shift(accepted.org0.uid, accepted.match.id, clock.local(days=3))
    mine = accepted.a.get("/history")
    assert mine.status_code == 200 and PANTRY in mine.text
    assert "Upcoming" in mine.text
    assert "Waiting for the nonprofit" not in mine.text
    assert len(data.my_shifts(accepted.a.uid)["upcoming"]) == 2
    assert len(data.my_shifts(accepted.b.uid)["upcoming"]) == 1
    # A's history never names B's shift: compare ids
    ids = {s["id"] for s in data.my_shifts(accepted.a.uid)["upcoming"]}
    assert ids == {s.id for s in shifts_of(accepted.match)}
    assert not any(s["id"] in ids for s in data.my_shifts(accepted.b.uid)["upcoming"])


def test_shift_states_read_the_same_on_both_sides(accepted, clock):
    [first] = shifts_of(accepted.match)
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    data.add_shift(accepted.org0.uid, accepted.match.id, clock.local(days=3))
    vol, org = accepted.a.get("/history").text, accepted.org0.get("/org/shifts").text
    assert (
        "Waiting for the nonprofit to mark you present" in vol
        and "Not marked yet" in org
    )
    assert vol.count("Upcoming") == 2 and org.count("Upcoming") == 2  # section + pill
    assert "Not marked yet" not in vol and "Waiting for the nonprofit" not in org


def test_volunteers_of_one_shift_share_a_card_and_are_marked_apart(accepted, clock):
    uid = accepted.org0.uid
    data.decide(uid, data.swipe(accepted.b.uid, accepted.opening.id, True).id, True)
    page = accepted.org0.get("/org/shifts").text
    assert page.count(accepted.opening.title) == 1  # one card, both names on it
    assert "Cancel for Zelda" in page and "Cancel for Bianca" in page
    [first] = shifts_of(accepted.match)
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=4
    )
    data.complete_shift(uid, first.id, True, "180")
    page = accepted.org0.get("/org/shifts").text
    marked = page[page.index("Marked this week") :]
    assert "3 hours confirmed" in marked and "Bianca" not in marked
    assert f"/org/shifts/{first.id}/mark" in marked  # the one correction is still there
    # used, it stays on the page so the coordinator sees it was saved, with no second one
    data.complete_shift(uid, first.id, True, "120")
    page = accepted.org0.get("/org/shifts").text
    marked = page[page.index("Marked this week") :]
    assert "2 hours confirmed" in marked and "Corrected" in marked
    assert f"/org/shifts/{first.id}/mark" not in marked


def test_history_splits_upcoming_and_past_and_hides_cancelled(accepted, clock):
    uid, mid = accepted.org0.uid, accepted.match.id
    [first] = shifts_of(accepted.match)
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    data.complete_shift(uid, first.id, True)
    soon = data.add_shift(uid, mid, clock.local(days=2))
    gone = data.add_shift(uid, mid, clock.local(days=4))
    data.withdraw(accepted.a.uid, mid)
    h = data.my_shifts(accepted.a.uid)
    assert [s["id"] for s in h["upcoming"]] == []
    assert [s["id"] for s in h["past"]] == [first.id]
    assert {soon.id, gone.id}.isdisjoint(s["id"] for s in h["past"])
    page = accepted.a.get("/history").text
    assert "Attended" in page


def test_org_shifts_lists_to_mark_upcoming_and_recent(accepted, clock):
    uid = accepted.org0.uid
    [first] = shifts_of(accepted.match)
    later = data.add_shift(uid, accepted.match.id, clock.local(days=40))
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    box = data.org_shifts(uid)
    assert [s["id"] for s in box["to_mark"]] == [first.id]
    assert [s["id"] for s in box["upcoming"]] == [later.id]
    assert box["to_mark"][0]["name"].startswith("Zelda")
    assert data.org_shifts(accepted.org1.uid) == {
        "upcoming": [],
        "to_mark": [],
        "marked": [],
    }
    data.complete_shift(uid, first.id, True)
    assert [s["id"] for s in data.org_shifts(uid)["marked"]] == [first.id]
    clock.advance(days=8)
    assert data.org_shifts(uid)["marked"] == []


def test_coordinator_pages_mark_and_schedule(accepted, clock):
    [first] = shifts_of(accepted.match)
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    page = accepted.org0.get("/org/shifts")
    assert page.status_code == 200 and "Attended" in page.text and "Zelda" in page.text
    r = accepted.org0.post(
        f"/org/shifts/{first.id}/mark",
        data={"result": "no_show"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and shifts[first.id].status == "no_show"
    r = accepted.org0.post(
        f"/org/shifts/{first.id}/mark", data={"result": "maybe"}, follow_redirects=False
    )
    assert r.status_code == 400
    form = accepted.org0.get(f"/org/matches/{accepted.match.id}/shifts/new")
    assert form.status_code == 200 and "datetime-local" in form.text
    r = accepted.org0.post(
        f"/org/matches/{accepted.match.id}/shifts/new",
        data={"starts_at": clock.local(days=-1)},
        follow_redirects=False,
    )
    assert r.status_code == 200 and "future" in r.text
    r = accepted.org0.post(
        f"/org/matches/{accepted.match.id}/shifts/new",
        data={"starts_at": clock.local(days=5)},
        follow_redirects=False,
    )
    assert r.status_code == 303 and len(shifts_of(accepted.match)) == 2
    inbox = accepted.org0.get("/org/inbox").text
    assert "Schedule another shift" in inbox


def test_another_orgs_shift_ids_get_403(accepted, clock):
    [first] = shifts_of(accepted.match)
    shifts.update(id=first.id, starts_at="2020-01-01T09:00")
    r = accepted.org1.post(
        f"/org/shifts/{first.id}/mark",
        data={"result": "attended"},
        follow_redirects=False,
    )
    assert r.status_code == 403 and shifts[first.id].status == "scheduled"
    r = accepted.org1.post(
        f"/org/matches/{accepted.match.id}/shifts/new",
        data={"starts_at": clock.local(days=5)},
        follow_redirects=False,
    )
    assert r.status_code == 403 and shifts.count == 1
    for bad in (0, 2**63, 999999):
        r = accepted.org0.post(
            f"/org/shifts/{bad}/mark",
            data={"result": "attended"},
            follow_redirects=False,
        )
        assert r.status_code == 403


def test_accepting_after_the_opening_started_creates_no_shift(world, clock):
    clock.advance(days=8)  # the opening started while the like was pending
    data.decide(world.org0.uid, world.match.id, True)
    assert shifts_of(world.match) == []
    assert data.org_shifts(world.org0.uid)["to_mark"] == []
    # the coordinator can still schedule one
    s = data.add_shift(world.org0.uid, world.match.id, clock.local(days=2))
    assert s.kind == "added"


def test_shifts_record_who_made_and_who_corrected_them(accepted, clock):
    [first] = shifts_of(accepted.match)
    assert (first.kind, first.created_by) == ("accept", accepted.org0.uid)
    second = coordinator_for(0, "second@example.org")[0]
    added = data.add_shift(second, accepted.match.id, clock.local(days=3))
    assert (added.kind, added.created_by) == ("added", second)
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    data.complete_shift(accepted.org0.uid, first.id, True)
    done = data.complete_shift(second, first.id, False)
    assert (done.marked_by, done.corrected_by) == (accepted.org0.uid, second)


@pytest.mark.parametrize("value", ["2026-10-20T10:00", "2026-10-20T10:00:00"])
def test_a_value_with_or_without_seconds_is_accepted(accepted, value):
    s = data.add_shift(accepted.org0.uid, accepted.match.id, value)
    assert s.starts_at == "2026-10-20T10:00"


@pytest.mark.parametrize(
    "value", ["", "tomorrow", "2026-10-20 10:00", "2026-10-20T10:00:30", "2026-10-20"]
)
def test_a_bad_date_gets_a_friendly_message(accepted, value):
    r = accepted.org0.post(
        f"/org/matches/{accepted.match.id}/shifts/new",
        data={"starts_at": value},
        follow_redirects=False,
    )
    assert r.status_code == 200 and "pick a date and a time" in r.text
    assert "strptime" not in r.text and "does not match format" not in r.text
    assert len(shifts_of(accepted.match)) == 1


def test_cancel_shift_only_before_it_starts(accepted, clock):
    uid = accepted.org0.uid
    [first] = shifts_of(accepted.match)
    later = data.add_shift(uid, accepted.match.id, clock.local(days=30))
    gone = data.cancel_shift(uid, later.id)
    assert (gone.status, gone.cancelled_by) == ("cancelled", uid) and gone.cancelled_at
    with pytest.raises(ValueError):
        data.cancel_shift(uid, later.id)
    with pytest.raises(PermissionError):
        data.cancel_shift(accepted.org1.uid, first.id)
    assert shifts[first.id].status == "scheduled"
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=1
    )
    with pytest.raises(ValueError):
        data.cancel_shift(uid, first.id)
    assert data.my_shifts(accepted.a.uid)["upcoming"] == []


def test_cancel_route(accepted, clock):
    [first] = shifts_of(accepted.match)
    page = accepted.org0.get("/org/shifts").text
    assert "Cancel this shift" in page
    r = accepted.org0.post(f"/org/shifts/{first.id}/cancel", follow_redirects=False)
    assert r.status_code == 303 and shifts[first.id].status == "cancelled"
    r = accepted.org0.post(f"/org/shifts/{first.id}/cancel", follow_redirects=False)
    assert r.status_code == 303 and "notice=unavailable" in r.headers["location"]


def test_closing_an_opening_cancels_its_future_shifts_only(accepted, clock):
    uid = accepted.org0.uid
    [first] = shifts_of(accepted.match)
    later = data.add_shift(uid, accepted.match.id, clock.local(days=30))
    clock.at = datetime.fromisoformat(first.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    data.complete_shift(uid, first.id, True)
    data.close_opening(uid, accepted.opening.id)
    assert shifts[later.id].status == "cancelled"
    assert shifts[first.id].status == "completed"


def weekly(world):
    openings.update(id=world.opening.id, recurrence="weekly")


def test_same_time_next_week_adds_a_shift_seven_days_after_the_latest(world, clock):
    weekly(world)
    data.decide(world.org0.uid, world.match.id, True)
    uid = world.org0.uid
    assert data.repeat_shift(uid, world.match.id).starts_at == "2026-10-29T09:00"
    assert data.repeat_shift(uid, world.match.id).starts_at == "2026-11-05T09:00"
    # a cancelled latest shift does not count
    last = shifts_of(world.match)[-1]
    data.cancel_shift(uid, last.id)
    assert data.repeat_shift(uid, world.match.id).starts_at == "2026-11-05T09:00"
    with pytest.raises(PermissionError):
        data.repeat_shift(world.org1.uid, world.match.id)


def test_same_time_next_week_keeps_the_wall_clock_across_dst(world, clock):
    weekly(world)
    openings.update(id=world.opening.id, starts_at="2026-10-29T09:00")
    data.decide(world.org0.uid, world.match.id, True)  # next week crosses Nov 1
    assert data.repeat_shift(world.org0.uid, world.match.id).starts_at == (
        "2026-11-05T09:00"
    )


def test_same_time_next_week_needs_a_weekly_opening(accepted):
    with pytest.raises(ValueError, match="weekly"):
        data.repeat_shift(accepted.org0.uid, accepted.match.id)


def test_same_time_next_week_button_and_route(world, clock):
    weekly(world)
    data.decide(world.org0.uid, world.match.id, True)
    assert "Same time next week" in world.org0.get("/org/shifts").text
    assert "Same time next week" in world.org0.get("/org/inbox").text
    r = world.org0.post(
        f"/org/matches/{world.match.id}/shifts/repeat", follow_redirects=False
    )
    assert r.status_code == 303 and len(shifts_of(world.match)) == 2
    page = world.org0.get("/org/shifts").text
    assert page.count("Same time next week") == 1  # only on the latest shift
    r = world.org1.post(
        f"/org/matches/{world.match.id}/shifts/repeat", follow_redirects=False
    )
    assert r.status_code == 403 and len(shifts_of(world.match)) == 2


def test_a_time_skipped_by_dst_is_refused(accepted):
    with pytest.raises(ValueError, match="doesn't exist"):
        data.add_shift(accepted.org0.uid, accepted.match.id, "2027-03-14T02:30")
    assert len(shifts_of(accepted.match)) == 1


def test_a_time_in_the_repeated_fall_back_hour_is_accepted_as_written(accepted):
    s = data.add_shift(accepted.org0.uid, accepted.match.id, "2026-11-01T01:30")
    assert s.starts_at == "2026-11-01T01:30"
    # the same string again is a duplicate, not a second 01:30
    with pytest.raises(ValueError, match="already"):
        data.add_shift(accepted.org0.uid, accepted.match.id, "2026-11-01T01:30")


def run_python(code, db_path):
    env = {**os.environ, "CAUSEMATCH_DB": str(db_path)}
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_adding_a_column_to_shift_keeps_its_rows_and_heals_the_old_trigger(tmp_path):
    """The early build's trigger broke every later transform of `shift`: the rename
    failed half-way and the rows were stranded. Starting up must drop it first."""
    code = """
import importlib
import app.db as d
d.db.execute(
    "CREATE TRIGGER shift_with_match AFTER DELETE ON match "
    "BEGIN DELETE FROM shift WHERE match_id = OLD.id; END"
)
d.shifts.insert(d.Shift(match_id=1, starts_at="2030-01-01T09:00", status="scheduled"))
d = importlib.reload(d)  # a restart: the trigger must go before any transform
assert not d.db.q("select 1 from sqlite_master where type = 'trigger'")
class Shift:
    __annotations__ = {**d.Shift.__annotations__, "note": str}
d.db.create(Shift, pk="id", transform=True)
rows = d.db.q("select match_id, starts_at, note from shift")
assert [(r["match_id"], r["starts_at"], r["note"]) for r in rows] == [
    (1, "2030-01-01T09:00", None)
], rows
print("ok")
"""
    done = run_python(code, tmp_path / "t.db")
    assert done.returncode == 0 and "ok" in done.stdout, done.stderr[-800:]


def test_the_ics_is_one_event_in_los_angeles_time(accepted):
    openings.update(id=accepted.opening.id, title="Sort, pack; then\nstack")
    [s] = shifts_of(accepted.match)
    r = accepted.a.get(f"/shifts/{s.id}.ics")
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/calendar; charset=utf-8"
    assert r.headers["content-disposition"].startswith("attachment;")
    raw = r.content.decode()
    assert raw.endswith("\r\n") and "\n" not in raw.replace("\r\n", "")
    assert all(len(line.encode()) <= 75 for line in raw.split("\r\n"))
    lines = raw.replace("\r\n ", "").split("\r\n")  # unfolded
    assert lines.count("BEGIN:VEVENT") == 1 and "END:VEVENT" in lines
    assert "DTSTART;TZID=America/Los_Angeles:20261022T090000" in lines
    assert "DTEND;TZID=America/Los_Angeles:20261022T120000" in lines
    assert f"SUMMARY:Sort\\, pack\\; then\\nstack · {orgs()[0].name}" in lines
    assert f"DESCRIPTION:Chat with {orgs()[0].name}: " in "\n".join(lines)
    assert f"https://causematch.test/chat/{accepted.match.id}" in raw.replace(
        "\r\n ", ""
    )
    assert any(line.startswith(f"UID:shift-{s.id}@") for line in lines)


def test_only_the_volunteer_on_an_upcoming_shift_gets_its_ics(accepted, clock, anon):
    [s] = shifts_of(accepted.match)
    path = f"/shifts/{s.id}.ics"
    assert accepted.b.get(path).status_code == 404  # another volunteer
    for staff in (accepted.org0, accepted.org1):  # turned away before the handler
        assert staff.get(path, follow_redirects=False).status_code in (303, 403)
    r = anon.get(path, follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, "/login")
    clock.advance(days=8)  # past
    assert accepted.a.get(path).status_code == 404
    clock.at = NOW
    data.cancel_shift(accepted.org0.uid, s.id)
    assert accepted.a.get(path).status_code == 404


# --- the volunteer's side: "Can't make this one" and "Still coming?" ------------------


def org_emails(subject):
    return [(to, body) for to, s, body in notify.get_emailer().sent if subject in s]


def test_a_match_with_no_shift_booked_does_not_show_a_date(accepted):
    booked = accepted.a.get("/matches").text
    assert "Oct 22, 9:00 AM" in booked and "No shift booked" not in booked
    [first] = shifts_of(accepted.match)
    accepted.org0.post(f"/org/shifts/{first.id}/cancel")
    page = accepted.a.get("/matches").text
    assert "No shift booked" in page and "Oct 22, 9:00 AM" not in page


def test_a_volunteer_cancels_one_shift_keeps_the_match_and_the_org_hears(
    accepted, clock
):
    mid = accepted.match.id
    [first] = shifts_of(accepted.match)
    later = data.add_shift(accepted.org0.uid, mid, clock.local(days=14))
    for page in ("/matches", f"/chat/{mid}"):  # the next shift, and the way out of it
        assert f'href="/shifts/{first.id}/cancel"' in accepted.a.get(page).text
    assert "Can't make" in accepted.a.get(f"/shifts/{first.id}/cancel").text
    r = accepted.a.post(
        f"/shifts/{first.id}/cancel",
        data={"reason": "  My kid is sick  "},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/matches?notice=cancelled"
    assert (shifts[first.id].status, shifts[first.id].cancelled_by) == (
        "cancelled",
        accepted.a.uid,
    )
    assert shifts[later.id].status == "scheduled" and matches[mid].status == "accepted"
    [(to, body)] = org_emails("A volunteer can't make")
    assert to == "coord0@example.org" and "Their reason: My kid is sick" in body
    assert f"/org/chat/{mid}" in body and "urgent" not in body  # a week out: no call
    assert "Zelda" not in body
    assert f'href="/shifts/{later.id}/cancel"' in accepted.a.get("/matches").text
    # done once: the same shift again is a 404, and no second email
    r = accepted.a.post(f"/shifts/{first.id}/cancel", follow_redirects=False)
    assert r.status_code == 404 and len(org_emails("A volunteer can't make")) == 1


def test_a_withdrawal_emails_the_coordinators(accepted):
    r = accepted.a.post(
        f"/matches/{accepted.match.id}/withdraw", follow_redirects=False
    )
    assert r.status_code == 303 and matches[accepted.match.id].status == "withdrawn"
    [(to, body)] = org_emails("A volunteer withdrew from")
    assert to == "coord0@example.org" and "spot is open again" in body


def test_still_coming_yes_is_recorded_and_the_coordinator_sees_confirmed(
    accepted, clock
):
    [s] = shifts_of(accepted.match)
    page = accepted.a.get(f"/shifts/{s.id}/confirm").text
    assert "Yes, I&#x27;ll be there" in page or "Yes, I'll be there" in page
    assert f'href="/shifts/{s.id}/cancel"' in page  # "Can't make it": item 1's page
    assert "Confirmed" not in accepted.org0.get("/org/shifts").text
    r = accepted.a.post(f"/shifts/{s.id}/confirm", follow_redirects=False)
    assert r.headers["location"] == "/matches?notice=confirmed"
    assert shifts[s.id].confirmed_at and shifts[s.id].status == "scheduled"
    assert "Confirmed" in accepted.org0.get("/org/shifts").text


def test_a_volunteers_upcoming_shift_offers_the_calendar_outside_any_fold(accepted):
    [s] = shifts_of(accepted.match)
    ics = f'href="/shifts/{s.id}.ics"'
    for path in (
        "/matches",
        f"/chat/{accepted.match.id}",
        "/history",
        f"/shifts/{s.id}/confirm",
    ):
        page = accepted.a.get(path).text
        unfolded = re.sub(r"<details.*?</details>", "", page, flags=re.DOTALL)
        assert ics in unfolded, path
        assert "calendar.google.com" in unfolded and "(opens in a new tab)" in unfolded
    # the coordinator's chat and shift list stay as they were
    assert ".ics" not in accepted.org0.get(f"/org/chat/{accepted.match.id}").text
    assert ".ics" not in accepted.org0.get("/org/shifts").text


def test_a_pending_withdrawal_emails_no_one(world):
    world.a.post(f"/matches/{world.match.id}/withdraw")
    assert matches[world.match.id].status == "withdrawn"
    assert not org_emails("A volunteer withdrew from")


def test_shift_length_is_copied_from_the_opening_and_shown_as_a_time_range(world):
    openings.update(id=world.opening.id, duration_minutes=180)
    data.decide(world.org0.uid, world.match.id, True)
    [s] = shifts_of(world.match)
    assert s.duration_minutes == 180
    assert "Thu Oct 22, 9:00 AM to 12:00 PM" in world.org0.get("/org/shifts").text
    assert "Thu Oct 22, 9:00 AM to 12:00 PM" in world.a.get("/history").text
    # a coordinator adding a shift without choosing one gets the opening's length
    assert (
        data.add_shift(
            world.org0.uid, world.match.id, "2026-10-29T09:00"
        ).duration_minutes
        == 180
    )
    # or picks another length; a forged one is refused
    assert (
        data.add_shift(
            world.org0.uid, world.match.id, "2026-10-30T09:00", 90
        ).duration_minutes
        == 90
    )
    with pytest.raises(ValueError):
        data.add_shift(world.org0.uid, world.match.id, "2026-10-31T09:00", 45)


def test_shift_without_a_length_shows_only_its_start(world):
    openings.update(id=world.opening.id, duration_minutes=None)  # made before lengths
    data.decide(world.org0.uid, world.match.id, True)
    [s] = shifts_of(world.match)
    assert s.duration_minutes is None
    page = world.org0.get("/org/shifts").text
    assert "Thu Oct 22, 9:00 AM" in page
    assert "9:00 AM to" not in page
    # the calendar file still gives it two hours
    ics = world.a.get(f"/shifts/{s.id}.ics").text
    assert "DTEND;TZID=America/Los_Angeles:20261022T110000" in ics


def _started(accepted, clock, minutes=180):
    """The accepted match's one shift, given a length and already started."""
    [s] = shifts_of(accepted.match)
    shifts.update(id=s.id, duration_minutes=minutes)
    clock.at = datetime.fromisoformat(s.starts_at).replace(tzinfo=LA) + timedelta(
        hours=4
    )
    return s


def _send(client, shift, minutes):
    r = client.post(
        f"/shifts/{shift.id}/hours", data={"minutes": minutes}, follow_redirects=False
    )
    assert r.status_code == 303
    return r.headers["location"].split("notice=")[1]


def test_sent_hours_count_only_once_the_nonprofit_confirms_them(accepted, clock):
    s = _started(accepted, clock)
    org_id, uid = accepted.opening.org_id, accepted.a.uid
    orgs.update(id=org_id, confirms_hours=True)
    page = accepted.a.get("/me/hours").text
    assert "Hours to send" in page and 'value="180" selected' in page
    assert _send(accepted.a, s, "240") == "sent"
    assert _send(accepted.a, s, "150") == "sent"  # changed before it is marked
    for path in ("/me/hours", "/history"):
        assert "Sent: 2.5 hours, waiting for" in accepted.a.get(path).text
    # they reach no total and no certificate
    assert data.my_hours(uid) == {"months": [], "unconfirmed": []}
    assert data.certificate_options(uid) == []
    with pytest.raises(LookupError):
        data.issue_certificate(uid, org_id, "all", "Lee")
    box = accepted.org0.get("/org/shifts").text
    assert "sent 2.5 hours" in box and "Confirm 2.5 hours" in box and "No-show" in box
    accepted.org0.post(
        f"/org/shifts/{s.id}/mark", data={"result": "attended", "minutes": "120"}
    )
    # what the coordinator confirmed stands, and it can't be sent again
    assert data.my_hours(uid)["months"][0]["minutes"] == 120
    assert _send(accepted.a, s, "240") == "unsent"
    assert shifts[s.id].confirmed_minutes == 120
    assert "Send my hours" not in accepted.a.get("/me/hours").text


def test_hours_are_sent_only_for_an_ended_shift_where_hours_are_confirmed(
    accepted, clock
):
    s = _started(accepted, clock, minutes=300)  # 4 hours in: not over yet
    orgs.update(id=accepted.opening.org_id, confirms_hours=True)
    assert "Hours to send" not in accepted.a.get("/me/hours").text
    assert _send(accepted.a, s, "180") == "unsent"
    shifts.update(id=s.id, duration_minutes=180)
    assert _send(accepted.a, s, "720") == "toomany"
    assert _send(accepted.a, s, "45") == "unsent"  # not a choice
    orgs.update(id=accepted.opening.org_id, confirms_hours=False)
    assert _send(accepted.a, s, "180") == "unsent"
    assert shifts[s.id].claimed_minutes is None


def test_confirmed_hours_one_tap_stores_the_shifts_length(accepted, clock):
    s = _started(accepted, clock)
    page = accepted.org0.get("/org/shifts").text
    assert 'name="minutes"' in page and 'value="180" selected' in page
    r = accepted.org0.post(
        f"/org/shifts/{s.id}/mark",
        data={"result": "attended", "minutes": "180"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and shifts[s.id].confirmed_minutes == 180
    assert "3 hours confirmed" in accepted.org0.get("/org/shifts").text
    assert "3 hours confirmed" in accepted.a.get("/history").text
    # chosen hours replace the length; no hours at all falls back to it
    other = data.add_shift(accepted.org0.uid, accepted.match.id, clock.local(days=1))
    shifts.update(id=other.id, starts_at="2026-10-15T01:00", duration_minutes=180)
    assert data.complete_shift(accepted.org0.uid, other.id, True, "150")
    assert shifts[other.id].confirmed_minutes == 150
    third = data.add_shift(accepted.org0.uid, accepted.match.id, clock.local(days=3))
    shifts.update(id=third.id, starts_at="2026-10-13T01:00", duration_minutes=180)
    assert (
        data.complete_shift(accepted.org0.uid, third.id, True).confirmed_minutes == 180
    )
    # an old shift with no length: the page asks for its hours rather than store none
    old = data.add_shift(accepted.org0.uid, accepted.match.id, clock.local(days=2))
    shifts.update(id=old.id, starts_at="2026-10-14T01:00", duration_minutes=None)
    r = accepted.org0.post(
        f"/org/shifts/{old.id}/mark",
        data={"result": "attended", "minutes": ""},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/org/shifts?notice=hours"
    assert shifts[old.id].status == "scheduled"


def test_confirmed_hours_no_show_stores_none_and_forged_hours_are_refused(
    accepted, clock
):
    s = _started(accepted, clock)
    for bad in ("45", "abc", "9999"):
        r = accepted.org0.post(
            f"/org/shifts/{s.id}/mark",
            data={"result": "attended", "minutes": bad},
            follow_redirects=False,
        )
        assert r.status_code == 400 and shifts[s.id].status == "scheduled"
    with pytest.raises(ValueError, match="hours"):
        data.complete_shift(accepted.org0.uid, s.id, True, 45)
    # 4 hours into a 3-hour shift: up to 4 hours, not 5
    with pytest.raises(data.HoursRefused):
        data.complete_shift(accepted.org0.uid, s.id, True, "300")
    assert shifts[s.id].status == "scheduled"
    r = accepted.org0.post(
        f"/org/shifts/{s.id}/mark",
        data={"result": "no_show", "minutes": "180"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and shifts[s.id].status == "no_show"
    assert shifts[s.id].confirmed_minutes is None


def test_confirmed_hours_changing_them_uses_up_the_one_correction(accepted, clock):
    s = _started(accepted, clock)
    uid = accepted.org0.uid
    data.complete_shift(uid, s.id, True, "180")
    assert "Update hours" in accepted.org0.get("/org/shifts").text
    assert data.complete_shift(uid, s.id, True, "180").corrected_at is None
    clock.advance(days=2)
    fixed = data.complete_shift(uid, s.id, True, "150")
    assert (fixed.confirmed_minutes, fixed.corrected_by) == (150, uid)
    assert fixed.corrected_at
    with pytest.raises(ValueError, match="corrected"):
        data.complete_shift(uid, s.id, True, "120")
    assert shifts[s.id].confirmed_minutes == 150


def test_the_dashboard_says_what_needs_the_coordinator(world, clock):
    """Two likes wait on the pantry opening, and one accepted shift has started unmarked."""
    data.swipe(world.b.uid, world.opening.id, True)
    where = {  # near everyone, so the deck shows both
        "causes": world.opening.causes,
        "lat": world.opening.lat,
        "lon": world.opening.lon,
        "neighborhood": world.opening.neighborhood,
    }
    early = make_opening("Early start", starts_at=clock.local(days=1), **where)
    make_opening("Later start", starts_at=clock.local(days=30), **where)  # no likes
    cleo = volunteer("Cleo")
    data.decide(world.org0.uid, data.swipe(cleo.uid, early.id, True).id, True)
    clock.advance(days=2)  # the early shift began, nobody marked it
    html = world.org0.get("/org").text
    assert re.search(r'href="/org/inbox"[^>]*>\s*2 volunteers waiting', html)
    assert re.search(r'href="/org/shifts"[^>]*>\s*1 shift to mark', html)
    nav = re.search(r'<nav[^>]*aria-label="Nonprofit".*?</nav>', html, re.DOTALL)[0]
    assert re.search(r"Shifts\s*<span[^>]*>1<span[^>]*>\s*to mark", nav)
    # the opening with waiting volunteers first, though the others start sooner or later
    assert html.index(PANTRY) < html.index("Early start") < html.index("Later start")


def test_a_page_left_open_never_undoes_a_mark(accepted, clock):
    [s] = shifts_of(accepted.match)
    clock.at = datetime.fromisoformat(s.starts_at).replace(tzinfo=LA) + timedelta(
        hours=2
    )
    clock.freeze()
    mark = lambda **f: accepted.org0.post(
        f"/org/shifts/{s.id}/mark", data=f, follow_redirects=False
    ).headers["location"]
    assert mark(result="attended", minutes="60") == "/org/shifts"
    assert mark(result="no_show").endswith("notice=marked")  # the other tab
    assert (shifts[s.id].status, shifts[s.id].corrected_at) == ("completed", None)
    page = accepted.org0.get("/org/shifts?notice=marked").text
    assert "already marked" in page and 'name="corrected"' in page
    assert mark(result="no_show", corrected="1") == "/org/shifts"
    assert shifts[s.id].status == "no_show"
