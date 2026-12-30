"""A coordinator claims their org: request, admin approval, magic link; coordinator claims org."""

import importlib.util
import io
import json
import re
import sys
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import (
    FIXTURES,
    ROOT,
    admin_client,
    coordinator_for,
    link_sign_in,
    org_sign_in,
    sign_in,
    uid_of,
    volunteer,
)
from starlette.testclient import TestClient

from app import data, notify, propublica, security
from app.db import claim_requests, org_members, orgs, profiles
from app.oauth import Claims
from main import app

EIN = "861620575"
FORM = {
    "ein": "86-1620575",
    "org_name": "Los Angeles Food Bank",
    "name": "Test Claimant",
    "email": "Claimant@FoodBank.example",
    "phone": "(310) 555-0123",
    "authorized": "1",
}
RECEIVED = "What happens next"


def imported(ein=EIN, name="Los Angeles Food Bank"):
    data.upsert_imported_org(
        ein, name, "Los Angeles", "90019", "K31", "food-insecurity", 34.05, -118.34
    )
    return orgs(where="ein = ?", where_args=[ein])[0]


def claim(client=None, **over):
    client = client or TestClient(app)
    return client.post("/org/claim", data={**FORM, **over}, follow_redirects=False)


@pytest.fixture
def admin():
    return admin_client()


def approve(admin, claim_id, **form):
    return admin.post(
        f"/admin/claims/{claim_id}/approve", data=form, follow_redirects=False
    )


def the_claim():
    return claim_requests()[0]


def test_the_claim_page_is_public_and_asks_for_the_right_things():
    assert 'href="/org/claim"' in TestClient(app).get("/org/login").text  # the way in
    r = TestClient(app).get("/org/claim")
    assert r.status_code == 200
    for name in ("ein", "org_name", "name", "email", "authorized"):
        assert f'name="{name}"' in r.text
    assert 'name="phone"' not in r.text  # no phone for now
    assert "authorized to represent this organization" in r.text


def test_claimed_org_reaches_the_dashboard_through_admin_approval(admin):
    org = imported()
    r = claim()
    assert r.status_code == 200 and RECEIVED in r.text
    c = the_claim()
    assert (c.status, c.email, c.ein, c.phone) == (  # FORM's phone is ignored
        "pending",
        "claimant@foodbank.example",
        EIN,
        "",
    )
    assert not org_members(
        where="org_id = ?", where_args=[org.id]
    )  # submitting grants nothing
    assert not orgs[org.id].verified_at
    assert not any(to == c.email for to, _, _ in notify.get_emailer().sent)

    page = admin.get("/admin/claims").text
    for shown in (
        "Test Claimant",
        "claimant@foodbank.example",
        "Los Angeles Food Bank",
        "Los Angeles · EIN 86-1620575",
    ):
        assert shown in page
    assert "Already claimed" not in page

    r = approve(admin, c.id)
    assert r.status_code == 303
    assert r.headers["location"] == "/admin/claims?done=approved"
    assert (
        "Approved. We emailed them where to sign in."
        in admin.get(r.headers["location"]).text
    )
    c = the_claim()
    assert (c.status, c.org_id, c.decided_by) == (
        "approved",
        org.id,
        data.admin_by_email("boss@example.org"),
    )
    assert orgs[org.id].verified_at
    (member,) = org_members(where="org_id = ?", where_args=[org.id])
    assert member.role == "owner"

    to, subject, body = notify.get_emailer().sent[-1]
    assert to == "claimant@foodbank.example" and "approved" in subject
    assert body.startswith(
        "You're approved to manage Los Angeles Food Bank on Causematch."
    )
    assert "Sign in here: https://causematch.test/org/login\n" in body
    assert "token=" not in body and "ignore" not in body  # nothing to expire or ignore
    claimant = TestClient(app)
    org_sign_in(
        claimant, "claimant@foodbank.example"
    )  # asks for a link, as the email says
    home = claimant.get("/org")
    assert home.status_code == 200 and "Los Angeles Food Bank" in home.text
    assert profiles[member.user_id].display_name == "Test Claimant"
    assert not profiles[member.user_id].contact_phone
    assert (
        the_claim().status == "approved"
        and "No pending" in admin.get("/admin/claims").text
    )


def test_approval_keeps_an_earlier_verification(admin):
    org = imported()
    orgs.update(id=org.id, verified_at="2026-01-01T00:00:00+00:00")
    claim()
    approve(admin, the_claim().id)
    assert orgs[org.id].verified_at == "2026-01-01T00:00:00+00:00"


def test_a_rejection_is_recorded_and_grants_nothing(admin):
    org = imported()
    claim()
    sent = len(notify.get_emailer().sent)
    r = admin.post(f"/admin/claims/{the_claim().id}/reject", follow_redirects=False)
    assert r.status_code == 303
    c = the_claim()
    assert c.status == "rejected" and c.decided_at and c.decided_by and not c.org_id
    assert not org_members(where="org_id = ?", where_args=[org.id])
    assert data.coordinator_by_email(c.email) is None
    assert not orgs[org.id].verified_at
    # one short, neutral notice: no reason, none of what they typed
    assert len(notify.get_emailer().sent) == sent + 1
    to, _, body = notify.get_emailer().sent[-1]
    assert to == c.email and "was not approved" in body
    assert "Los Angeles Food Bank" not in body and "Claimant" not in body
    # asking for a link as that address sends nothing
    TestClient(app).post("/org/login/send", data={"email": c.email})
    assert len(notify.get_emailer().sent) == sent + 1
    # a decided request cannot be approved afterwards
    approve(admin, c.id)
    assert the_claim().status == "rejected" and not data.coordinator_by_email(c.email)


def test_the_answer_does_not_reveal_which_eins_exist_or_are_claimed(admin):
    imported()
    owned = imported("530196605", "Some Claimed Org")
    data.add_coordinator("owner@example.org", owned.id, "owner", name="Olive Owner")
    answers = {
        "known": claim(email="x0@example.org"),
        "unknown": claim(ein="12-3456789", email="x1@example.org"),
        "claimed": claim(ein="53-0196605", email="x2@example.org"),
    }
    # but for the address each one typed, which the page repeats to them
    texts = {
        k: (r.status_code, re.sub(r"x\d@example\.org", "", r.text))
        for k, r in answers.items()
    }
    assert len({v for v in texts.values()}) == 1, "the three answers differ"
    assert RECEIVED in answers["known"].text
    assert "Olive" not in answers["claimed"].text
    assert claim_requests.count == 3  # all three are queued for an admin to look at


def test_a_repeated_pending_request_is_one_row():
    imported()
    first, second = claim(), claim()
    assert first.text == second.text and claim_requests.count == 1
    claim(email="other@example.org")
    assert claim_requests.count == 2


def test_an_org_with_an_owner_needs_the_admins_confirmation(admin):
    org = imported()
    data.add_coordinator("olive@example.org", org.id, "owner", name="Olive Owner")
    claim()
    cid = the_claim().id
    page = admin.get("/admin/claims").text
    assert "Already claimed by Olive Owner (owner)" in page
    r = approve(admin, cid)  # no confirmation
    assert r.status_code == 200 and "already claimed by Olive Owner (owner)" in r.text
    assert the_claim().status == "pending"
    assert len(org_members(where="org_id = ?", where_args=[org.id])) == 1
    assert not data.coordinator_by_email("claimant@foodbank.example")

    r = approve(admin, cid, confirm="1")
    assert r.status_code == 303 and the_claim().status == "approved"
    roles = {
        m.user_id: m.role for m in org_members(where="org_id = ?", where_args=[org.id])
    }
    assert sorted(roles.values()) == ["coordinator", "owner"]
    assert roles[data.coordinator_by_email("olive@example.org")] == "owner"


def test_a_deleted_owner_does_not_count_as_claiming(admin):
    org = imported()
    uid = data.add_coordinator("gone@example.org", org.id, "owner", name="Gone Owner")
    profiles.update(id=uid, deleted_at="2026-01-01T00:00:00+00:00")
    claim()
    assert "Already claimed" not in admin.get("/admin/claims").text
    assert approve(admin, the_claim().id).status_code == 303


def test_a_deactivated_org_cannot_be_claimed(admin):
    org = imported()
    orgs.update(id=org.id, deactivated_at="2026-01-01T00:00:00+00:00")
    claim()
    page = admin.get("/admin/claims").text
    assert "deactivated: it can't be approved" in page
    assert f"/admin/claims/{the_claim().id}/approve" not in page
    r = approve(admin, the_claim().id)
    assert r.status_code == 200 and "deactivated" in r.text and not org_members.count


def test_an_existing_coordinator_is_linked_not_duplicated(admin):
    imported()
    _, email = coordinator_for(0, "claimant@foodbank.example")
    before = profiles.count
    claim(name="A Different Name")
    approve(admin, the_claim().id)
    assert profiles.count == before
    uid = data.coordinator_by_email(email)
    assert profiles[uid].display_name == "Pat Doe, coordinator"
    assert len(org_members(where="user_id = ?", where_args=[uid])) == 2


def test_an_admins_address_cannot_be_claimed_into_a_coordinator(admin):
    imported()
    claim(email="boss@example.org")
    r = approve(admin, the_claim().id)
    assert r.status_code == 200 and "that address is an admin" in r.text
    assert the_claim().status == "pending" and not org_members.count


def test_a_failing_email_does_not_undo_the_approval(admin, monkeypatch):
    imported()
    claim()

    def boom(*a):
        raise RuntimeError("mail down")

    monkeypatch.setattr(notify, "send_claim_approved", boom)
    r = approve(admin, the_claim().id)
    assert r.status_code == 303 and the_claim().status == "approved"
    assert r.headers["location"] == "/admin/claims?done=approved-unsent"
    # the claimant can still ask for a link themselves
    monkeypatch.undo()
    TestClient(app).post("/org/login/send", data={"email": the_claim().email})
    assert notify.get_emailer().sent[-1][0] == "claimant@foodbank.example"


def test_deciding_twice_does_nothing_the_second_time(admin):
    imported()
    claim()
    cid = the_claim().id
    approve(admin, cid)
    sent = len(notify.get_emailer().sent)
    r = approve(admin, cid)
    assert r.status_code == 303 and len(notify.get_emailer().sent) == sent
    admin.post(f"/admin/claims/{cid}/reject")
    assert the_claim().status == "approved"


# --- who may decide -------------------------------------------------------------------------


def outsiders():
    vol = TestClient(app)
    sign_in(vol)
    profiles.update(id=uid_of(vol), onboarded_at="2026-01-01T00:00:00")
    _, email = coordinator_for(0)
    coord = TestClient(app)
    org_sign_in(coord, email)
    return {"volunteer": vol, "coordinator": coord, "signed out": TestClient(app)}


@pytest.mark.parametrize("who", ["volunteer", "coordinator", "signed out"])
def test_nobody_but_an_admin_reaches_the_claims(who):
    imported()
    claim()
    cid = the_claim().id
    caller = outsiders()[who]
    members = org_members.count
    sent = len(notify.get_emailer().sent)
    for method, path in (
        ("GET", "/admin/claims"),
        ("POST", f"/admin/claims/{cid}/approve"),
        ("POST", f"/admin/claims/{cid}/reject"),
    ):
        r = caller.request(
            method,
            path,
            data={"confirm": "1"} if method == "POST" else None,
            follow_redirects=False,
        )
        assert r.status_code == 403 or (
            r.status_code in (302, 303)
            and r.headers["location"] in ("/org", "/org/login", "/login")
        ), (who, path, r.status_code)
        assert "Claimant" not in r.text
    assert the_claim().status == "pending" and org_members.count == members
    assert len(notify.get_emailer().sent) == sent


def test_a_coordinator_cannot_add_themselves_to_another_org():
    # the claim page is the only way in and it needs an admin: a signed-in coordinator who
    # claims another org's EIN changes nothing until an admin approves
    other = imported("530196605", "Other Org")
    coord = outsiders()["coordinator"]
    claim(coord, ein="53-0196605", email="coord0@example.org")
    assert not org_members(where="org_id = ?", where_args=[other.id])
    assert the_claim().status == "pending"


# --- the form -----------------------------------------------------------------------------


def test_mass_assignment_of_status_or_ids_is_ignored():
    org = imported()
    r = claim(
        status="approved",
        org_id=str(org.id),
        id="999",
        decided_by="1",
        decided_at="2026-01-01",
        verified_at="2026-01-01",
        role="admin",
    )
    assert RECEIVED in r.text
    c = the_claim()
    assert (c.status, c.org_id, c.decided_by, c.decided_at) == (
        "pending",
        None,
        None,
        None,
    )
    assert c.id != 999
    assert not org_members.count and not orgs[org.id].verified_at


@pytest.mark.parametrize(
    "over,message",
    [
        ({"authorized": ""}, "authorized to represent"),
        ({"ein": "12345"}, "nine digits"),
        ({"ein": ""}, "nine digits"),
        ({"org_name": " "}, "organization's name"),
        ({"org_name": "x" * 201}, "organization's name"),
        ({"name": ""}, "Enter your name"),
        ({"name": "n" * 101}, "Enter your name"),
        ({"email": "not-an-email"}, "email address"),
        ({"email": "a@b.co" + "x" * 260}, "email address"),
    ],
)
def test_a_bad_form_asks_again_and_stores_nothing(over, message):
    r = claim(**over)
    assert r.status_code == 200 and message in r.text and RECEIVED not in r.text
    assert claim_requests.count == 0


def test_a_checkbox_with_another_value_is_not_consent():
    assert claim(authorized="on").status_code == 200 and claim_requests.count == 0


def test_non_text_form_parts_are_a_bad_request():
    r = TestClient(app).post(
        "/org/claim",
        files={"name": ("x.txt", b"x")},
        data={k: v for k, v in FORM.items() if k != "name"},
        follow_redirects=False,
    )
    assert r.status_code == 400 and claim_requests.count == 0


def test_the_phone_is_optional():
    claim(phone="")
    assert the_claim().phone == ""


def test_html_in_a_request_is_escaped_on_the_admin_page(admin):
    imported()
    claim(name="<script>alert(1)</script>", org_name="<img src=x onerror=1>")
    page = admin.get("/admin/claims").text
    assert "<script>alert(1)</script>" not in page and "<img src=x" not in page
    assert "&lt;script&gt;" in page


def test_no_inline_event_handlers_on_the_claim_pages(admin):
    imported()
    claim()
    for client, path in ((TestClient(app), "/org/claim"), (admin, "/admin/claims")):
        html = client.get(path).text
        assert not re.search(r"\son[a-z]+\s*=", html), path
        assert "javascript:" not in html, path


# --- who a claim confirms and lists -------------------------------------------------------


def test_an_org_run_by_coordinators_only_still_needs_the_confirmation(admin):
    """B1: scripts/add_coordinator.py defaults to the coordinator role."""
    org = imported()
    data.add_coordinator("rita@example.org", org.id, name="Rita Run")  # coordinator
    claim(email="mallory@example.org")
    cid = the_claim().id
    assert (
        "Already claimed by Rita Run (coordinator)" in admin.get("/admin/claims").text
    )
    r = approve(admin, cid)
    assert (
        r.status_code == 200 and "already claimed by Rita Run (coordinator)" in r.text
    )
    assert the_claim().status == "pending" and not data.coordinator_by_email(
        "mallory@example.org"
    )
    assert approve(admin, cid, confirm="1").status_code == 303
    roles = {
        profiles[m.user_id].email: m.role
        for m in org_members(where="org_id = ?", where_args=[org.id])
    }
    # nobody owned it, so the approved claimant is its owner; Rita is not demoted
    assert roles == {"rita@example.org": "coordinator", "mallory@example.org": "owner"}


def test_the_claim_row_lists_everyone_who_can_sign_in(admin):
    org = imported()
    data.add_coordinator("a@example.org", org.id, "owner", name="Ann Owner")
    data.add_coordinator("b@example.org", org.id, name="Bo Coord")
    gone = data.add_coordinator("c@example.org", org.id, name="Cy Gone")
    profiles.update(id=gone, deleted_at="2026-01-01T00:00:00+00:00")
    claim()
    page = admin.get("/admin/claims").text
    assert "Ann Owner (owner), Bo Coord (coordinator)" in page and "Cy Gone" not in page


def test_a_suspended_coordinators_address_is_refused(admin):
    imported()
    uid, email = coordinator_for(0, "sus@example.org")
    profiles.update(id=uid, suspended_at="2026-01-01T00:00:00+00:00")
    claim(email=email)
    r = approve(admin, the_claim().id)
    assert r.status_code == 200 and "suspended coordinator" in r.text
    assert the_claim().status == "pending"


# import the EIN a claim names


def serve_org(request):
    ein = request.url.path.rsplit("/", 1)[1].removesuffix(".json")
    if ein == EIN:
        return httpx.Response(200, json=ORG_FIXTURE)
    return httpx.Response(404, json={"error": "Organization not found"})


ORG_FIXTURE = json.loads((FIXTURES / "organization_861620575.json").read_text())


def propublica_says(monkeypatch, handler):
    monkeypatch.setattr(
        propublica,
        "make_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler), timeout=10),
    )


def test_approving_a_claim_for_an_org_not_yet_here_adds_it_in_one_step(
    admin, monkeypatch
):
    propublica_says(monkeypatch, serve_org)
    claim()
    cid = the_claim().id
    page = admin.get("/admin/claims").text
    assert "New to Causematch" in page and f"/admin/claims/{cid}/approve" in page
    r = approve(admin, cid)
    assert r.status_code == 303
    assert r.headers["location"] == "/admin/claims?done=approved"
    org = orgs(where="ein = ?", where_args=[EIN])[0]
    assert (org.name, org.zip, org.intro) == ("Los Angeles Food Bank", "90019", "cold")
    assert org.verified_at
    assert (the_claim().status, the_claim().org_id) == ("approved", org.id)
    (member,) = org_members(where="org_id = ?", where_args=[org.id])
    assert member.role == "owner"
    assert profiles[member.user_id].email == "claimant@foodbank.example"
    assert notify.get_emailer().sent[-1][0] == "claimant@foodbank.example"


@pytest.mark.parametrize(
    "handler,message",
    [
        (lambda r: httpx.Response(500), "Tap Approve again in a minute"),
        (lambda r: httpx.Response(429), "Tap Approve again in a minute"),
        (lambda r: httpx.Response(404, json={}), "no nonprofit with that EIN. Decline it"),
        (lambda r: httpx.Response(200, json={"organization": {"name": "X", "zipcode": "94103", "ntee_code": "K31"}}), "not a Los Angeles County ZIP. Decline it"),
    ],
)  # fmt: skip
def test_an_approval_that_cannot_add_the_org_says_why_and_changes_nothing(
    admin, monkeypatch, handler, message
):
    propublica_says(monkeypatch, handler)
    claim()
    cid = the_claim().id
    before = orgs.count
    r = approve(admin, cid)
    text = r.text.replace("&#x27;", "'")
    assert r.status_code == 200 and message in text
    assert ("Approve again" in text) == ("in a minute" in message)
    assert orgs.count == before and the_claim().status == "pending"
    assert not org_members.count
    if "in a minute" in message:  # ProPublica answers again: the same tap now works
        propublica_says(monkeypatch, serve_org)
        assert approve(admin, cid).status_code == 303
        assert the_claim().status == "approved"


def unmapped(ntee="P80", zipcode="90019"):
    org = {"name": "Los Angeles Food Bank", "zipcode": zipcode, "ntee_code": ntee}
    return lambda r: httpx.Response(200, json={"organization": org})


def test_an_ntee_code_with_no_cause_lets_the_admin_choose_one(admin, monkeypatch):
    propublica_says(monkeypatch, unmapped())
    claim()
    cid = the_claim().id
    r = approve(admin, cid)
    assert r.status_code == 200 and "the code P80" in r.text
    assert 'name="cause"' in r.text and "Animal shelters" in r.text
    assert (
        not orgs(where="ein = ?", where_args=[EIN]) and the_claim().status == "pending"
    )
    r = approve(admin, cid, cause="animal-shelters")
    assert r.status_code == 303
    org = orgs(where="ein = ?", where_args=[EIN])[0]
    assert json.loads(org.causes) == ["animal-shelters"] and org.verified_at
    assert the_claim().status == "approved"


def test_a_choice_that_is_not_ours_to_make_changes_nothing(admin, monkeypatch):
    claim()
    cid = the_claim().id
    before = orgs.count
    propublica_says(monkeypatch, unmapped())
    r = approve(admin, cid, cause="made-up")
    assert r.status_code == 200 and "isn't one of our causes" in r.text.replace(
        "&#x27;", "'"
    )
    assert 'name="cause"' in r.text and orgs.count == before
    propublica_says(monkeypatch, unmapped(zipcode="94103"))  # outside the county
    r = approve(admin, cid, cause="animal-shelters")
    assert r.status_code == 200 and "not a Los Angeles County ZIP" in r.text
    assert 'name="cause"' not in r.text and orgs.count == before
    assert the_claim().status == "pending"
    propublica_says(monkeypatch, serve_org)  # K31 maps to food: the choice is ignored
    assert approve(admin, cid, cause="animal-shelters").status_code == 303
    org = orgs(where="ein = ?", where_args=[EIN])[0]
    assert json.loads(org.causes) == ["food-insecurity"]
    assert orgs.count == before + 1


def test_a_typed_name_unlike_the_irs_name_needs_a_second_look(admin, monkeypatch):
    """Someone could type a harmless name beside a real nonprofit's EIN."""
    propublica_says(monkeypatch, serve_org)
    claim(org_name="Friendly Neighborhood Club")
    cid = the_claim().id
    r = approve(admin, cid)
    text = r.text.replace("&#x27;", "'")
    assert r.status_code == 200
    assert "IRS records name this EIN 'Los Angeles Food Bank, Los Angeles'" in text
    assert "They typed: Friendly Neighborhood Club" in text
    assert the_claim().status == "pending" and not org_members.count
    org = orgs(where="ein = ?", where_args=[EIN])[0]  # imported, not yet verified
    assert not org.verified_at

    def boom(request):
        raise AssertionError("no second import expected")

    propublica_says(monkeypatch, boom)
    assert (
        'name="name_checked"' in text
        and "Yes, approve for Los Angeles Food Bank" in text
    )
    r = approve(admin, cid)  # a double tap, or a stale tab: no box ticked
    assert r.status_code == 200 and "IRS records name this EIN" in r.text
    assert the_claim().status == "pending" and not org_members.count
    assert approve(admin, cid, name_checked="1").status_code == 303  # the admin looked
    assert the_claim().status == "approved" and orgs[org.id].verified_at


def test_a_name_with_no_letters_never_matches(admin):
    imported(name="...")
    claim(org_name="---")
    r = approve(admin, the_claim().id)
    assert r.status_code == 200 and the_claim().status == "pending"


def test_a_name_that_differs_only_in_case_and_punctuation_is_the_same(
    admin, monkeypatch
):
    propublica_says(monkeypatch, serve_org)
    claim(org_name="  los angeles food-bank. ")
    assert approve(admin, the_claim().id).status_code == 303


def test_only_an_admin_can_approve_and_nothing_is_fetched(monkeypatch):
    def boom(request):
        raise AssertionError("no request expected")

    propublica_says(monkeypatch, boom)
    claim()
    for who, caller in outsiders().items():
        r = approve(caller, the_claim().id, confirm="1")
        assert r.status_code in (302, 303, 403), who
        assert not r.headers.get("location", "").startswith("/admin/claims")
    assert not orgs(where="ein = ?", where_args=[EIN])
    assert the_claim().status == "pending"


# find your organization by name (IRS records through ProPublica)

SEARCH_FIXTURE = json.loads((FIXTURES / "search_food_bank.json").read_text())


def serve_search(request):
    assert request.url.path.endswith("/search.json")
    return httpx.Response(200, json=SEARCH_FIXTURE)


def search(q="food bank", client=None):
    return (client or TestClient(app)).get("/org/claim/search", params={"q": q})


def test_the_name_search_never_says_whether_an_org_is_on_causematch(monkeypatch):
    asked = []
    propublica_says(monkeypatch, lambda r: asked.append(r.url) or serve_search(r))
    nowhere = search()  # no org on Causematch yet
    # 86-1620575 is on Causematch and claimed; 23-7111782 is in IRS records only
    owned = imported()
    data.add_coordinator("olive@example.org", owned.id, "owner", name="Olive Owner")
    claim()
    known = search()
    assert (known.status_code, known.text) == (nowhere.status_code, nowhere.text)
    results = {r["ein"]: r for r in known.json()["results"]}
    assert results["86-1620575"] == {
        "ein": "86-1620575",
        "name": "Los Angeles Food Bank",
        "city": "Los Angeles",
        "state": "CA",
        "outside_la": False,
    }
    assert results["23-7111782"].keys() == results["86-1620575"].keys()
    # Los Angeles County first; Yolo Food Bank (Woodland) is marked and comes after
    flags = [r["outside_la"] for r in known.json()["results"]]
    assert results["23-7111782"]["outside_la"] and flags == sorted(flags)
    assert not re.search(r"(?i)causematch|claim|olive|verified", known.text)
    params = asked[0].params
    assert (params["q"], params["state[id]"], params["c_code[id]"]) == (
        "food bank",
        "CA",
        "3",
    )
    assert "ntee[id]" not in params


def test_the_name_search_is_rate_limited_and_its_failure_leaves_the_ein(monkeypatch):
    asked = []
    propublica_says(monkeypatch, lambda r: asked.append(r) or serve_search(r))
    monkeypatch.setattr(
        security, "CLAIM_SEARCH_PER_IP", (("claim-search-ip", 2, 3600),)
    )
    monkeypatch.setattr(security, "PROPUBLICA", (("propublica", 2, 3600),))
    visitor = TestClient(app, client=("198.51.100.30", 1))
    assert search("fo", visitor).json() == {"results": []}  # too short: spends nothing
    assert [search(client=visitor).status_code for _ in range(3)] == [200, 200, 429]
    assert len(asked) == 2
    # the admins' ProPublica budget is not spent by the public
    assert security.allow((security.PROPUBLICA, "all"), record=False)
    propublica_says(monkeypatch, lambda r: httpx.Response(500))
    assert search().status_code == 503
    page = TestClient(app).get("/org/claim").text
    assert 'name="ein"' in page and 'src="/static/claim.js"' in page


def test_a_search_with_no_match_is_empty_not_a_failure(monkeypatch):
    propublica_says(monkeypatch, lambda r: httpx.Response(404))  # ProPublica's "none"
    r = search("zzzz no such nonprofit")
    assert (r.status_code, r.json()) == (200, {"results": []})


def test_another_sites_request_spends_nothing(monkeypatch):
    def boom(request):
        raise AssertionError("no request expected")

    propublica_says(monkeypatch, boom)
    monkeypatch.setattr(
        security, "CLAIM_SEARCH_PER_IP", (("claim-search-ip", 1, 3600),)
    )
    visitor = TestClient(app, client=("198.51.100.31", 1))
    for site in ("cross-site", "same-site", "none"):
        r = visitor.get(
            "/org/claim/search",
            params={"q": "food bank"},
            headers={"Sec-Fetch-Site": site},
        )
        assert (r.status_code, r.json()) == (403, {"results": []}), site
    propublica_says(monkeypatch, serve_search)
    ours = {"Sec-Fetch-Site": "same-origin"}
    r = visitor.get("/org/claim/search", params={"q": "food bank"}, headers=ours)
    assert r.status_code == 200 and r.json()["results"]  # the budget of 1 was intact


def test_a_picked_result_posts_a_valid_claim(monkeypatch):
    propublica_says(monkeypatch, serve_search)
    results = search("los angeles food bank").json()["results"]
    hit = next(h for h in results if h["name"] == "Los Angeles Food Bank")
    r = claim(ein=hit["ein"], org_name=hit["name"])
    assert r.status_code == 200 and RECEIVED in r.text
    c = the_claim()
    assert (c.ein, c.org_name, c.status) == (EIN, "Los Angeles Food Bank", "pending")


# how long a claim keeps its contact details


def decided(days_ago, status="approved"):
    when = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat(timespec="seconds")
    claim_requests.update(id=the_claim().id, status=status, decided_at=when)


def test_decided_claims_lose_their_contact_details_after_90_days():
    imported()
    claim()
    cid = the_claim().id
    assert data.scrub_decided_claims() == 0  # pending: kept
    decided(89)
    assert data.scrub_decided_claims() == 0 and claim_requests[cid].email
    decided(91, "rejected")
    assert data.scrub_decided_claims() == 1
    row = claim_requests[cid]
    assert (row.name, row.email, row.phone) == (None, None, None)
    assert (row.ein, row.status) == (
        EIN,
        "rejected",
    )  # the record of the decision stays
    assert data.scrub_decided_claims() == 0


def test_the_hourly_sweep_scrubs_old_claims(monkeypatch):
    monkeypatch.setenv("TASKS_TOKEN", "t")
    imported()
    claim()
    decided(120)
    r = TestClient(app).post("/tasks/reminders", headers={"Authorization": "Bearer t"})
    assert r.status_code == 200 and claim_requests()[0].email is None


def test_removing_a_coordinator_scrubs_their_claims(admin):
    imported()
    _, email = coordinator_for(0, "claimant@foodbank.example")
    claim()  # pending, from the same address
    data.remove_coordinator(email)
    row = the_claim()
    assert (row.name, row.email, row.phone) == (None, None, None)
    claim(email="other@example.org")
    assert claim_requests.count == 2 and any(
        c.email == "other@example.org" for c in claim_requests()
    )


def test_the_privacy_page_says_what_a_claim_keeps():
    text = TestClient(app).get("/privacy").text.replace("&#x27;", "'")
    assert "asks to manage a nonprofit" in text and "90 days" in text


# the data layer checks the caller itself


def test_the_data_layer_refuses_a_caller_who_is_not_an_admin():
    imported()
    claim()
    cid = the_claim().id
    coord_uid, _ = coordinator_for(0)
    vol = data.get_or_create_volunteer("+13105550177")
    members = org_members.count
    sent = len(notify.get_emailer().sent)
    for uid in (coord_uid, vol, 10**6):
        for fn, args in (
            (data.admin_claims, ()),
            (data.approve_claim, (cid, True)),
            (data.reject_claim, (cid,)),
            (data.claim_for_approval, (cid,)),
        ):
            with pytest.raises(PermissionError):
                fn(uid, *args)
    assert the_claim().status == "pending" and org_members.count == members
    assert len(notify.get_emailer().sent) == sent


@pytest.mark.parametrize(
    "name,kept",
    [
        ("Test Claimant", True),
        ("n" * 81, False),  # over the 80 a coordinator's name may hold
        ("Test\u202e Claimant", False),  # a bidi control
    ],
)
def test_an_older_claims_unfit_name_is_not_given_to_the_coordinator(admin, name, kept):
    """Claims from before names were checked: approve_claim creates the coordinator with
    no name when the stored one is unfit (the dashboard then asks for theirs)."""
    imported()
    claim()
    c = the_claim()
    claim_requests.update(id=c.id, name=name)  # as an older, unchecked claim held it
    assert approve(admin, c.id).status_code == 303
    p = data.get_profile(data.coordinator_by_email(c.email))
    assert (p.display_name or "") == (name if kept else "")


# --- an address a volunteer already signs in with ----------------------------------------

WARNING = "This person already volunteers on Causematch with this address."


def held(email="vol@example.org"):
    """A volunteer who signed up by emailed link with this address; their profile id."""
    return link_sign_in(TestClient(app), email)


def test_approving_a_volunteers_address_warns_and_needs_the_box(admin):
    imported()
    vol = held()
    claim(email="Vol@Example.org")
    cid = the_claim().id
    page = admin.get("/admin/claims").text
    assert WARNING in page and "only by signing in with Google or Apple" in page
    assert "Ask the nonprofit for a different address" in page
    assert 'name="volunteer_ok"' in page

    r = approve(admin, cid)  # no box: nothing changes, the warning is shown again
    assert r.status_code == 200 and WARNING in r.text
    assert "already volunteers with this address: read the warning" in r.text
    assert the_claim().status == "pending"
    assert not data.coordinator_by_email("vol@example.org")
    assert data.volunteer_link_kind("vol@example.org") == "sign-in"

    r = approve(admin, cid, volunteer_ok="1")
    assert r.status_code == 303 and the_claim().status == "approved"
    assert (
        data.coordinator_by_email("vol@example.org")
        and data.identity_owner(data.EMAIL_SIGN_IN, "vol@example.org") == vol
    )  # the volunteer account is still there, behind the staff link now
    assert data.volunteer_link_kind("vol@example.org") == "staff"


@pytest.mark.parametrize("email", ["fresh@example.org", "vol+org@example.org"])
def test_an_address_no_volunteer_signs_in_with_approves_without_a_warning(admin, email):
    """A +tag of a volunteer's address is another address: their own link stays theirs."""
    imported()
    held()
    claim(email=email)
    page = admin.get("/admin/claims").text
    assert WARNING not in page and 'name="volunteer_ok"' not in page
    assert approve(admin, the_claim().id).status_code == 303
    assert the_claim().status == "approved" and data.coordinator_by_email(email)
    assert data.volunteer_link_kind("vol@example.org") == "sign-in"


def test_the_claimant_never_learns_that_a_volunteer_holds_the_address():
    imported()
    held()
    sent = len(notify.get_emailer().sent)
    anon = TestClient(app)
    form = anon.get("/org/claim").text
    received = [
        claim(anon, ein=ein, email=email).text.replace(f" {email} ", "")
        for ein, email in (
            ("86-1620575", "vol@example.org"),
            ("95-1234567", "x@example.org"),
        )
    ]
    assert received[0] == received[1] and RECEIVED in received[0]
    for text in (form, *received):
        assert WARNING not in text and "Google or Apple" not in text
    assert len(notify.get_emailer().sent) == sent  # submitting tells nobody anything


def run_script(name, monkeypatch, *args):
    """scripts/<name>.py's main() in this process (the test database): (exit code, output)."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "argv", [f"{name}.py", *args])
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    try:
        module.main()
    except SystemExit as e:
        return (e.code if isinstance(e.code, int) else 1), str(e.code or "")
    return 0, out.getvalue()


@pytest.mark.parametrize(
    "name,extra,is_staff",
    [
        ("add_coordinator", ["--name", "Val Unteer"], data.coordinator_by_email),
        ("add_admin", ["--name", "Val Unteer"], data.admin_by_email),
    ],
)
def test_the_add_scripts_refuse_a_volunteers_address_without_force(
    monkeypatch, name, extra, is_staff
):
    held()
    args = ["--email", "vol@example.org", *extra]
    if name == "add_coordinator":
        args += ["--org-id", str(orgs()[0].id)]
    code, said = run_script(name, monkeypatch, *args)
    assert code == 1 and WARNING in said and "--force" in said
    assert not is_staff("vol@example.org")
    assert data.volunteer_link_kind("vol@example.org") == "sign-in"

    code, said = run_script(name, monkeypatch, *args, "--force")
    assert code == 0 and "vol@example.org is" in said
    assert is_staff("vol@example.org")
    assert data.volunteer_link_kind("vol@example.org") == "staff"


def google(email, hd=""):
    """A volunteer who signed up with Google, verified email `email`; returns `email`."""
    data.volunteer_for_identity(
        Claims("google", f"g-{email}", email, True, "Pat", "", "", hosted_domain=hd)
    )
    return email


def typed_in_me():
    """A volunteer who only typed the address in Me (profile.email, unverified)."""
    profiles.update(id=volunteer().uid, email="typed@example.org")
    return "typed@example.org"


def deleted():
    data.delete_account(held("gone@example.org"))
    return "gone@example.org"


@pytest.mark.parametrize(
    "make,warns",
    [
        (lambda: google("pat@gmail.com"), True),  # Google runs Gmail: a holder
        (lambda: google("pat@acme.example", hd="acme.example"), False),  # Workspace
        (lambda: google("pat@example.org"), False),  # Google doesn't run the mailbox
        (typed_in_me, False),
        (deleted, False),
    ],
)
def test_only_a_live_volunteers_proven_address_warns(admin, make, warns):
    imported()
    email = make()
    claim(email=email)
    cid = the_claim().id
    assert (WARNING in admin.get("/admin/claims").text) is warns
    assert approve(admin, cid).status_code == (200 if warns else 303)
    assert (the_claim().status == "pending") is warns


@pytest.mark.parametrize(
    "theirs,email",
    [
        ("vol@example.org", "vol@example.org"),
        ("vol@example.org", "vol+org@example.org"),
        ("vol@gmail.com", "v.o.l@gmail.com"),
    ],
)
def test_a_suspended_volunteers_mailbox_is_refused_even_when_confirmed(
    admin, monkeypatch, theirs, email
):
    """A +tag or dotted form counts (forms.abuse_key): suspension is by mailbox."""
    imported()
    profiles.update(id=held(theirs), suspended_at=datetime.now(UTC).isoformat())
    assert data.volunteer_holds_address(theirs)  # a suspended volunteer still holds it
    claim(email=email)
    cid = the_claim().id
    page = admin.get("/admin/claims").text
    assert "belongs to a suspended volunteer" in page
    assert f"/admin/claims/{cid}/approve" not in page  # only Decline
    r = approve(admin, cid, volunteer_ok="1", confirm="1", name_checked="1")
    assert r.status_code == 200 and "suspended volunteer" in r.text
    assert the_claim().status == "pending" and not data.coordinator_by_email(email)
    for name, extra in (
        ("add_coordinator", ["--org-id", str(orgs()[0].id)]),
        ("add_admin", []),
    ):
        code, said = run_script(
            name, monkeypatch, "--email", email, "--name", "Val", *extra, "--force"
        )
        assert code == 1 and "suspended volunteer" in said, name
    assert not data.staff_by_email(email)[0]


def test_an_address_that_already_gets_staff_links_needs_no_box(admin):
    """Nothing changes for that volunteer: their address is a coordinator's already."""
    imported()
    held()
    data.add_coordinator("vol@example.org", orgs()[0].id, allow_volunteer=True)
    claim(email="vol@example.org")
    assert WARNING not in admin.get("/admin/claims").text
    assert approve(admin, the_claim().id).status_code == 303


def test_a_coordinator_on_a_tag_of_the_address_still_leaves_the_warning(admin):
    """Only the exact address getting staff links skips it: a coordinator on a +tag of
    the volunteer's address doesn't make the volunteer's own links staff ones."""
    imported()
    held()
    data.add_coordinator("vol+org@example.org", orgs()[0].id)
    claim(email="vol@example.org")
    assert WARNING in admin.get("/admin/claims").text
    r = approve(admin, the_claim().id)
    assert r.status_code == 200 and WARNING in r.text
    assert the_claim().status == "pending"
