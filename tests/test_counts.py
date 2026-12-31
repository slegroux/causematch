"""Anonymous daily counts (app/counts.py): what is counted, and that nothing else is kept."""

from datetime import date

import pytest
from conftest import FORM, admin_client

from app import counts, data
from app.db import daily_counts, db


def totals():
    counts.flush()
    return {r.name: r.n for r in daily_counts()}


def test_views_searches_and_sign_ups_are_counted_with_nothing_about_who(anon):
    ua = {"User-Agent": "Mozilla/5.0 (iPhone) Safari"}
    anon.get("/welcome", headers=ua)
    anon.get("/welcome", headers=ua)
    anon.post("/openings", data={"zip": "90066"}, headers=ua)
    anon.post("/openings", data={"zip": "10001"}, headers=ua)  # not LA: not a search
    t = totals()
    assert (t[counts.FRONT_PAGE], t[counts.ZIP_SEARCH]) == (2, 1)
    # a day, one of our own names and a number: no room for a ZIP code, address or browser
    columns = [
        r["name"] for r in db.q("SELECT name FROM pragma_table_info('daily_count')")
    ]
    assert columns == ["day", "name", "n"]
    for r in daily_counts():
        assert date.fromisoformat(r.day) and r.name in counts.NAMES
        assert isinstance(r.n, int)
    with pytest.raises(ValueError):
        counts.add("90066")


def test_a_sign_up_counts_once_and_a_refused_one_does_not(new_user):
    new_user.post("/onboarding", data={**FORM, "consent": ""})
    assert counts.SIGN_UP not in totals()
    new_user.post("/onboarding", data=FORM)
    new_user.post("/onboarding", data=FORM)  # already signed up
    assert totals()[counts.SIGN_UP] == 1


def test_a_double_tap_on_sign_up_counts_once(new_user, monkeypatch):
    """The second tap passes the page's own check before the first one is saved."""
    real = data.save_onboarding

    def twice(*a, **kw):
        assert real(*a, **kw) is True  # the other tap got in first
        return real(*a, **kw)

    monkeypatch.setattr(data, "save_onboarding", twice)
    new_user.post("/onboarding", data=FORM)
    assert counts.SIGN_UP not in totals()  # the tap that came second adds nothing


def test_programs_errors_parts_and_admin_pages_are_not_counted(anon):
    for ua in ("GoogleStackdriverMonitoring-UptimeChecks", "Googlebot/2.1", ""):
        anon.get("/welcome", headers={"User-Agent": ua})
    assert not counts.BOT.search("Mozilla/5.0 (Android 10; CUBOT X30) Chrome/120")
    person = {"User-Agent": "Mozilla/5.0"}
    anon.get("/no-such-page", headers=person)
    anon.get("/static/theme.css", headers=person)
    anon.get("/login", headers={**person, "HX-Request": "true"})
    admin_client().get("/admin", headers=person)
    before = totals()
    anon.get("/login", headers=person)
    after = totals()
    pages = lambda t: sum(
        t.get(k, 0) for k in (counts.QUICK, counts.SLOW, counts.VERY_SLOW)
    )
    assert pages(after) == pages(before) + 1
    assert counts.FRONT_PAGE not in after


def test_a_database_that_refuses_keeps_the_counts_and_the_page(anon, monkeypatch):
    real = data.add_daily_counts

    def refuse(_):
        raise OSError

    monkeypatch.setattr(data, "add_daily_counts", refuse)
    monkeypatch.setattr(counts, "FLUSH_S", 0)
    assert (
        anon.get("/welcome", headers={"User-Agent": "Mozilla/5.0"}).status_code == 200
    )
    assert not list(daily_counts())
    monkeypatch.setattr(data, "add_daily_counts", real)
    assert totals()[counts.FRONT_PAGE] == 1


def test_the_admin_page_adds_up_the_periods(monkeypatch):
    today = date(2026, 12, 30)
    rows = [("2026-12-30", "front_page", 5), ("2026-12-24", "front_page", 2),
            ("2026-12-23", "front_page", 40), ("2026-12-01", "sign_up", 3),
            ("2026-11-30", "sign_up", 9)]  # fmt: skip
    week, before, month = [c for _, c in counts.summary(rows, today)]
    assert (week["front_page"], before["front_page"], month["front_page"]) == (
        7,
        40,
        47,
    )
    assert (week["sign_up"], month["sign_up"]) == (0, 3)
    data.add_daily_counts({("2026-12-30", "front_page"): 1234})
    page = admin_client().get("/admin/metrics").text
    assert (
        "Visits, sign-ups and speed" in page
        and "Counted since December 30, 2026" in page
    )
