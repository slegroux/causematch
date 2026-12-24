"""Share on the Hours page: the browser's share sheet gets the text; without one, Copy."""

import re

import pytest
from conftest import coordinator, volunteer

from app import data
from app.db import openings, orgs, shifts

pytestmark = pytest.mark.e2e

STUB = {
    "sheet": "navigator.share = d => { window.got = d.text; return Promise.resolve(); }",
    "copy": "delete Navigator.prototype.share; Object.defineProperty(navigator, "
    "'clipboard', {value: {writeText: t => { window.got = t; return Promise.resolve(); }}})",
}


@pytest.mark.parametrize("way, label", [("sheet", "Share"), ("copy", "Copy to share")])
def test_share_hands_over_the_text(request, way, label):
    v, org = volunteer("Zelda"), coordinator(0)
    o = openings(where="org_id = ?", where_args=[orgs()[0].id])[0]
    m = data.swipe(v.uid, o.id, True)
    data.decide(org.uid, m.id, True)
    shifts.insert(
        match_id=m.id, starts_at="2026-10-03T09:00", status="completed", kind="added",
        created_by=org.uid, confirmed_minutes=180, marked_by=org.uid,
        marked_at="2026-10-30T10:00:00",
    )  # fmt: skip
    url = request.getfixturevalue("live_url")
    page = request.getfixturevalue("phone")
    page.context.add_cookies(
        [{"name": k, "value": x, "url": url} for k, x in v.cookies.items()]
    )
    page.add_init_script(STUB[way])
    page.goto("/me/hours")
    page.get_by_role("button", name=label, exact=True).click()
    assert re.match(r"I volunteered 3 hours with .+from=share$", page.evaluate("got"))
    if way == "copy":
        page.get_by_role("button", name="Copied").wait_for()
