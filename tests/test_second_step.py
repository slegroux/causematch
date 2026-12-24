"""An admin's second step: a code from an authenticator app after the emailed link."""

import base64
import re
import time

import pytest
from conftest import (
    admin_client,
    org_sign_in,
    second_step_code,
    set_up_second_step,
    volunteer,
)
from starlette.testclient import TestClient

from app import auth, data, notify, totp
from app.db import admin_factors
from main import app

BOSS = "boss@example.org"
STEP = "/admin/second-step"


def link_only(email=BOSS):
    """A browser past the emailed link and no further."""
    c = TestClient(app)
    org_sign_in(c, email, lands="/admin")
    return c


def blocked(c):
    r = c.get("/admin/claims", follow_redirects=False)
    return (r.status_code, r.headers.get("location")) == (303, STEP)


def answer(c, code):
    return c.post(STEP, data={"code": code}, follow_redirects=False)


def used_code(secret):
    """The code just accepted, whichever one the authenticator shows by now."""
    return totp.code_at(secret, admin_factors()[0].last_step)


def test_codes_are_rfc_6238():
    # appendix B's SHA-1 vectors, cut to 6 digits
    secret = base64.b32encode(b"1234567890" * 2).decode()
    for at, code in ((59, "287082"), (1111111109, "081804"), (20000000000, "353130")):
        assert totp.code_at(secret, at // totp.STEP) == code
        assert totp.matching_step(secret, code, at + totp.STEP) == at // totp.STEP
        assert totp.matching_step(secret, code, at + 3 * totp.STEP) is None


def test_a_valid_link_alone_never_reaches_an_admin_page():
    admin_client()
    pat = volunteer("Pat")
    c = link_only()
    assert blocked(c)
    assert c.post("/admin/orgs/1/verify", follow_redirects=False).status_code == 303
    assert c.get(f"/photos/{'A' * 22}.jpg", follow_redirects=False).status_code == 403
    assert "Set up" not in c.get(STEP).text  # nor a second authenticator
    r = c.post(f"/admin/admins/{pat.uid}/reset", follow_redirects=False)
    assert r.headers["location"] == STEP and data.has_second_step(
        data.admin_by_email(BOSS)
    )


def test_each_code_works_once():
    boss = admin_client()
    used = used_code(boss.secret)
    c = link_only()
    for code in (used, "", "123", "ABCD-EFGH-IJKL-MNOP"):
        assert answer(c, code).status_code == 200 and blocked(c)
    assert answer(c, second_step_code(boss.secret, 1)).headers["location"] == "/admin"
    assert c.get("/admin/claims").status_code == 200

    # five tries by now: whoever has only the inbox can use those up, but neither a
    # recovery code nor a reset by another admin waits for them
    c = link_only()
    assert answer(c, second_step_code(boss.secret, 1)).status_code == 429
    assert answer(c, boss.recovery[0]).headers["location"] == "/admin"
    c.post(f"/admin/admins/{data.admin_by_email(BOSS)}/reset")
    set_up_second_step(link_only())


def test_a_double_tap_on_turn_it_on_still_shows_codes_that_work():
    data.add_admin(BOSS, "Boss Person")
    c = link_only()
    c.get(STEP)
    before = dict(c.cookies)
    secret, lost = set_up_second_step(c)
    again = TestClient(app, cookies=before)
    r = answer(again, used_code(secret))
    codes = re.findall(r"<code>([A-Z2-7-]{19})</code>", r.text)
    assert len(codes) == totp.RECOVERY_CODES and lost[0] not in codes
    assert answer(link_only(), codes[0]).status_code == 303


def test_a_recovery_code_works_once_and_is_stored_hashed():
    boss = admin_client()
    assert len(set(boss.recovery)) == totp.RECOVERY_CODES
    assert boss.recovery[0].replace("-", "") not in admin_factors()[0].recovery_json
    assert answer(link_only(), boss.recovery[0].lower()).status_code == 303
    c = link_only()
    assert answer(c, boss.recovery[0]).status_code == 200 and blocked(c)
    assert answer(c, boss.recovery[1]).status_code == 303


def test_a_secret_seen_in_another_browser_is_not_the_one_kept():
    data.add_admin(BOSS, "Boss Person")
    thief, boss = link_only(), link_only()
    thief.get(STEP)
    secret, _ = set_up_second_step(boss)
    assert admin_factors()[0].secret == secret
    page = thief.get(STEP).text
    assert "Enter your code" in page and secret not in page.replace(" ", "")


def test_another_admin_resets_a_lost_one_and_both_changes_are_emailed():
    boss, other = admin_client(), admin_client("katie@example.org")
    uid = data.admin_by_email(BOSS)
    assert BOSS in other.get("/admin/admins").text
    r = other.post(f"/admin/admins/{uid}/reset", follow_redirects=False)
    assert r.status_code == 303 and not data.has_second_step(uid)
    assert boss.get("/admin", follow_redirects=False).headers["location"] == (
        "/org/login"
    )
    assert "Set up your second step" in link_only().get(STEP).text
    for to in (BOSS, "katie@example.org"):  # all admins, not only whose it is
        got = [s for t, s, b in notify.get_emailer().sent if t == to and BOSS in b]
        assert "Admin second step reset on Causematch" in got


def test_the_step_must_follow_the_link_within_15_minutes(monkeypatch):
    data.add_admin(BOSS, "Boss Person")
    c = link_only()
    later = time.time() + auth.SECOND_STEP_TTL + 5
    monkeypatch.setattr(auth.time, "time", lambda: later)
    assert c.get(STEP, follow_redirects=False).headers["location"] == "/org/login"


@pytest.mark.parametrize("demo", ["1", ""])
def test_only_a_demo_skips_it(monkeypatch, demo):
    data.add_admin(BOSS, "Boss Person")
    c = link_only()
    monkeypatch.setenv("CAUSEMATCH_DEMO_MATCHES", demo)
    assert blocked(c) is not bool(demo)
