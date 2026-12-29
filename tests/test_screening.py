"""An opening that needs the nonprofit's own screening holds the first shift until a
coordinator confirms it (data.decide, data.confirm_screening)."""

from html import unescape

import pytest
from conftest import PANTRY, coordinator, coordinator_for, uid_of, volunteer
from test_match import opening

from app import data, notify
from app.db import matches, messages, openings, screenings, shifts


def screened_opening(slots=1):
    o = opening(PANTRY)
    openings.update(
        id=o.id,
        slots=slots,
        starts_at="2030-01-05T09:00",
        screening_required=True,
        screening_kind="live_scan",
    )
    return o.id


def system_lines(match_id):
    return [
        m.body
        for m in messages(where="match_id = ?", where_args=[match_id], order_by="id")
        if m.sender_id == data.SYSTEM_SENDER
    ]


def test_an_accept_holds_the_first_shift_and_keeps_a_spot_without_filling_it():
    oid = screened_opening(slots=2)
    v1, v2, v3 = volunteer(), volunteer(), volunteer()
    coord, _ = coordinator_for(0)
    m1, m2, m3 = (data.swipe(v.uid, oid, True) for v in (v1, v2, v3))
    data.decide(coord, m1.id, True)
    data.decide(coord, m2.id, True)
    for m in (m1, m2):
        assert (matches[m.id].status, matches[m.id].screening_status) == (
            "accepted",
            "pending",
        )
    assert not shifts(where="match_id IN (?, ?)", where_args=[m1.id, m2.id])
    assert openings[oid].status == "open"  # held, so nothing filled
    assert system_lines(m1.id) == [
        (
            f"{data.org_name_of(oid)} needs to confirm your screening "
            "(Live Scan fingerprinting) before your first shift."
        )
    ]
    # each held volunteer keeps a spot: no third accept, no fewer spots than holds
    with pytest.raises(ValueError, match="screening pending"):
        data.decide(coord, m3.id, True)
    with pytest.raises(ValueError):
        data.update_opening(coord, oid, slots=1)
    with pytest.raises(ValueError):
        data.add_shift(coord, m1.id, "2030-01-12T09:00")


def test_confirming_books_the_shift_records_the_screening_and_fills_the_spot():
    oid = screened_opening(slots=2)
    v1, v2 = volunteer(), volunteer()
    coord, _ = coordinator_for(0)
    other, _ = coordinator_for(1)
    m1, m2 = data.swipe(v1.uid, oid, True), data.swipe(v2.uid, oid, True)
    data.decide(coord, m1.id, True)
    data.decide(coord, m2.id, True)
    with pytest.raises(PermissionError):
        data.confirm_screening(other, m1.id)
    assert data.opening_counts(coord)[oid]["accepted"] == 0
    data.confirm_screening(coord, m1.id)
    assert matches[m1.id].screening_status == "cleared"
    (sh,) = shifts(where="match_id = ?", where_args=[m1.id])
    assert (sh.starts_at, sh.status, sh.kind) == (
        "2030-01-05T09:00",
        "scheduled",
        "accept",
    )
    (row,) = screenings(where="volunteer_id = ?", where_args=[v1.uid])
    assert (row.org_id, row.kind, row.cleared_by) == (
        openings[oid].org_id,
        "live_scan",
        coord,
    )
    assert row.cleared_at
    assert system_lines(m1.id)[-1] == (
        "Screening confirmed: your shift on Sat Jan 5, 9:00 AM is booked."
    )
    assert data.opening_counts(coord)[oid]["accepted"] == 1
    with pytest.raises(ValueError):
        data.confirm_screening(coord, m1.id)  # already confirmed
    data.close_opening(coord, oid)  # releases the hold: nothing left to confirm
    with pytest.raises(ValueError, match="not waiting for screening"):
        data.confirm_screening(coord, m2.id)
    assert matches[m2.id].status == "withdrawn"


def test_one_confirmation_clears_every_hold_at_the_nonprofit_and_writes_one_row():
    first, second = openings[4], openings[6]  # the shelter's two openings
    for o in (first, second):
        openings.update(
            id=o.id,
            slots=2,
            starts_at="2030-01-05T09:00",
            screening_required=True,
            screening_kind="background_check",
        )
    vol = volunteer()
    coord, _ = coordinator_for(3)
    m1 = data.swipe(vol.uid, first.id, True)
    m2 = data.swipe(vol.uid, second.id, True)
    data.decide(coord, m1.id, True)
    data.decide(coord, m2.id, True)  # no clearance yet: both hold
    assert (
        "needs to confirm your screening (background check)" in system_lines(m2.id)[0]
    )
    data.confirm_screening(coord, m1.id)
    for m in (m1, m2):
        assert matches[m.id].screening_status == "cleared"
        assert shifts(where="match_id = ?", where_args=[m.id])
        assert system_lines(m.id)[-1].startswith("Screening confirmed: your shift on")
    assert screenings.count_where("volunteer_id = ?", [vol.uid]) == 1
    assert len(data.my_screenings(vol.uid)) == 1


def test_deleting_the_account_leaves_no_screening_and_ends_a_held_match():
    oid = screened_opening(slots=2)
    cleared, waiting = volunteer(), volunteer()
    coord, _ = coordinator_for(0)
    m1 = data.swipe(cleared.uid, oid, True)
    m2 = data.swipe(waiting.uid, oid, True)
    data.decide(coord, m1.id, True)
    data.decide(coord, m2.id, True)
    data.confirm_screening(coord, m1.id)
    assert screenings.count_where("volunteer_id = ?", [cleared.uid]) == 1
    data.delete_account(cleared.uid)
    data.delete_account(waiting.uid)
    ids = [cleared.uid, waiting.uid]
    assert screenings.count_where("volunteer_id IN (?, ?)", ids) == 0
    assert matches[m2.id].status == "withdrawn"
    # neither the match nor the chat keeps the hold or the clearance
    assert matches[m1.id].screening_status is matches[m2.id].screening_status is None
    assert system_lines(m1.id) == [data.PLACEHOLDER] * 2  # the hold, then the clearance
    assert system_lines(m2.id) == [data.PLACEHOLDER]


def test_the_volunteer_sees_the_wait_then_the_shift_and_the_org_confirms(user, coord):
    oid = screened_opening(slots=2)
    org = data.org_name_of(oid)
    user.post("/swipe", data={"opening_id": oid, "liked": "1"})
    mid = matches()[0].id
    coord.post(f"/org/matches/{mid}/decide", data={"decision": "accept"})
    assert any(
        "Your first shift waits for their screening." in str(t)
        for t in notify.get_sms().sent
    )
    html = unescape(user.get("/matches").text)
    assert f"Waiting for {org} to confirm your screening" in html
    assert "Sat Jan 5, 9:00 AM" not in html and ".ics" not in html
    assert "(not booked yet)" in user.get(f"/chat/{mid}").text
    inbox = coord.get("/org/inbox").text
    assert "Screening pending" in inbox and f"/org/matches/{mid}/screening" in inbox
    ask = unescape(coord.get(f"/org/matches/{mid}/screening").text)
    assert "cleared your screening (Live Scan fingerprinting)?" in ask
    assert "This books their shift on Sat Jan 5, 9:00 AM" in ask
    assert coordinator(1).post(f"/org/matches/{mid}/screening").status_code == 403
    notify.get_sms().sent.clear()
    r = coord.post(f"/org/matches/{mid}/screening", follow_redirects=False)
    assert r.headers["location"] == "/org/inbox?notice=screened"
    assert any(
        "You're booked" in str(t) and org in str(t) for t in notify.get_sms().sent
    )
    html = unescape(user.get("/matches").text)
    assert "confirm your screening" not in html
    (sh,) = shifts(where="match_id = ?", where_args=[mid])
    assert "Sat Jan 5, 9:00 AM" in html and f"/shifts/{sh.id}.ics" in html
    assert "Screening pending" not in coord.get("/org/inbox").text


def test_a_clearance_is_remembered_per_nonprofit_whatever_its_kind():
    first, second = openings[4], openings[6]  # the shelter's two openings
    assert first.org_id == second.org_id
    for o, kind in ((first, "live_scan"), (second, "training")):
        openings.update(
            id=o.id,
            slots=3,
            starts_at="2030-01-05T09:00",
            screening_required=True,
            screening_kind=kind,
        )
    vol, newcomer = volunteer(), volunteer()
    coord, _ = coordinator_for(3)
    m1 = data.swipe(vol.uid, first.id, True)
    data.decide(coord, m1.id, True)
    assert matches[m1.id].screening_status == "pending"
    data.confirm_screening(coord, m1.id)
    m2 = data.swipe(vol.uid, second.id, True)  # same nonprofit, another kind
    data.decide(coord, m2.id, True)
    assert matches[m2.id].screening_status is None
    assert shifts(where="match_id = ?", where_args=[m2.id])
    assert system_lines(m2.id) == []
    m3 = data.swipe(newcomer.uid, second.id, True)  # nobody cleared them: still held
    data.decide(coord, m3.id, True)
    assert matches[m3.id].screening_status == "pending"


def test_me_lists_the_clearance_and_the_privacy_page_has_a_screening_paragraph(
    user, coord
):
    page = unescape(user.get("/me/screenings").text)
    assert "No screenings yet." in page
    oid = screened_opening()
    user.post("/swipe", data={"opening_id": oid, "liked": "1"})
    mid = matches()[0].id
    coord.post(f"/org/matches/{mid}/decide", data={"decision": "accept"})
    coord.post(f"/org/matches/{mid}/screening")
    page = unescape(user.get("/me/screenings").text)
    assert f"{data.org_name_of(oid)}" in page and "Live Scan fingerprinting" in page
    assert "confirmed " in page and "It never sees documents or results." in page
    assert 'href="/me/screenings"' in user.get("/profile").text
    assert ">Screening<" in user.get("/privacy").text


def test_the_nonprofit_sees_who_waits_on_the_strip_the_card_shifts_and_chat(
    user, coord
):
    oid = screened_opening(slots=2)
    user.post("/swipe", data={"opening_id": oid, "liked": "1"})
    mid = matches()[0].id
    coord.post(f"/org/matches/{mid}/decide", data={"decision": "accept"})
    home = coord.get("/org").text
    assert home.count("1 waiting for screening") == 2  # the strip and the card
    assert "1 waiting for screening" in coord.get("/org/shifts").text
    assert f"/org/matches/{mid}/screening" in coord.get(f"/org/chat/{mid}").text
    coord.post(f"/org/matches/{mid}/screening")
    assert "waiting for screening" not in coord.get("/org").text
    assert f"/org/matches/{mid}/screening" not in coord.get(f"/org/chat/{mid}").text


def test_screening_cannot_be_turned_off_under_a_held_match(coord):
    oid = screened_opening(slots=2)
    vol = volunteer()
    cid, _ = coordinator_for(0)
    m = data.swipe(vol.uid, oid, True)
    data.decide(cid, m.id, True)
    form = unescape(coord.get(f"/org/openings/{oid}/edit").text)
    assert "1 volunteer is waiting for you to confirm their screening" in form
    with pytest.raises(ValueError, match="waiting for you to confirm their screening"):
        data.update_opening(cid, oid, screening_required=False, screening_kind=None)
    with pytest.raises(ValueError, match="turned off or changed"):  # nor the kind
        data.update_opening(
            cid, oid, screening_required=True, screening_kind="training"
        )
    assert (openings[oid].screening_required, openings[oid].screening_kind) == (
        True,
        "live_scan",
    )
    data.confirm_screening(cid, m.id)
    lines = len(system_lines(m.id))
    data.update_opening(cid, oid, screening_required=False, screening_kind=None)
    assert not openings[oid].screening_required
    assert len(system_lines(m.id)) == lines  # booked already: nothing changes for them


def test_held_rows_head_the_decided_column_newest_first_and_count_on_the_badge(coord):
    oid = screened_opening(slots=3)
    cid, _ = coordinator_for(0)
    booked, old, new = volunteer(), volunteer(), volunteer()
    m0, m1, m2 = (data.swipe(v.uid, oid, True) for v in (booked, old, new))
    for m in (m0, m1, m2):
        data.decide(cid, m.id, True)
    data.confirm_screening(cid, m0.id)
    # m1 was accepted last: it is the newest hold, though m2 was liked after it
    matches.update(id=m2.id, decided_at="2030-01-01T10:00:00+00:00")
    matches.update(id=m1.id, decided_at="2030-01-01T11:00:00+00:00")
    decided = [r["id"] for r in data.org_inbox(cid)["decided"]]
    assert decided[:3] == [m1.id, m2.id, m0.id]
    before = data.org_waiting(cid)
    data.confirm_screening(cid, m1.id)
    assert data.org_waiting(cid) == before - 1


def test_closing_releases_the_held_matches_and_a_held_full_opening_leaves_the_deck():
    oid = screened_opening(slots=3)
    cleared, held, later = volunteer(), volunteer(), volunteer()
    coord, _ = coordinator_for(0)
    m1 = data.swipe(cleared.uid, oid, True)
    m2 = data.swipe(held.uid, oid, True)
    data.decide(coord, m1.id, True)
    data.decide(coord, m2.id, True)
    data.confirm_screening(coord, m1.id)
    assert oid in [o.id for o, *_ in data._deck_openings(later.uid)]
    other = data.swipe(volunteer().uid, oid, True)
    data.decide(coord, other.id, True)  # the last spot, held
    assert openings[oid].status == "open"  # not filled, only kept
    assert oid not in [o.id for o, *_ in data._deck_openings(later.uid)]
    data.close_opening(coord, oid)
    assert matches[m2.id].status == "withdrawn"
    assert matches[other.id].status == "withdrawn"
    assert system_lines(m2.id)[-1] == (
        f"The opening closed before {data.org_name_of(oid)} confirmed your screening."
    )
    assert matches[m1.id].status == "accepted"  # cleared: closing leaves their shift


def test_only_a_held_volunteer_sees_how_to_do_the_screening(user):
    """The link and the instructions: not on the card or a waiting like, on Matches once
    accepted, and gone when the nonprofit confirms."""
    oid = screened_opening()
    url = "https://example.org/start"
    openings.update(id=oid, screening_url=url, screening_note="Bring <b>ID</b>")
    coord, _ = coordinator_for(0)
    m = data.swipe(uid_of(user), oid, True)
    assert url not in user.get(f"/deck?card={oid}").text
    assert url not in user.get("/matches").text
    data.decide(coord, m.id, True)
    page = user.get("/matches").text
    assert f'href="{url}"' in page and "Start on example.org" in page
    assert "Bring &lt;b&gt;ID" in page
    assert "How to do your screening" in user.get(f"/chat/{m.id}").text
    # it may be corrected while they wait
    data.update_opening(coord, oid, screening_url="https://example.org/new")
    assert "https://example.org/new" in user.get("/matches").text
    data.confirm_screening(coord, m.id)
    assert "https://example.org/new" not in user.get("/matches").text
