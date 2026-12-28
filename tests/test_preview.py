"""CAUSEMATCH_ENV=preview: a production deploy behind a password, with fake sign-in, the
demo's data and a banner. Production stays exactly as strict."""

import base64
import contextlib
import hashlib
import hmac
import html
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import (
    FORM,
    ROOT,
    add_number,
    adder,
    admin_client,
    coordinator_for,
    jpeg,
    sign_in,
    uid_of,
)
from PIL import Image
from starlette.testclient import TestClient
from test_auth import APP_COOKIE, resign
from test_chat import Chat, bubble, one_loop, refused, say  # noqa: F401  one_loop: fixture
from test_photos import key_of, upload

from app import data, demo_seed, notify, oauth, security
from app.auth import session_cookie, session_secret
from app.config import (
    DEMO_ADMIN,
    DEMO_COORDINATOR,
    DEMO_PHONE,
    certificate_key,
    contact_email,
    demo_banner,
    demo_matches,
    is_dev,
    is_preview,
    is_production,
    phone_hash_key,
    public_base_url,
    require_env,
    tasks_token,
)
from app.db import (
    Match,
    Profile,
    causes,
    certificates,
    claim_requests,
    db,
    identities,
    matches,
    messages,
    openings,
    orgs,
    places,
    profiles,
    shifts,
    swipes,
    urgent_calls,
)
from app.db import (
    now as db_now,
)
from app.ui import DEMO_NOTICE, PREVIEW_NOTICE
from main import app

PASSWORD = "p" * 20  # low entropy on purpose: the secret scan reads tests too
SECRET = "s" * 32
PREVIEW = {"CAUSEMATCH_ENV": "preview", "PREVIEW_PASSWORD": PASSWORD}
# what a running preview has on top: production's secrets
SECRETS = {
    "PHONE_HASH_KEY": SECRET,
    "CERTIFICATE_KEY": SECRET,
    "TASKS_TOKEN": SECRET,
    "SESSION_SECRET": SECRET,
}
CLOUD_RUN = {"K_SERVICE": "causematch-preview"}
PRODUCTION = (
    {"CAUSEMATCH_ENV": "production"},
    CLOUD_RUN,
    {**CLOUD_RUN, "CAUSEMATCH_ENV": "development"},
)


def basic(password=PASSWORD, user="preview"):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def access_cookie(password=PASSWORD, issued=None, secret=SECRET):
    """The cookie's value worked out here, not by the code under test."""
    issued = int(time.time()) if issued is None else issued
    digest = hashlib.sha256(password.encode()).hexdigest()
    msg = f"preview-access-v2|{digest}|{issued}".encode()
    return f"{issued}.{hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()}"


COOKIE = "__Host-cm_preview"
PRIVATE = "This is a private preview. Ask the Causematch team for the link."
DAYS_30 = 30 * 24 * 3600


def counted():
    """A wrong guess was counted against the test client's address."""
    return ("preview", "testclient") in security._buckets


@pytest.fixture
def preview(monkeypatch):
    """This process in a preview: the password, and the secrets production requires."""
    for k, v in {
        **PREVIEW,
        **SECRETS,
        "CONTACT_EMAIL": "hello@causematch.test",
    }.items():
        monkeypatch.setenv(k, v)


@pytest.fixture
def guest(preview):
    """A browser in the preview that has typed the password."""
    return TestClient(app, headers={"Authorization": basic()})


# --- configuration -----------------------------------------------------------------


@pytest.mark.parametrize("env", PRODUCTION)
def test_production_is_unchanged(env):
    assert is_production(env) and not is_preview(env) and not is_dev(env)
    with pytest.raises(RuntimeError):
        demo_banner({**env, "CAUSEMATCH_DEMO_BANNER": "1"})
    for make in (notify.make_verifier, notify.make_sms):
        with pytest.raises(RuntimeError):
            make({**env, "CAUSEMATCH_FAKE_SMS": "1"})
    with pytest.raises(RuntimeError):
        notify.make_emailer({**env, "CAUSEMATCH_FAKE_EMAIL": "1"})


@pytest.mark.parametrize("on_cloud_run", [{}, CLOUD_RUN])
@pytest.mark.parametrize("password", [None, "", "x" * 15])
def test_a_preview_without_a_strong_password_refuses_to_start(on_cloud_run, password):
    env = {"CAUSEMATCH_ENV": "preview", **on_cloud_run}
    if password is not None:
        env["PREVIEW_PASSWORD"] = password
    with pytest.raises(RuntimeError, match="PREVIEW_PASSWORD"):
        require_env(env)
    assert not is_preview(env) and is_production(env)  # strict, and no fakes
    with pytest.raises(RuntimeError):
        notify.make_verifier({**env, "CAUSEMATCH_FAKE_SMS": "1"})


@pytest.mark.parametrize("on_cloud_run", [{}, CLOUD_RUN])
def test_a_preview_may_fake_sign_in_and_show_the_banner(on_cloud_run):
    env = {**PREVIEW, **on_cloud_run}
    require_env(env)
    assert is_preview(env) and is_production(env) and not is_dev(env)
    assert demo_banner(env)  # always on, without CAUSEMATCH_DEMO_BANNER
    fake = {**env, "CAUSEMATCH_FAKE_SMS": "1", "CAUSEMATCH_FAKE_EMAIL": "1"}
    assert isinstance(notify.make_verifier(fake), notify.FakeVerifier)
    assert isinstance(notify.make_sms(fake), notify.FakeSMS)
    assert isinstance(notify.make_emailer(fake), notify.FakeEmailer)


@pytest.mark.parametrize("on_cloud_run", [{}, CLOUD_RUN])
def test_a_preview_never_replicates(on_cloud_run):
    """Its admin can wipe it (Reset demo data): production switched to a preview keeps its
    LITESTREAM_BUCKET, and refuses to start (entrypoint.sh too)."""
    env = {**PREVIEW, **on_cloud_run}
    with pytest.raises(RuntimeError, match="a preview never replicates"):
        require_env({**env, "LITESTREAM_BUCKET": "b"})
    require_env({**env, "LITESTREAM_BUCKET": ""})


def test_a_preview_keeps_productions_secrets_cookie_and_https():
    with pytest.raises(RuntimeError):
        session_secret(PREVIEW)
    with pytest.raises(RuntimeError):
        session_secret({**PREVIEW, "SESSION_SECRET": "x" * 31})
    assert session_secret({**PREVIEW, "SESSION_SECRET": SECRET}) == SECRET
    for check, name in (
        (phone_hash_key, "PHONE_HASH_KEY"),
        (certificate_key, "CERTIFICATE_KEY"),
        (tasks_token, "TASKS_TOKEN"),
    ):
        with pytest.raises(RuntimeError):
            check(PREVIEW)
        with pytest.raises(RuntimeError):
            check({**PREVIEW, name: "x" * 31})
    with pytest.raises(RuntimeError):
        contact_email(PREVIEW)
    with pytest.raises(RuntimeError):
        public_base_url(PREVIEW)
    with pytest.raises(RuntimeError):
        public_base_url({**PREVIEW, "PUBLIC_BASE_URL": "http://x.run.app"})
    assert session_cookie(PREVIEW) == "__Host-cm_session"


def _start(tmp_path, code="import main", **env):
    """python -c 'import main' (or code) in a fresh process: the app's startup, nothing
    served. A variable given as None is left out."""
    base = {
        "PATH": os.environ["PATH"],
        "CAUSEMATCH_DB": str(tmp_path / "preview.db"),
        "SESSION_SECRET": SECRET,
        "PHONE_HASH_KEY": SECRET,
        "CERTIFICATE_KEY": SECRET,
        "TASKS_TOKEN": SECRET,
        "PUBLIC_BASE_URL": "https://causematch-preview.run.app",
        "CONTACT_EMAIL": "hello@causematch.test",
        "TRUSTED_PROXY_HOPS": "1",
        "CAUSEMATCH_FAKE_EMAIL": "1",  # as scripts/deploy_preview.sh: and no SMS
        **CLOUD_RUN,
    }
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env={k: v for k, v in {**base, **env}.items() if v is not None},
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_cloud_run_starts_a_preview_only_with_its_password(tmp_path):
    r = _start(tmp_path, CAUSEMATCH_ENV="preview")
    assert r.returncode != 0 and "PREVIEW_PASSWORD must be" in r.stderr
    r = _start(tmp_path, CAUSEMATCH_ENV="production")  # fakes: production refuses
    assert r.returncode != 0 and "CAUSEMATCH_FAKE_EMAIL=1 needs" in r.stderr
    email = {"EMAIL_API_KEY": "x", "EMAIL_FROM": "x@causematch.test"}
    r = _start(tmp_path, CAUSEMATCH_ENV="production", CAUSEMATCH_FAKE_EMAIL=None,
               CAUSEMATCH_FAKE_SMS="1", **email)  # fmt: skip
    assert r.returncode != 0 and "CAUSEMATCH_FAKE_SMS=1 needs" in r.stderr


def test_a_preview_seeds_itself_at_startup_and_logs_the_sign_in_links(tmp_path):
    """Started as scripts/deploy_preview.sh starts it: fake email, and no texts at all, so
    its pages speak of email as production's do."""
    code = (
        "import main; from app import notify; "
        "print(notify.texts_on(), type(notify.get_emailer()).__name__)"
    )
    r = _start(tmp_path, code, CAUSEMATCH_ENV="preview", PREVIEW_PASSWORD=PASSWORD)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["False", "FakeEmailer"]
    assert "preview seeded" in r.stderr
    for email in (demo_seed.COORDINATOR[0], demo_seed.ADMIN[0]):
        assert re.search(
            rf"{re.escape(email)} .*https://causematch-preview\.run\.app"
            r"/org/login/verify\?token=\S+",
            r.stderr,
        )


# --- the password ------------------------------------------------------------------

EVERYWHERE = (
    "/",
    "/login",
    "/org/login",
    "/static/theme.css",
    "/static/manifest.webmanifest",
    "/favicon.ico",
    "/photos/x.jpg",
    "/photos/thumb/x.jpg",
    "/privacy",
    "/no-such-page",
)


def test_every_path_needs_the_password(preview):
    for headers in (
        {},
        {"Authorization": basic("w" * 20)},
        {"Cookie": f"{COOKIE}={access_cookie('w' * 20)}"},
    ):
        c = TestClient(app, headers=headers)
        for path in EVERYWHERE:
            security.reset_buckets()  # wrong ones count: test_guessing_...
            r = c.get(path, follow_redirects=False)
            assert r.status_code == 401, path
            assert "www-authenticate" not in r.headers  # no browser dialog
            assert r.headers["x-robots-tag"] == "noindex, nofollow"
            assert r.headers["content-type"].startswith("text/html")
            assert PRIVATE in r.text and "<link" not in r.text  # nothing of the app
        r = c.post("/tasks/reminders", headers={"Authorization": f"Bearer {SECRET}"})
        assert r.status_code == 401
        r = c.post("/login/send", data={"email": "x@example.org"})
        assert r.status_code == 401 and not notify.get_emailer().sent


def test_the_password_lets_every_path_through(guest):
    for path in EVERYWHERE:
        r = guest.get(path, follow_redirects=False)
        assert r.status_code != 401, path
        assert r.headers["x-robots-tag"] == "noindex, nofollow", path
    assert guest.get("/login").status_code == 200
    assert guest.get("/static/theme.css").status_code == 200
    # any user name
    other = TestClient(app, headers={"Authorization": basic(user="")})
    assert other.get("/login").status_code == 200


@pytest.mark.parametrize(
    "header",
    [
        "Basic",
        "Basic !!!",
        "Bearer " + PASSWORD,
        "basic "
        + base64.b64encode(PASSWORD.encode()).decode(),  # no colon: no password
        basic(PASSWORD[:-1]),
        basic(PASSWORD + "x"),
    ],
)
def test_malformed_or_wrong_credentials_are_refused(preview, header):
    r = TestClient(app, headers={"Authorization": header}).get("/login")
    assert r.status_code == 401


def test_checking_a_bucket_leaves_nothing_behind():
    assert security.take_token("preview", "203.0.113.9", take=False)
    assert ("preview", "203.0.113.9") not in security._buckets
    assert security.take_token("preview", "203.0.113.9")
    assert ("preview", "203.0.113.9") in security._buckets


def test_guessing_the_password_is_slowed(preview):
    wrong = TestClient(app, headers={"Authorization": basic("g" * 20)})
    first_visit = TestClient(app)
    for _ in range(20):  # a first visit sends no credentials: not a guess
        assert first_visit.get("/login").status_code == 401
    for _ in range(security.BUCKETS["preview"][0]):
        assert wrong.get("/login").status_code == 401
    assert wrong.get("/login").status_code == 429
    # past the limit even the right password waits: a guess can't be confirmed
    right = TestClient(app, headers={"Authorization": basic()})
    assert right.get("/login").status_code == 429


def test_websockets_need_the_password(one_loop, monkeypatch):  # noqa: F811
    chat = Chat()  # signed in before the preview starts
    for k, v in {**PREVIEW, **SECRETS}.items():
        monkeypatch.setenv(k, v)
    assert refused(chat.vol, chat.vol_ws)
    chat.vol.headers["Authorization"] = basic("w" * 20)
    assert refused(chat.vol, chat.vol_ws)
    chat.vol.headers["Authorization"] = basic()
    with chat.vol.websocket_connect(chat.vol_ws) as ws:
        say(ws, "hello from the preview")
        assert "hello from the preview" in bubble(ws)
    del chat.vol.headers["Authorization"]
    security.reset_buckets()
    # The test client's sockets are ws://, so a Secure cookie stays home: set it plain.
    chat.vol.cookies.set(COOKIE, access_cookie("w" * 20))
    assert refused(chat.vol, chat.vol_ws) and counted()
    chat.vol.cookies.set(COOKIE, access_cookie())
    with chat.vol.websocket_connect(chat.vol_ws) as ws:
        say(ws, "hello again")
        assert "hello again" in bubble(ws)


# --- the access link ---------------------------------------------------------------


def test_the_link_sets_the_cookie_and_drops_the_key(preview):
    c = TestClient(app, base_url="https://testserver")  # the cookie is Secure
    r = c.get(f"/login?next=%2Forg&access={PASSWORD}&x=1", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login?next=%2Forg&x=1"
    assert r.headers["cache-control"] == "no-store"
    flags = [f.strip() for f in r.headers["set-cookie"].split(";")]
    name, _, value = flags[0].partition("=")
    issued = int(value.partition(".")[0])
    assert name == COOKIE and value == access_cookie(issued=issued)
    assert 0 <= time.time() - issued < 60
    assert {f.lower() for f in flags[1:]} == {
        "httponly",
        "max-age=2592000",
        "path=/",
        "samesite=lax",
        "secure",
    }
    assert PASSWORD not in r.headers["location"] + r.headers["set-cookie"]
    # just the key: back to the bare path; curl -I sends HEAD
    r = c.head(f"/?access={PASSWORD}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert not counted()


@pytest.mark.parametrize(
    "path",
    [
        "//evil.example/",
        "///evil.example/",
        "/%2F%2Fevil.example/",
        "/%5Cevil.example/",
        "/%2F%5Cevil.example/",
        "/%09/evil.example/",
        "/https:%2F%2Fevil.example/",
    ],
)
def test_the_link_never_leaves_the_site(preview, path):
    c = TestClient(app, base_url="https://testserver")
    r = c.get(f"https://testserver{path}?access={PASSWORD}", follow_redirects=False)
    location = r.headers["location"]
    assert r.status_code == 303 and location.startswith("/"), location
    assert not location.startswith("//") and "\\" not in location, location
    assert not urlsplit(location).netloc and not urlsplit(location).scheme


def test_only_a_navigation_weighs_the_key(preview):
    """An <img> or fetch that a foreign page or an email fires at the preview can't use up
    a visitor's guesses: the key isn't compared, nor counted."""
    for dest, mode in (("image", "no-cors"), ("empty", "cors"), ("iframe", "navigate")):
        h = {"Sec-Fetch-Dest": dest, "Sec-Fetch-Mode": mode}
        c = TestClient(app, base_url="https://testserver", headers=h)
        for _ in range(security.BUCKETS["preview"][0] + 1):
            assert c.get("/login?access=wrong").status_code == 401
        r = c.get(f"/login?access={PASSWORD}", follow_redirects=False)
        assert r.status_code == 401 and "set-cookie" not in r.headers
        assert not counted()
    tapped = {"Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate"}
    c = TestClient(app, base_url="https://testserver", headers=tapped)
    assert c.get("/login?access=wrong").status_code == 401 and counted()
    r = c.get(f"/login?access={PASSWORD}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["set-cookie"].startswith(COOKIE)


def test_a_post_with_the_key_is_neither_let_in_nor_counted(preview):
    c = TestClient(app, base_url="https://testserver")
    r = c.post(f"/login/send?access={PASSWORD}", data={"email": "x@example.org"})
    assert r.status_code == 401 and "set-cookie" not in r.headers
    assert not notify.get_emailer().sent and not counted()


def test_a_valid_cookie_gets_in_past_the_limit(preview):
    """Someone else at the same address (an office) used up its guesses: a visitor who
    already has the cookie isn't locked out, one without it is."""
    wrong = TestClient(app, headers={"Authorization": basic("g" * 20)})
    for _ in range(security.BUCKETS["preview"][0]):
        assert wrong.get("/login").status_code == 401
    assert wrong.get("/login").status_code == 429
    inside = TestClient(app, headers={"Cookie": f"{COOKIE}={access_cookie()}"})
    assert inside.get("/login").status_code == 200
    r = inside.get("/login?access=wrong", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    stale = TestClient(app, headers={"Cookie": f"{COOKIE}={access_cookie('o' * 20)}"})
    assert stale.get("/login").status_code == 429
    assert TestClient(app).get(f"/login?access={PASSWORD}").status_code == 429


@pytest.mark.parametrize("key", [PASSWORD, "wrong"])
def test_with_the_cookie_the_key_is_only_taken_out(preview, key):
    c = TestClient(app, headers={"Cookie": f"{COOKIE}={access_cookie()}"})
    r = c.get(f"/login?access={key}&x=1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?x=1"
    assert "set-cookie" not in r.headers and not counted()


def test_the_cookie_lets_pages_static_and_photos_through(user, monkeypatch):
    upload(user, jpeg())  # before the preview starts
    key = key_of(user)
    for k, v in {**PREVIEW, **SECRETS}.items():
        monkeypatch.setenv(k, v)
    user.base_url = "https://testserver"
    assert user.get("/me/profile").status_code == 401
    r = user.get(f"/me/profile?access={PASSWORD}")  # follows the 303
    assert r.status_code == 200 and str(r.url) == "https://testserver/me/profile"
    assert user.get("/static/theme.css").status_code == 200
    assert user.get(f"/photos/{key}.jpg").status_code == 200
    assert user.get(f"/photos/thumb/{key}.jpg").status_code == 200


NOW = int(time.time())
GOOD = access_cookie(issued=NOW)


@pytest.mark.parametrize(
    "value",
    [
        GOOD[:-1] + ("0" if GOOD[-1] != "0" else "1"),
        f"{NOW - 1}{GOOD[len(str(NOW)) :]}",  # another issue time, the same mac
        access_cookie("o" * 20),  # before the password was changed
        access_cookie(secret="t" * 32),  # another session secret
        access_cookie(issued=NOW - DAYS_30 - 60),  # expired
        access_cookie(issued=NOW + 3600),  # from the future
        GOOD.upper(),
        GOOD.partition(".")[2],  # no issue time
        "",
    ],
)
def test_a_tampered_or_old_cookie_is_refused_and_dropped(preview, value):
    r = TestClient(app, headers={"Cookie": f"{COOKIE}={value}"}).get("/login")
    assert r.status_code == 401 and PRIVATE in r.text and counted()
    dropped = r.headers["set-cookie"].lower()
    assert dropped.startswith(f'{COOKIE.lower()}=""') and "max-age=0" in dropped


def test_guessing_the_key_is_slowed(preview):
    c = TestClient(app, base_url="https://testserver")
    for _ in range(20):  # a first visit sends no key: not a guess
        assert c.get("/login").status_code == 401
    # two keys in one link are one wrong guess, even with the right one among them
    assert c.get(f"/login?access={PASSWORD}&access=x").status_code == 401
    for i in range(security.BUCKETS["preview"][0] - 1):
        assert c.get(f"/login?access=g{i}").status_code == 401
    assert c.get("/login?access=g").status_code == 429
    # past the limit the right key waits too: a guess can't be confirmed
    r = c.get(f"/login?access={PASSWORD}", follow_redirects=False)
    assert r.status_code == 429 and "set-cookie" not in r.headers


def test_outside_a_preview_there_is_no_password(anon):
    r = anon.get("/login")
    assert r.status_code == 200 and "x-robots-tag" not in r.headers
    r = anon.get(f"/login?access={PASSWORD}", follow_redirects=False)
    assert r.status_code == 200 and COOKIE not in r.headers.get("set-cookie", "")
    assert anon.get("/robots.txt").status_code == 404


# --- what a preview shows ----------------------------------------------------------


def test_robots_txt_disallows_everything(preview):
    r = TestClient(app).get("/robots.txt")  # no password: crawlers read it
    assert r.status_code == 200 and r.text == "User-agent: *\nDisallow: /\n"
    assert r.headers["x-robots-tag"] == "noindex, nofollow"


def test_every_page_shows_the_preview_banner(guest, anon):
    assert PREVIEW_NOTICE == (
        "Preview · sample openings, not affiliated with these organizations · "
        "visible to all testers, wiped at any time"
    )
    # no longer than the wording that fit two lines on an iPhone SE (e2e/test_deck_fit)
    assert len(PREVIEW_NOTICE) <= len(
        "Preview · sample openings, not affiliated with these organizations · "
        "demo data, wiped at any time · no real details"
    )
    for path in ("/login", "/org/login", "/privacy"):
        page = guest.get(path).text
        assert PREVIEW_NOTICE in page and DEMO_NOTICE not in page, path


def test_no_banner_outside_a_preview(anon):
    assert PREVIEW_NOTICE not in anon.get("/login").text


def _link(page, path="/login/verify"):
    """The sign-in link a page shows, as a path, or None."""
    link = re.search(rf'href="https://causematch\.test({path}\?token=[\w-]+)"', page)
    return link and link[1]


def test_a_preview_shows_a_volunteers_link_on_the_page(guest):
    """As /org/login does for a coordinator: nothing is emailed, so the page shows it."""
    from app.routes.auth import STAGING_LINK

    page = guest.post("/login/send", data={"email": "new@demo.causematch.test"}).text
    link = re.search(
        r'href="https://causematch\.test(/login/verify\?token=[\w-]+)"', page
    )
    assert link and "Open your sign-in link" in page and STAGING_LINK in page
    guest.get(link[1])
    r = guest.post("/login/verify", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/onboarding"
    data.add_admin(*demo_seed.ADMIN)  # an admin's link stays in the log, here too
    page = guest.post("/login/send", data={"email": demo_seed.ADMIN[0]}).text
    assert "Open your sign-in link" not in page and "token=" not in page


def test_a_preview_shows_any_addresss_link_on_the_page(guest):
    """Staging: any address rehearses the emailed sign-in, its link on the page, under
    the same rules as a real one: a staff address, or a +tag of one, gets no volunteer
    link at /login, and an unknown address none at /org/login."""
    from app.routes.auth import SENT

    page = guest.post("/login/send", data={"email": "river.new@example.org"}).text
    link = _link(page)
    assert link and SENT in page
    guest.get(link)
    assert "river.new@example.org" in guest.get("/login/verify").text  # confirm page
    r = guest.post("/login/verify", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/onboarding"
    _, staff = coordinator_for(0)  # coord0@example.org
    for email in (staff, "coord0+v@example.org"):
        page = guest.post("/login/send", data={"email": email}).text
        assert SENT in page and "token=" not in page and "/verify" not in page, email
    page = guest.post("/org/login/send", data={"email": "nobody@example.org"}).text
    assert "If that address belongs" in page and "token=" not in page


@pytest.mark.parametrize("env", ["production", "test"])
def test_outside_a_preview_the_page_never_shows_the_link(env, monkeypatch):
    """The same POST, with the same fake emailer: no link and no token on the page."""
    monkeypatch.setenv("CAUSEMATCH_ENV", env)
    if env == "production":  # it refuses the fake Google and SMS
        monkeypatch.delenv("CAUSEMATCH_FAKE_OAUTH", raising=False)
        monkeypatch.delenv("CAUSEMATCH_FAKE_SMS", raising=False)
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    client = TestClient(app, base_url="https://testserver")
    for path, email, answer in (
        ("/login/send", "river.new@example.org", "Check your email"),
        ("/org/login/send", coordinator_for(0)[1], "If that address belongs"),
    ):
        r = client.post(path, data={"email": email})
        assert r.status_code == 200 and answer in r.text
        assert "token=" not in r.text and "Open your sign-in link" not in r.text
        assert "token=" in notify.get_emailer().sent[-1][2]  # emailed instead


def browser():
    """A new browser in the preview, over https: its cookies are Secure there."""
    return TestClient(
        app, base_url="https://testserver", headers={"Authorization": basic()}
    )


def fake_flow(client):
    r = client.get("/auth/google/start", follow_redirects=False)
    q = parse_qs(urlsplit(r.headers["location"]).query)
    return {k: q[k][0] for k in ("state", "nonce", "code_challenge")}


def fake_google(client, sub="maria"):
    """Through the fake Google page, posting a typed subject as an old page would: the
    profile id behind this browser's subject cookie, which the sign-in lands in."""
    flow = fake_flow(client)
    page = client.get("/auth/fake/consent", params={"provider": "google", **flow})
    assert 'name="sub"' not in page.text  # nothing to type
    form = {**flow, "sub": sub, "email": "m@example.org", "email_verified": "1"}
    r = client.post("/auth/fake/consent", data=form)
    assert r.status_code == 200 and r.url.path == "/onboarding"
    sub = oauth.browser_subject(client.cookies[oauth.fake_subject_cookie()])
    (found,) = identities(where="provider = 'google' AND subject = ?", where_args=[sub])
    return found.user_id


def test_each_preview_browser_has_its_own_fake_google_account(preview):
    """A typed subject was a shared account: B typing A's word landed in A's."""
    a, b = browser(), browser()
    first = fake_google(a)
    assert fake_google(b) != first  # the same word typed
    assert not identities(where="subject = 'maria'")
    a.post("/logout")
    assert fake_google(a) == first  # the same browser, back in its own account
    assert identities.count_where("provider = 'google'") == 2


CONSENT = {"email": "m@example.org", "email_verified": "1"}


def test_a_preview_mints_a_code_only_for_this_browsers_own_flow(preview):
    """The attack: B sends A a consent link carrying B's flow. Were a code minted for A's
    subject, B's callback would redeem it and sign B in to A's account."""
    victim, attacker = browser(), browser()
    fake_google(victim)
    before = identities.count_where("provider = 'google'")
    theirs = fake_flow(attacker)
    r = victim.post(
        "/auth/fake/consent", data={**theirs, **CONSENT}, follow_redirects=False
    )
    assert r.status_code == 400 and "location" not in r.headers
    own = fake_flow(victim)
    for k in (
        "nonce",
        "code_challenge",
    ):  # the victim's state, the attacker's other half
        form = {**own, k: theirs[k], **CONSENT}
        r = victim.post("/auth/fake/consent", data=form, follow_redirects=False)
        assert r.status_code == 400, k
    r = victim.post(
        "/auth/fake/consent", data={**own, **CONSENT}, follow_redirects=False
    )
    replayed = attacker.get(r.headers["location"], follow_redirects=False)
    assert replayed.status_code == 400  # the victim's callback: not the attacker's flow
    assert attacker.get("/deck", follow_redirects=False).headers["location"] == "/login"
    assert identities.count_where("provider = 'google'") == before


def test_a_shared_device_can_use_a_different_account(preview):
    """The subject cookie outlives a sign-out, so the next person on the same device
    would land in the last one's account: the page offers a fresh one."""
    device = browser()
    first = fake_google(device)
    device.post("/logout")
    flow = fake_flow(device)
    page = device.get("/auth/fake/consent", params={"provider": "google", **flow})
    assert "Use a different account" in page.text
    r = device.post("/auth/fake/consent", data={**flow, **CONSENT, "fresh": "1"})
    assert r.status_code == 200 and r.url.path == "/onboarding"
    sub = oauth.browser_subject(device.cookies[oauth.fake_subject_cookie()])
    (second,) = identities(
        where="provider = 'google' AND subject = ?", where_args=[sub]
    )
    assert second.user_id != first
    device.post("/logout")
    assert fake_google(device) == second.user_id  # plain Continue keeps the new one


@pytest.mark.parametrize("how", ["missing", "tampered", "foreign", "expired"])
def test_a_bad_subject_cookie_signs_nobody_in(preview, monkeypatch, how):
    """Never a typed subject in its place, nor a shared default: a 400."""
    b = browser()
    flow = fake_flow(b)
    name = oauth.fake_subject_cookie()
    value = b.cookies[name]
    if how == "missing":
        b.cookies.delete(name)
    elif how == "tampered":  # the payload's first character: its signature fails
        value = ("B" if value[0] == "A" else "A") + value[1:]
        b.cookies.set(name, value, domain="testserver.local")
    elif how == "foreign":  # our signature, another salt: the flow cookie
        b.cookies.set(name, b.cookies[oauth.oauth_cookie()], domain="testserver.local")
    else:
        monkeypatch.setattr(oauth, "FAKE_SUBJECT_MAX_AGE", -1)
    form = {**flow, "sub": "maria", **CONSENT}
    r = b.post("/auth/fake/consent", data=form, follow_redirects=False)
    assert r.status_code == 400
    assert not identities(where="subject = 'maria'")


def test_outside_a_preview_any_number_gets_a_code():
    """Numbers are never a way in now; Me's add-a-number is where a code goes (on a
    preview, to demo numbers only: test_profile)."""
    assert add_number(adder(), "(310) 555-1234") == 303
    assert notify.get_verifier().sent[-1][0] == "+13105551234"


class _RealEmailer:
    """Stands in for Resend or SMTP: records, and is not the fake."""

    def __init__(self):
        self.sent = []

    def send(self, to, subject, body, headers=None, kind="notice"):
        self.sent.append((to, subject, body))


def test_a_preview_that_could_really_email_stays_demo_only(guest, monkeypatch):
    """Only the fake emailer turns on the staging links: with a real one, an address off
    the demo's domains gets the same answer with nothing sent or shown."""
    real = _RealEmailer()
    monkeypatch.setattr(notify, "_emailer", real)
    _, email = coordinator_for(0)  # coord0@example.org: as a real coordinator would be
    for path, address in (("/org/login/send", email), ("/login/send", "x@example.org")):
        page = guest.post(path, data={"email": address}).text
        assert "Open your sign-in link" not in page and "token=" not in page
    assert real.sent == []


SMTP = {"SMTP_USERNAME": "sender@example.org", "SMTP_PASSWORD": "a" * 16}


class _Sender:
    """Stands in for the SMTP sender: records, sends nothing."""

    def __init__(self):
        self.sent = []

    def send(self, to, subject, body, headers=None, kind="notice"):
        self.sent.append((to, subject, body))

    def batch(self):
        return contextlib.nullcontext()


def test_only_a_preview_with_smtp_builds_the_staging_emailer():
    fake, prod = {"CAUSEMATCH_FAKE_EMAIL": "1"}, {"CAUSEMATCH_ENV": "production"}
    built = notify.make_emailer({**PREVIEW, **fake, **SMTP})
    assert type(built) is notify.StagingEmailer
    assert type(built.real) is notify.SMTPEmailer
    # capped at 50 a day whatever the env says: the count restarts with the database
    capped = notify.make_emailer({**PREVIEW, **fake, **SMTP, "SMTP_MAX_PER_DAY": "400"})
    assert capped.real.limits["staff"][0][0][0][1] == notify.STAGING_MAX_PER_DAY == 50
    assert type(notify.make_emailer({**PREVIEW, **fake})) is notify.FakeEmailer
    # development with SMTP beside the fake: the fake only, never real mail
    dev = {"CAUSEMATCH_ENV": "development", **fake, **SMTP}
    assert type(notify.make_emailer(dev)) is notify.FakeEmailer
    # production: its own choice, and a fake (staging's flag) still refuses to start
    assert type(notify.make_emailer({**prod, **SMTP})) is notify.SMTPEmailer
    for env in ({**prod, **fake, **SMTP}, {**CLOUD_RUN, **fake, **SMTP}):
        with pytest.raises(RuntimeError, match="CAUSEMATCH_FAKE_EMAIL=1 needs"):
            notify.make_emailer(env)


def test_with_smtp_a_preview_emails_real_addresses_and_keeps_demo_ones_fake(
    guest, monkeypatch
):
    """A real address gets its link by real email, marked as staging, and none on the
    page; a demo address's stays fake, its link on the page."""
    from app.routes.auth import STAGING_LINK

    emailer = notify.make_emailer({**os.environ, **SMTP})
    emailer.real = sender = _Sender()
    monkeypatch.setattr(notify, "_emailer", emailer)
    page = guest.post("/login/send", data={"email": "river@example.org"}).text
    assert "token=" not in page and STAGING_LINK not in page
    ((to, subject, body),) = sender.sent
    assert (
        to == "river@example.org"
        and subject == "[Staging] Finish signing up for Causematch"
    )
    assert (
        body.startswith(notify.STAGING_MARK + "\n\n") and "/login/verify?token=" in body
    )
    assert all(to != "river@example.org" for to, _, _ in emailer.sent)  # not faked too
    page = guest.post("/login/send", data={"email": demo_seed.ME_EMAIL}).text
    assert _link(page) and STAGING_LINK in page and len(sender.sent) == 1
    assert emailer.sent[-1][0] == demo_seed.ME_EMAIL  # recorded, never sent
    # real sends count against Gmail's per-mailbox limit too, as in production
    assert notify.smtp_for("river@example.org")
    assert not notify.smtp_for(demo_seed.ME_EMAIL)
    # a coordinator's real address at /org/login: emailed, no link on the page
    _, coordinator = coordinator_for(0)
    page = guest.post("/org/login/send", data={"email": coordinator}).text
    assert "token=" not in page and STAGING_LINK not in page
    assert [to for to, _, _ in sender.sent] == ["river@example.org", coordinator]
    # the outbox: masked, its kind for a subject, no body (L1: none even kept)
    assert emailer.outbox[-1][1:] == (
        coordinator,
        "Your Causematch sign-in link",
        None,
        True,
        "staff",
    )


def _staging(monkeypatch):
    """This preview's emailer with SMTP set, its real sender a stand-in (_Sender)."""
    emailer = notify.make_emailer({**os.environ, **SMTP})
    emailer.real = sender = _Sender()
    monkeypatch.setattr(notify, "_emailer", emailer)
    return emailer, sender


def test_staging_mails_what_visitors_wrote_only_to_proven_inboxes(demo, monkeypatch):
    """Me's email is typed, not proven: a demo volunteer who sets it to someone's real
    address and is matched by the demo coordinator mails that address nothing real. A
    tester who signed in with their emailed link gets their match news for real."""
    emailer, sender = _staging(monkeypatch)
    monkeypatch.setattr(notify, "get_sms", lambda: None)  # a preview texts nobody
    sam = as_demo_volunteer()
    profiles.update(id=sam.uid, email="victim@example.org")
    pat = data.coordinator_by_email(DEMO_COORDINATOR)
    m = data.swipe(sam.uid, demo_seed_first_opening(pat).id, True)
    if matches[m.id].status == "pending":  # else accepted already, as a demo's are
        data.decide(pat, m.id, True)
    assert matches[m.id].status == "accepted"
    notify.on_accepted(m.id)
    assert sender.sent == []
    assert emailer.sent[-1][0] == "victim@example.org"  # recorded, never sent
    # a tester: the emailed link proves the inbox
    tester = browser()
    tester.post("/login/send", data={"email": "river@example.org"})
    link = re.search(
        r"https://causematch\.test(/login/verify\?token=[\w-]+)", sender.sent[-1][2]
    )
    tester.get(link[1])
    assert tester.post("/login/verify").url.path == "/onboarding"
    uid = data.email_sign_in_owner("river@example.org")
    index = next(
        i for i, o in enumerate(orgs())
        if not db.q("SELECT 1 FROM org_member WHERE org_id = ?", [o.id])
    )  # fmt: skip
    org = orgs()[index]
    coordinator, _ = coordinator_for(index, "lee@example.org")
    fresh = make_staging_opening(coordinator, org)
    m = matches.insert(Match(opening_id=fresh, volunteer_id=uid, status="pending",
                             created_at=db_now()))  # fmt: skip
    data.decide(coordinator, m.id, True)
    notify.on_accepted(m.id)
    assert sender.sent[-1][0] == "river@example.org"
    assert sender.sent[-1][1].startswith("[Staging] You're matched with")


def make_staging_opening(coordinator, org):
    return data.create_opening(
        coordinator, org.id, title="Fresh", about="x", cause=json.loads(org.causes)[0],
        lat=org.lat, lon=org.lon, neighborhood="Sawtelle",
        starts_at=(datetime.now(data.LA) + timedelta(days=9)).strftime("%Y-%m-%dT10:00"),
        recurrence="weekly", slots=4, orientation_required="no", notes="",
        reply_channel="email",
    )  # fmt: skip


def test_the_fake_google_page_proves_no_inbox(preview, monkeypatch):
    emailer, sender = _staging(monkeypatch)
    fake_google(browser())  # types m@example.org, "verified"
    assert emailer.proven == {} and sender.sent == []


def test_a_proof_is_the_profiles_not_the_addresss(demo, monkeypatch):
    """A tester proves their address with an emailed link; a demo volunteer then types it
    into Me. Its match news (an opening someone else titled) never reaches the tester's
    real inbox, and neither does the tester's own until the address is theirs alone."""
    emailer, sender = _staging(monkeypatch)
    monkeypatch.setattr(notify, "get_sms", lambda: None)  # a preview texts nobody
    tester = browser()
    tester.post("/login/send", data={"email": "river@example.org"})
    link = re.search(r"/login/verify\?token=[\w-]+", sender.sent[-1][2])[0]
    tester.get(link)
    assert tester.post("/login/verify").url.path == "/onboarding"
    river = data.email_sign_in_owner("river@example.org")
    assert emailer.proven_for("river@example.org")
    sam = as_demo_volunteer()
    profiles.update(id=sam.uid, email="river@example.org")
    pat = data.coordinator_by_email(DEMO_COORDINATOR)
    m = data.swipe(sam.uid, demo_seed_first_opening(pat).id, True)
    if matches[m.id].status == "pending":
        data.decide(pat, m.id, True)
    sent = len(sender.sent)
    notify.on_accepted(m.id)
    assert len(sender.sent) == sent  # recorded, not sent, and without its body
    assert emailer.sent[-1] == ("river@example.org", emailer.sent[-1][1], None)
    # the tester's own news waits too, until the address is theirs alone again
    org = next(o for o in orgs() if not db.q(
        "SELECT 1 FROM org_member WHERE org_id = ?", [o.id]))  # fmt: skip
    coordinator, _ = coordinator_for(orgs().index(org), "lee@example.org")
    own = matches.insert(Match(opening_id=make_staging_opening(coordinator, org),
                               volunteer_id=river, status="pending",
                               created_at=db_now()))  # fmt: skip
    data.decide(coordinator, own.id, True)
    notify.on_accepted(own.id)
    assert len(sender.sent) == sent
    profiles.update(id=sam.uid, email="")
    assert emailer.proven_for("river@example.org")  # theirs alone: real mail again


def test_a_preview_shows_the_sign_in_link_on_the_page(guest):
    _, email = coordinator_for(0, "lee@demo.causematch.test")
    page = guest.post("/org/login/send", data={"email": email}).text
    link = re.search(
        r'href="https://causematch\.test(/org/login/verify\?token=[\w-]+)"', page
    )
    assert link and "Open your sign-in link" in page
    guest.get(link[1])
    r = guest.post("/org/login/verify", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/org"
    # an unknown address: the same notice, no link
    page = guest.post("/org/login/send", data={"email": "nobody@example.org"}).text
    assert "Open your sign-in link" not in page and "/org/login/verify" not in page


def test_an_admins_sign_in_link_stays_in_the_log(guest, monkeypatch):
    """...unless "Try it as an admin" already makes anyone an admin (demo_matches)."""
    from app import data

    data.add_admin(*demo_seed.ADMIN)  # its address is in this public repo
    page = guest.post("/org/login/send", data={"email": demo_seed.ADMIN[0]}).text
    assert "Open your sign-in link" not in page and "token=" not in page
    to, _, body = notify.get_emailer().sent[-1]  # sent after the response, as always
    assert to == demo_seed.ADMIN[0] and "/org/login/verify?token=" in body
    monkeypatch.setenv("CAUSEMATCH_DEMO_MATCHES", "1")
    page = guest.post("/org/login/send", data={"email": demo_seed.ADMIN[0]}).text
    assert _link(page, "/org/login/verify")


def test_the_fakes_mask_addresses_and_keep_a_bounded_list(caplog):
    assert notify.mask_email("pat@demo.causematch.test") == "p***@d***.test"
    assert notify.mask_email("x@localhost") == "x***@l***"
    emailer, sms = notify.FakeEmailer(), notify.FakeSMS()
    with caplog.at_level("WARNING", logger="causematch"):
        emailer.send("pat@demo.causematch.test", "Hi", "body")
        sms.send("+13105550199", "text")
    logged = caplog.text
    assert "pat@" not in logged and "p***@d***.test" in logged
    assert "5550199" not in logged and "***0199" in logged
    verifier = notify.FakeVerifier()
    for fake, args in (
        (emailer, ("a@b.test", "s", "b")),
        (sms, ("+1", "t")),
        (verifier, ("+1",)),
    ):
        for _ in range(notify.FAKE_KEPT + 5):
            fake.send(*args)
        assert len(fake.sent) == notify.FAKE_KEPT


def test_production_never_shows_the_sign_in_link(anon):
    _, email = coordinator_for(0)
    page = anon.post("/org/login/send", data={"email": email}).text
    assert "Open your sign-in link" not in page and "token=" not in page
    assert notify.get_emailer().sent  # emailed instead (the fake emailer here)


# --- the seed ----------------------------------------------------------------------


def _picture(fmt, size):
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 120, 60)).save(buf, fmt)
    return buf.getvalue()


@pytest.fixture
def seed_dir(tmp_path):
    """PREVIEW_SEED_DIR's layout with invented orgs and pictures drawn here."""
    (tmp_path / "logos-raw").mkdir()
    (tmp_path / "photos-raw").mkdir()
    (tmp_path / "logos-raw" / "a.png").write_bytes(_picture("PNG", (300, 300)))
    (tmp_path / "photos-raw" / "a.jpg").write_bytes(_picture("JPEG", (1200, 800)))
    (tmp_path / "photos-raw" / "b.webp").write_bytes(_picture("WEBP", (900, 600)))
    org = {"lat": 34.05, "lon": -118.25, "neighborhood": "Downtown", "zip": "90012"}
    (tmp_path / "orgs.json").write_text(
        json.dumps(
            [
                {
                    **org,
                    "name": "Invented Pantry",
                    "cause": "food-insecurity",
                    "logo_file": "a.png",
                    "photo_file": "a.jpg",
                    "openings": [{"title": "Sort cans", "photo_file": "b.webp"}],
                },
                {
                    **org,
                    "name": "Invented Shelter",
                    "cause": "animal-shelters",
                    "openings": [{"title": "Walk dogs"}],
                },
            ]
        )
    )
    return tmp_path


def _empty():
    for table in (openings, orgs):
        table.delete_where()


def test_seed_preview_loads_the_seed_dir_and_the_demos_people(
    preview, seed_dir, caplog
):
    _empty()
    caplog.set_level("INFO", logger="causematch")
    demo_seed.seed_preview(str(seed_dir))
    (garden,) = orgs(where="name = ?", where_args=[demo_seed.CLAIM_ORG[0]])
    assert not garden.verified_at  # the admin's claim, beside the file's orgs too
    harvest, pantry, shelter = sorted(
        (o for o in orgs() if o.id != garden.id), key=lambda o: o.name
    )
    assert harvest.name == demo_seed.CONFIRMING_ORG and harvest.verified_at
    assert pantry.name == "Invented Pantry" and pantry.logo_key and pantry.photo_key
    assert pantry.verified_at and shelter.verified_at
    titles = {o.title for o in openings()}
    # the invented coordinator's org brings five openings of its own, samples too, and
    # one from-home opening per cause
    lunch = "Sample: Play a set at the Sunday community lunch"
    flagged = "Sample: Help with Sunday food pickups"
    assert titles == {
        "Sample: Sort cans",
        "Sample: Walk dogs",
        "Sample: Serve a weekend lunch line",
        lunch,
        "Sample: Prep vegetables for the evening meal",
        "Sample: Restock the pantry shelves",
        flagged,
        "Sample: Pack weekend lunches",
        *_first_deck_titles("Sample: "),
    }
    (call,) = urgent_calls()
    assert openings[call.opening_id].title == lunch and call.status == "open"
    (held,) = openings(where="title = ?", where_args=[flagged])
    assert held.screening_required and held.screening_kind == "background_check"
    assert held.org_id == harvest.id and held.id != call.opening_id  # not the call
    # placed at the org's point, so labelled with its neighborhood
    (meal,) = openings(
        where="title = ?", where_args=["Sample: Restock the pantry shelves"]
    )
    assert held.neighborhood == meal.neighborhood != "Sawtelle"
    assert openings(where="title = ?", where_args=["Sample: Sort cans"])[0].photo_key
    sam = [p for p in profiles() if p.display_name == "Sam"]
    assert len(sam) == 1 and sam[0].photo_key
    assert any(m.status == "accepted" for m in matches())
    logged = [r.getMessage() for r in caplog.records]
    for role, email in (
        ("coordinator", demo_seed.COORDINATOR[0]),
        ("admin", demo_seed.ADMIN[0]),
    ):
        assert any(
            m.startswith(f"preview {role} {email} ") and "/org/login/verify?token=" in m
            for m in logged
        )


def test_seed_gives_the_free_today_switch_cards_in_several_causes(preview):
    """first_start() puts openings 2+ days out: the seed moves some to tomorrow, so the
    demo volunteer's "Free in the next 48h" deck isn't just the urgent call."""
    from app import data

    _empty()
    demo_seed.seed_preview(None)
    (sam,) = [p for p in profiles() if p.display_name == "Sam"]
    cards = data.deck(sam.id, 50, today=True)
    soon = [c for c in cards if not c.get("urgent")]
    assert len(soon) >= 3
    causes = {json.loads(openings[c["id"]].causes)[0] for c in soon}
    assert len(causes) == len(soon)  # one per cause
    assert len(soon) <= len(demo_seed.SOON_TIMES)  # the rest stay 2+ days out


def test_seed_preview_without_a_seed_dir_uses_the_invented_orgs(preview):
    _empty()
    demo_seed.seed_preview(None)
    # not development; the admin's claim alone waits for approval
    unverified = [o.name for o in orgs() if not o.verified_at]
    assert orgs.count > 1 and unverified == [demo_seed.CLAIM_ORG[0]]
    assert any(m.status == "accepted" for m in matches())


def test_invented_seed_confirms_hours_at_the_coordinators_org_and_the_confirming_org(
    preview,
):
    """So the demo's and the preview's deck show the "Confirms your hours" chip, and a demo
    copy's confirmed shift (at the coordinator's org) sits at an org that confirms hours."""
    _empty()
    demo_seed.seed_preview(None)
    pat = data.coordinator_by_email(demo_seed.COORDINATOR[0])
    (pats_org,) = data.coordinator_org_ids(pat)
    assert {o.id for o in orgs() if o.confirms_hours} == {
        pats_org,
        orgs(where="name = ?", where_args=[demo_seed.CONFIRMING_ORG])[0].id,
    }


def _first_deck_titles(prefix=""):
    return {prefix + title for title, _ in demo_seed.FIRST_DECK.values()}


def test_a_new_testers_first_deck_is_never_empty_whatever_they_pick(preview):
    """On a preview, a volunteer with one cause, the shortest travel time from a far corner
    of the county, one free slot, this week only, proof of hours, no separate orientation
    and the strictest kind of work still has a card: the seed's from-home openings."""
    _empty()
    demo_seed.seed_preview(None)
    for cause in (row.slug for row in causes() if row.active):
        for commitment in ("one_time", "recurring"):
            c = TestClient(app, headers={"Authorization": basic()})
            sign_in(c)
            form = {
                **FORM,
                "place1_where": "93534",
                "place1_minutes": "15",
            }  # Lancaster
            form = {k: v for k, v in form.items() if not k.startswith("cause_")}
            r = c.post("/onboarding", data={**form, f"cause_{cause}": "love"})
            assert r.status_code in (200, 303), r.text
            uid = uid_of(c)
            profiles.update(id=uid, last_name="Rivera")
            (home,) = places(where="user_id = ?", where_args=[uid])
            assert home.max_minutes == 15  # the shortest travel time
            data.save_preferences(
                uid,
                causes={cause: "love"},
                availability=["wed_morning"],
                skills=[],
                frequency="once",
                places=[
                    {
                        k: getattr(home, k)
                        for k in ("label", "lat", "lon", "area", "mode", "max_minutes")
                    }
                ],
                horizon_days=7,
                commitment=commitment,
                setting="outdoor",
                effort="light",
                group_size="solo",
                orientation_ok=False,
                dealbreakers=["causes", "distance", "when", "work"],
                verified_hours="only",
            )
            title = demo_seed.FIRST_DECK[cause][0]
            assert title in [x["title"] for x in data.deck(uid, 50)], (
                cause,
                commitment,
            )
            assert "data-swipe-card" in c.get("/deck").text, (cause, commitment)


@pytest.mark.parametrize("with_file", [False, True])
def test_the_seed_gives_every_cause_a_from_home_opening_at_the_confirming_org(
    preview, seed_dir, with_file
):
    """With a seed file ("Sample: " titles) and without; "Reset demo data" brings them
    back. The nonprofit takes the causes of its openings."""
    seed, prefix = (str(seed_dir), "Sample: ") if with_file else (None, "")
    _empty()
    demo_seed.seed_preview(seed)
    (org,) = [o for o in orgs() if o.name == demo_seed.CONFIRMING_ORG]
    mine = openings(where="org_id = ? AND remote = 1", where_args=[org.id])
    assert {o.title for o in mine} == _first_deck_titles(prefix)
    assert {json.loads(o.causes)[0] for o in mine} == set(demo_seed.FIRST_DECK)
    assert set(demo_seed.FIRST_DECK) <= set(json.loads(org.causes))
    assert all(o.status == "open" and o.orientation_required == "no" for o in mine)
    openings.delete_where("remote = 1")
    demo_seed.reset_preview(seed)
    after = openings(where="remote = 1")
    assert {o.title for o in after} == _first_deck_titles(prefix)


def test_seed_file_demo_nonprofit_is_invented_and_the_only_one_to_confirm_hours(
    preview, seed_dir
):
    _empty()
    demo_seed.seed_preview(str(seed_dir))
    (mine,) = [o for o in orgs() if o.confirms_hours]
    assert mine.name == demo_seed.CONFIRMING_ORG and not mine.ein
    pat = data.coordinator_by_email(demo_seed.COORDINATOR[0])
    assert data.coordinator_org_ids(pat) == [mine.id]


def test_seed_preview_runs_in_a_preview_only(seed_dir):
    _empty()
    with pytest.raises(RuntimeError, match="preview only"):
        demo_seed.seed_preview(str(seed_dir))
    assert not orgs.count and not openings.count  # no sample opening either


def test_no_route_imports_the_demo_seed():
    routes = sorted((ROOT / "app" / "routes").rglob("*.py"))
    assert routes
    assert [f.name for f in routes if "demo_seed" in f.read_text()] == []


def test_seed_preview_only_fills_an_empty_database(preview, seed_dir):
    before = [o.name for o in orgs()]
    demo_seed.seed_preview(str(seed_dir))
    assert [o.name for o in orgs()] == before


# --- the demo's matches (config.demo_matches) ------------------------------------------

ON = {"CAUSEMATCH_DEMO_MATCHES": "1"}


def test_production_refuses_the_demo_matches_switch(tmp_path):
    for env in PRODUCTION:
        with pytest.raises(RuntimeError):
            demo_matches({**env, **ON})
        assert not demo_matches(env)
    assert demo_matches({**PREVIEW, **ON}) and not demo_matches(PREVIEW)
    assert demo_matches({"CAUSEMATCH_ENV": "development", **ON})
    real = {k: "x" for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
                             "TWILIO_VERIFY_SID", "TWILIO_FROM_NUMBER",
                             "EMAIL_API_KEY", "EMAIL_FROM")}  # fmt: skip
    r = _start(tmp_path, CAUSEMATCH_ENV="production", CAUSEMATCH_FAKE_SMS="",
               CAUSEMATCH_FAKE_EMAIL="", **real, **ON)  # fmt: skip
    assert r.returncode != 0 and "CAUSEMATCH_DEMO_MATCHES=1 needs" in r.stderr


@pytest.fixture
def demo(preview, monkeypatch):
    """A preview with the demo's matches on, seeded with the invented orgs."""
    monkeypatch.setenv("CAUSEMATCH_DEMO_MATCHES", "1")
    _empty()
    return demo_seed.seed_preview(None) or demo_seed


def as_demo_volunteer():
    c = TestClient(app, headers={"Authorization": basic()})
    r = c.post("/login/demo", follow_redirects=False)
    assert r.headers["location"] == "/deck"
    (c.uid,) = [
        p.id
        for p in profiles(order_by="id")
        if (p.phone or "").startswith(data.DEMO_PHONE_PREFIX)
    ][-1:]
    return c


def test_each_demo_visitor_gets_their_own_sam(demo):
    a, b = as_demo_volunteer(), as_demo_volunteer()
    assert a.uid != b.uid
    assert profiles[a.uid].display_name == profiles[b.uid].display_name == "Sam"
    first = data.deck(a.uid, 1)[0]
    assert first["urgent"]  # the urgent call is still the first card
    before = [c["id"] for c in data.deck(b.uid, 50)]
    swiped = swipes.count_where("volunteer_id = ?", [a.uid])
    a.post("/swipe", data={"opening_id": first["id"], "liked": "0"})
    second = data.deck(a.uid, 1)[0]["id"]
    a.post("/swipe", data={"opening_id": second, "liked": "1"})
    assert swipes.count_where("volunteer_id = ?", [a.uid]) == swiped + 2
    assert [c["id"] for c in data.deck(b.uid, 50)] == before
    assert data.deck(b.uid, 1)[0]["id"] == first["id"]  # b's urgent card is still up


def test_a_new_demo_sam_has_one_match_and_a_full_deck(demo):
    uid = as_demo_volunteer().uid
    pat = data.coordinator_by_email(demo_seed.COORDINATOR[0])
    (m,) = matches(where="volunteer_id = ?", where_args=[uid])
    assert m.status == "accepted" and not messages(
        where="match_id = ?", where_args=[m.id]
    )
    assert openings[m.opening_id].org_id == data.coordinator_org_ids(pat)[0]
    (sh,) = shifts(where="match_id = ?", where_args=[m.id])
    assert sh.status == "completed" and sh.confirmed_minutes == sh.duration_minutes
    (seed_sam,) = profiles(where="phone = ?", where_args=[DEMO_PHONE])
    with pytest.raises(PermissionError):  # a demo copy's history only
        data.arrive_with_history(seed_sam.id, pat)
    deck = data.deck(uid, 200)
    # the invented path seeds the demo opening that needs the nonprofit's screening
    assert openings.count_where(
        "title = ? AND screening_required = 1", ["Help with Sunday food pickups"]
    )
    # the invented seed holds 7 openings, one of them now Sam's match (the real seed
    # dir holds more than 40)
    assert len(deck) >= 6 and deck[0]["urgent"]


def test_a_demo_visitor_gets_hours_and_a_certificate_in_one_visit(
    preview, seed_dir, monkeypatch
):
    monkeypatch.setenv("CAUSEMATCH_DEMO_MATCHES", "1")
    _empty()
    demo_seed.seed_preview(str(seed_dir))
    browser = TestClient(app, headers={"Authorization": basic()})
    r = browser.post("/login/demo", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/deck"
    assert "s a match!" not in browser.get("/deck").text.replace("&#x27;", "'")
    (uid,) = [p.id for p in profiles() if data.is_demo_volunteer(p.id)]
    # "I need proof of my volunteer hours"
    profiles.update(id=uid, verified_hours="only")
    hours_deck = data.deck(uid, 50)
    # the call, 4 more openings, and the seed's one from-home opening per cause
    assert len(hours_deck) == 5 + len(demo_seed.FIRST_DECK) and hours_deck[0]["urgent"]
    profiles.update(id=uid, verified_hours=None)
    history = browser.get("/me/hours").text
    assert demo_seed.CONFIRMING_ORG in history and "hours" in history
    org_id = orgs(where="name = ?", where_args=[demo_seed.CONFIRMING_ORG])[0].id
    r = browser.post(f"/hours/orgs/{org_id}/certificate", data={"period": "all"},
                     follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    page = browser.get(r.headers["location"]).text
    assert "Sam Lee" in page and demo_seed.CONFIRMING_ORG in page
    assert "Invented Pantry" not in page and "EIN" not in page  # nothing of the file's
    pdf = browser.get(r.headers["location"] + ".pdf")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")
    (cert,) = certificates()
    check = TestClient(app, headers={"Authorization": basic()}).get(f"/check/{cert.id}")
    assert "Genuine certificate" in check.text


def test_demo_copies_are_capped_and_the_oldest_is_reused(demo, monkeypatch):
    monkeypatch.setattr(data, "DEMO_COPIES", 2)
    (seed_sam,) = profiles(where="phone = ?", where_args=[DEMO_PHONE])
    a, b = (as_demo_volunteer().uid for _ in range(2))
    for uid in (a, b):
        data.swipe(uid, data.deck(uid, 2)[1]["id"], True)  # a match and a swipe each
        certificates.insert(id=f"cert-{uid}", volunteer_id=uid, org_id=1, minutes=60)
    c = as_demo_volunteer().uid
    phones = {p.id: p.phone for p in profiles() if p.id in (a, b, c)}
    assert set(phones) == {b, c} and phones[c] == f"{data.DEMO_PHONE_PREFIX}0000"
    for table, col in ((matches, "volunteer_id"), (swipes, "volunteer_id"),
                       (places, "user_id")):  # fmt: skip
        count = lambda uid, t=table, k=col: t.count_where(f"{k} = ?", [uid])
        assert count(a) == 0, table  # a's rows went with it
        assert count(seed_sam.id), table  # the seed's Sam keeps his
        assert count(b), table  # and so does the other copy
    assert [c.volunteer_id for c in certificates()] == [b]  # a's certificate went too


def test_without_the_switch_there_are_no_demo_copies(preview):
    _empty()
    demo_seed.seed_preview(None)
    (seed_sam,) = profiles(where="phone = ?", where_args=[DEMO_PHONE])
    c = TestClient(app, headers={"Authorization": basic()})
    assert c.post("/login/demo", follow_redirects=False).status_code == 403
    assert data.get_or_create_volunteer(DEMO_PHONE) == seed_sam.id
    assert not [
        p for p in profiles() if (p.phone or "").startswith(data.DEMO_PHONE_PREFIX)
    ]
    with pytest.raises(PermissionError):
        data.new_demo_volunteer()
    # the seed's Sam signs in with the emailed link instead (a preview shows it)
    page = c.post("/login/send", data={"email": demo_seed.ME_EMAIL}).text
    c.get(re.search(r"/login/verify\?token=[\w-]+", page)[0])
    assert (
        c.post("/login/verify", follow_redirects=False).headers["location"] == "/deck"
    )
    assert "Sam" in c.get("/profile").text


def test_the_demo_buttons_sign_in_each_role_in_one_tap(demo):
    assert demo_seed.COORDINATOR[0] == DEMO_COORDINATOR
    browser = TestClient(app, headers={"Authorization": basic()})
    page = browser.get("/login").text
    # each page offers its own role, below the sign-in itself
    assert "Try it as a nonprofit" not in page
    assert page.index("Email me a link") < page.index("Try it as a volunteer")
    org_page = browser.get("/org/login").text
    assert (
        "Try it as a nonprofit" in org_page and "Try it as a volunteer" not in org_page
    )
    before = {p.id for p in profiles()}
    r = browser.post("/login/demo", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/deck"
    (copy,) = [p for p in profiles() if p.id not in before]
    assert copy.phone.startswith(data.DEMO_PHONE_PREFIX) and copy.display_name == "Sam"
    assert "Last-minute" in browser.get("/deck").text  # signed in, on their own deck
    pat = TestClient(app, headers={"Authorization": basic()})
    r = pat.post("/org/login/demo", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/org"
    assert pat.get("/org/inbox").status_code == 200
    assert pat.get("/deck", follow_redirects=False).headers["location"] == "/org"
    # a POST from another site is refused, like any form here
    evil = {"Authorization": basic(), "Origin": "https://evil.example"}
    assert TestClient(app, headers=evil).post("/login/demo").status_code == 403


def test_try_it_as_an_admin_approves_the_seeded_claim_without_propublica(
    demo, monkeypatch
):
    """The presenter's admin flow: one tap to the demo admin, the seeded claim on Claims,
    and approving it makes the invented org and its coordinator, with nothing sent."""
    import app.routes.admin as admin_routes

    def no_lookup(*_):
        raise AssertionError("approving the seeded claim asked ProPublica")

    monkeypatch.setattr(admin_routes, "import_ein", no_lookup)
    assert demo_seed.ADMIN[0] == DEMO_ADMIN
    name, ein = demo_seed.CLAIM_ORG
    (garden,) = orgs(where="name = ?", where_args=[name])
    assert garden.ein == ein and not garden.verified_at  # in no deck before approval
    assert not openings(where="org_id = ?", where_args=[garden.id])
    browser = TestClient(app, headers={"Authorization": basic()})
    assert "Try it as an admin" not in browser.get("/login").text
    assert "Try it as an admin" in browser.get("/org/login").text
    r = browser.post("/org/login/demo-admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    assert browser.get("/admin/metrics").status_code == 200
    page = browser.get("/admin/claims").text
    assert name in page and demo_seed.CLAIMANT[1] in page
    (claim_id,) = re.findall(r"/admin/claims/(\d+)/approve", page)
    r = browser.post(f"/admin/claims/{claim_id}/approve", follow_redirects=False)
    assert r.headers["location"] == "/admin/claims?done=approved"
    jordan = data.coordinator_by_email(demo_seed.CLAIMANT[0])
    assert (
        data.coordinator_org_ids(jordan) == [garden.id] and orgs[garden.id].verified_at
    )
    to, subject, _ = notify.get_emailer().sent[-1]
    assert to == demo_seed.CLAIMANT[0] and subject == "You're approved on Causematch"


def test_in_a_demo_the_coordinator_sees_demo_people_only(demo):
    """Anyone can become the demo coordinator, so a tester who signed up with their own
    address never shows in its inbox; a demo copy's like does."""
    from app.auth import normalize_phone

    assert {normalize_phone(p) for p in (demo_seed.ME_PHONE, demo_seed.NO_PHOTO_PHONE)}
    assert normalize_phone(demo_seed.NO_PHOTO_PHONE) in data.DEMO_SEEDED_PHONES
    pat = data.coordinator_by_email(DEMO_COORDINATOR)
    tester = TestClient(app, headers={"Authorization": basic()})
    sign_in(tester, "(213) 555-0188")
    (real,) = profiles(where="phone = ?", where_args=["+12135550188"])
    profiles.update(id=real.id, display_name="Realtester", onboarded_at="2026-01-01",
                    heard_from="skipped")  # fmt: skip
    sam = as_demo_volunteer()
    first = demo_seed_first_opening(pat)
    org = orgs[first.org_id]
    fresh = data.create_opening(
        pat, org.id, title="Fresh", about="x", cause=json.loads(org.causes)[0],
        lat=org.lat, lon=org.lon, neighborhood="Sawtelle",
        starts_at=(datetime.now(data.LA) + timedelta(days=9)).strftime("%Y-%m-%dT10:00"),
        recurrence="weekly", slots=4, orientation_required="no", notes="",
        reply_channel="email",
    )  # fmt: skip
    (arrival,) = matches(where="volunteer_id = ?", where_args=[sam.uid])
    # the copy's arrival match shows to Pat as accepted
    assert arrival.id in {r["id"] for r in data.org_inbox(pat)["decided"]}
    before = data.org_pending_count(org.id)
    for c, uid in ((tester, real.id), (sam, sam.uid)):
        r = c.post("/swipe", data={"opening_id": fresh, "liked": "1"},
                   follow_redirects=False)  # fmt: skip
        assert r.status_code == 303, uid
    ids = {m.volunteer_id: m.id for m in matches(where="opening_id = ?",
                                                  where_args=[fresh])}  # fmt: skip
    pending = {r["id"] for r in data.org_inbox(pat)["pending"]}
    assert ids[sam.uid] in pending and ids[real.id] not in pending
    pat_page = TestClient(app, headers={"Authorization": basic()})
    pat_page.post("/org/login/demo")
    inbox = pat_page.get("/org/inbox").text
    assert "Realtester" not in inbox and "Sam" in inbox
    assert data.org_pending_count(org.id) == before + 1  # the copy only
    (m,) = matches(where="volunteer_id = ?", where_args=[real.id])
    with pytest.raises(PermissionError):  # nor accepted by id, so no chat or shift
        data.decide(pat, m.id, True)


def demo_seed_first_opening(coordinator):
    org_id = data.coordinator_org_ids(coordinator)[0]
    return openings(where="org_id = ? AND status = 'open'", where_args=[org_id],
                    order_by="id")[0]  # fmt: skip


def test_a_demo_makes_at_most_ten_copies_an_hour_per_address(demo):
    browser = TestClient(
        app, headers={"Authorization": basic()}, client=("198.51.100.80", 1)
    )
    codes = [browser.post("/login/demo", follow_redirects=False).status_code
             for _ in range(11)]  # fmt: skip
    assert codes == [303] * 10 + [429]
    other = TestClient(
        app, headers={"Authorization": basic()}, client=("198.51.100.81", 1)
    )
    assert other.post("/login/demo", follow_redirects=False).status_code == 303


def _like_a_team_card(client, uid):
    """Likes the first card a stand-in team runs, made long enough ago to be due."""
    card = next(
        c for c in data.deck(uid, 50)
        if not c["call_id"] and data.demo_team(openings[c["id"]].org_id)
    )  # fmt: skip
    client.post("/swipe", data={"opening_id": card["id"], "liked": "1"})
    (m,) = matches(
        where="volunteer_id = ? AND opening_id = ?", where_args=[uid, card["id"]]
    )
    assert m.status == "pending"  # not at once: a few seconds later
    early = (datetime.now(UTC) - data.DEMO_ACCEPT_AFTER).isoformat(timespec="seconds")
    matches.update(id=m.id, created_at=early)
    return m


def test_in_a_preview_a_demo_team_says_yes_with_a_welcome(demo):
    sam = as_demo_volunteer()
    m = _like_a_team_card(sam, sam.uid)
    page = sam.get("/deck").text
    assert "It&#x27;s a match!" in page or "It's a match!" in page
    assert f'href="/chat/{m.id}"' in page and matches[m.id].status == "accepted"
    (hi,) = messages(where="match_id = ?", where_args=[m.id])
    assert hi.body.startswith("Hi Sam! Thanks for signing up")


def test_in_a_preview_an_ordinary_volunteers_like_waits(user, demo):
    user.headers["Authorization"] = basic()
    uid = uid_of(user)
    m = _like_a_team_card(user, uid)
    assert "s a match!" not in user.get("/deck").text
    assert matches[m.id].status == "pending" and data.demo_accept_due(uid) == []


def _demo_opening_of_a_team(slots):
    """The first open opening of a demo team that a fresh demo copy can swipe on and that
    holds no accepted match yet: the seed gives its own volunteer accepted matches, and
    where they land depends on the date."""
    deck = {c["id"] for c in data.deck(as_demo_volunteer().uid, 200)}
    o = next(
        o for o in openings(where="status = 'open'", order_by="id")
        if data.demo_team(o.org_id) and o.id in deck
        and not matches.count_where("opening_id = ? AND status = 'accepted'", [o.id])
    )  # fmt: skip
    openings.update(id=o.id, slots=slots)
    return o


def test_five_likes_on_stand_in_openings_give_five_matches(demo):
    sam = as_demo_volunteer()
    liked = []
    for _ in range(5):
        card = next(
            c for c in data.deck(sam.uid, 50)
            if not c["call_id"] and data.demo_team(openings[c["id"]].org_id)
        )  # fmt: skip
        sam.post("/swipe", data={"opening_id": card["id"], "liked": "1"})
        liked.append(card["id"])
    early = (datetime.now(UTC) - data.DEMO_ACCEPT_AFTER).isoformat(timespec="seconds")
    mine = [  # Sam also arrives with an accepted match at Pat's, which this leaves be
        m for m in matches(where="volunteer_id = ?", where_args=[sam.uid])
        if m.opening_id in liked
    ]  # fmt: skip
    for m in mine:
        assert m.status == "pending"
        matches.update(id=m.id, created_at=early)
    assert "s a match!" in sam.get("/deck").text.replace("&#x27;", "'")
    assert len(mine) == 5
    assert {matches[m.id].status for m in mine} == {"accepted"}


def test_many_demo_copies_matching_one_opening_leave_it_open(demo):
    o = _demo_opening_of_a_team(slots=1)
    team = data.demo_team(o.org_id)
    for _ in range(4):
        uid = as_demo_volunteer().uid
        m = data.swipe(uid, o.id, True)
        data.decide(team, m.id, True)
    assert matches.count_where("opening_id = ? AND status = 'accepted'", [o.id]) == 4
    assert openings[o.id].status == "open"
    assert o.id in {c["id"] for c in data.deck(as_demo_volunteer().uid, 200)}


def test_outside_a_demo_every_accepted_match_fills_an_opening(user):
    o = openings(where="status = 'open'", order_by="id")[0]
    openings.update(id=o.id, slots=1)
    uid = uid_of(user)
    profiles.update(id=uid, phone=f"{data.DEMO_PHONE_PREFIX}9999")  # looks like a copy
    m = data.swipe(uid, o.id, True)
    matches.update(id=m.id, status="accepted")
    data._sync_fill(o.id)
    assert openings[o.id].status == "filled"


def test_outside_a_demo_decide_counts_a_copy_like_phone(user):
    """Outside a demo a copy-like phone's accepted match still takes the slot: the gate
    in _filling() is what lets copies through, and only in a demo."""
    o = openings(where="status = 'open'", order_by="id")[0]
    openings.update(id=o.id, slots=1)
    pending = data.swipe(uid_of(user), o.id, True)  # before it fills
    copy = profiles.insert(
        Profile(
            role="volunteer",
            phone=f"{data.DEMO_PHONE_PREFIX}9999",
            created_at=db_now(),
        )
    ).id
    matches.insert(
        Match(
            opening_id=o.id, volunteer_id=copy, status="accepted", created_at=db_now()
        )
    )
    team = data.add_coordinator("boss@example.org", o.org_id, name="Boss")
    with pytest.raises(ValueError, match="no slots left"):
        data.decide(team, pending.id, True)


def test_in_a_demo_copies_never_fill_pats_side_or_the_urgent_card(demo):
    pat = data.coordinator_by_email(DEMO_COORDINATOR)
    row = next(r for r in data.org_inbox(pat)["pending"])
    o = openings[matches[row["id"]].opening_id]
    accepted = data.opening_counts(pat)[o.id]["accepted"]
    openings.update(id=o.id, slots=accepted + 1)  # one real spot left
    for _ in range(3):  # copies accepted on Pat's opening
        uid = as_demo_volunteer().uid
        # a copy arrives accepted at Pat's first opening
        assert data.swipe(uid, o.id, True).status == "accepted"
    assert openings[o.id].status == "open"
    assert data.opening_counts(pat)[o.id]["accepted"] == accepted
    inbox = {r["id"]: r for r in data.org_inbox(pat)["pending"]}
    assert not inbox[row["id"]]["full"]
    assert data.open_spots(pat, o.id) == 1
    starts = (datetime.now(data.LA) + timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M")
    data.post_urgent_call(pat, o.id, starts, 1, False)  # still available
    data.decide(pat, row["id"], True)  # the seeded waiting volunteer is accepted
    assert openings[o.id].status == "filled"


def test_the_urgent_card_stays_first_for_every_copy(demo):
    for _ in range(4):
        sam = as_demo_volunteer()
        card = data.deck(sam.uid, 1)[0]
        assert card["urgent"]
        data.swipe(sam.uid, card["id"], True, call_id=card["call_id"])


# --- the deploy ----------------------------------------------------------------------


def test_the_preview_seed_stays_out_of_git_but_goes_to_cloud_build():
    r = subprocess.run(
        ["git", "-C", str(ROOT), "check-ignore", "-q", "preview-seed/orgs.json"],
        check=False,
        timeout=30,
    )
    assert r.returncode == 0  # ignored
    tracked = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "preview-seed"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert tracked.stdout == ""
    rules = (ROOT / ".gcloudignore").read_text().splitlines()
    assert rules.index("#!include:.gitignore") < rules.index("!preview-seed/")


def _chat_bodies(match_id):
    return [
        m.body
        for m in messages(where="match_id = ?", where_args=[match_id], order_by="id")
    ]


def test_a_stand_in_org_answers_a_demo_copys_first_message_once(demo):
    sam = as_demo_volunteer()
    m = _like_a_team_card(sam, sam.uid)
    sam.get("/deck")  # the demo team says yes, with its welcome
    assert len(_chat_bodies(m.id)) == 1
    sam.post(f"/chat/{m.id}/send", data={"msg": "Can I bring a friend?"})
    first = data._first_name(profiles[sam.uid].display_name)
    assert _chat_bodies(m.id)[1:] == [
        "Can I bring a friend?",
        f"Thanks, {first}! We're looking forward to it. See you there.",
    ]
    sam.post(f"/chat/{m.id}/send", data={"msg": "Thanks!"})
    assert _chat_bodies(m.id)[-1] == "Thanks!" and len(_chat_bodies(m.id)) == 4


def test_pats_org_and_real_volunteers_get_no_stand_in_reply(demo):
    sam = as_demo_volunteer()
    (m,) = matches(where="volunteer_id = ?", where_args=[sam.uid])  # accepted at Pat's
    assert not data.demo_team(openings[m.opening_id].org_id)
    sam.post(f"/chat/{m.id}/send", data={"msg": "Hello"})
    assert _chat_bodies(m.id) == ["Hello"]


def test_no_stand_in_reply_outside_demo_mode(demo, monkeypatch):
    sam = as_demo_volunteer()
    m = _like_a_team_card(sam, sam.uid)
    sam.get("/deck")
    monkeypatch.delenv("CAUSEMATCH_DEMO_MATCHES")
    sam.post(f"/chat/{m.id}/send", data={"msg": "Hi"})
    assert _chat_bodies(m.id)[-1] == "Hi" and len(_chat_bodies(m.id)) == 2


def test_a_real_volunteer_gets_no_stand_in_reply_in_demo_mode(user, demo):
    user.headers["Authorization"] = basic()
    o = next(
        o for o in openings(where="status = 'open'", order_by="id")
        if data.demo_team(o.org_id)
    )  # fmt: skip
    m = matches.insert(
        volunteer_id=uid_of(user), opening_id=o.id, status="accepted",
        created_at="2030-01-01T00:00:00+00:00",
    )  # fmt: skip
    data.send_message(uid_of(user), m.id, "Hello")
    assert data.demo_reply(uid_of(user), m.id) is None
    assert _chat_bodies(m.id) == ["Hello"]


def test_a_failing_stand_in_reply_leaves_the_message_delivered(demo, monkeypatch):
    sam = as_demo_volunteer()
    m = _like_a_team_card(sam, sam.uid)
    sam.get("/deck")

    def boom(*a):
        raise RuntimeError("down")

    monkeypatch.setattr(data, "demo_reply", boom)
    r = sam.post(f"/chat/{m.id}/send", data={"msg": "Hi"}, follow_redirects=False)
    assert r.status_code == 303 and _chat_bodies(m.id)[-1] == "Hi"


# --- "Reset demo data" ------------------------------------------------------------------


@pytest.fixture
def reset_routes(monkeypatch):
    """What main.py does on a preview: the reset's routes and its data function."""
    import app.routes.admin as admin_routes

    saved = list(app.routes)
    monkeypatch.setattr(admin_routes, "reset_demo", demo_seed.reset_preview)
    admin_routes.preview_ar.to_app(app)
    yield
    app.routes[:] = saved


def _demo_admin():
    browser = TestClient(app, headers={"Authorization": basic()})
    r = browser.post("/org/login/demo-admin", follow_redirects=False)
    assert r.headers["location"] == "/admin"
    return browser


def test_reset_demo_data_puts_the_preview_back_to_its_seed(demo, reset_routes):
    seeded = sorted(o.name for o in orgs())
    sam = as_demo_volunteer()
    card = data.deck(sam.uid, 1)[0]
    sam.post("/swipe", data={"opening_id": card["id"], "liked": "1"})
    assert swipes(where="volunteer_id = ?", where_args=[sam.uid])
    (call,) = urgent_calls()
    urgent_calls.update(id=call.id, starts_at="2026-01-02T09:00")  # gone stale
    old = max(p.id for p in profiles())
    admin = _demo_admin()
    pat = TestClient(app, headers={"Authorization": basic()})
    pat.post("/org/login/demo")
    epoch = data.session_epoch()  # every demo button's session carries it
    assert all(_epoch_of(c) == epoch for c in (sam, pat, admin))
    assert 'href="/admin/reset"' in admin.get("/admin").text
    assert "be undone." in admin.get("/admin/reset").text
    r = admin.post("/admin/reset", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/org/login"
    assert not swipes(where="volunteer_id = ?", where_args=[sam.uid])  # the like
    assert sorted(o.name for o in orgs()) == seeded
    (claim,) = claim_requests(where="status = 'pending'")
    assert claim.org_name == demo_seed.CLAIM_ORG[0]
    (call,) = urgent_calls()
    assert call.starts_at > datetime.now(demo_seed.LA).strftime("%Y-%m-%dT%H:%M")
    # new profiles never take an old id, so every old session is signed out
    assert min(p.id for p in profiles()) > old
    assert admin.get("/admin", follow_redirects=False).headers["location"] == (
        "/org/login"
    )
    assert sam.get("/deck", follow_redirects=False).headers["location"] == "/login"
    # a cold start numbers profiles from 1 again: the old epoch alone signs sam out of
    # whoever has an id now. The cookie names that profile in full (uid, sv and its
    # created_at), so only the epoch differs, however many seconds the reset took
    assert data.session_epoch() != epoch
    now = profiles(where="role = 'volunteer' AND onboarded_at IS NOT NULL")[0]
    theirs = {"uid": now.id, "sv": now.session_version or 1, "pc": now.created_at}
    resign(sam, **theirs)
    assert sam.get("/deck", follow_redirects=False).headers["location"] == "/login"
    resign(sam, **theirs, ep=data.session_epoch())
    assert sam.get("/deck", follow_redirects=False).status_code == 200  # the control
    assert _epoch_of(_demo_admin()) == data.session_epoch()  # the admin's one tap back


def _epoch_of(client):
    raw = client.cookies.get(APP_COOKIE).split(".")[0]
    return json.loads(base64.b64decode(raw + "=="))["ep"]


def test_outside_a_preview_reset_demo_data_is_not_found(request, monkeypatch):
    admin = admin_client()
    for env in ("test", "production"):
        monkeypatch.setenv("CAUSEMATCH_ENV", env)
        # main.py added no reset route: this app started outside a preview
        assert admin.get("/admin/reset").status_code == 404
        assert admin.post("/admin/reset").status_code == 404
    request.getfixturevalue("reset_routes")  # as if a deploy added them by mistake
    before = {o.id for o in orgs()}
    assert admin.get("/admin/reset").status_code == 404
    assert admin.post("/admin/reset").status_code == 404
    assert "/admin/reset" not in admin.get("/admin").text
    with pytest.raises(RuntimeError, match="preview only"):
        demo_seed.reset_preview()
    assert {o.id for o in orgs()} == before
    assert admin.get("/admin", follow_redirects=False).status_code == 200


def test_only_an_admin_resets_demo_data(demo, reset_routes):
    sam = as_demo_volunteer()
    pat = TestClient(app, headers={"Authorization": basic()})
    pat.post("/org/login/demo")
    admin = _demo_admin()
    before = {p.id for p in profiles()}
    assert sam.get("/admin/reset").status_code == 403
    assert sam.post("/admin/reset").status_code == 403
    assert pat.post("/admin/reset", follow_redirects=False).headers["location"] == (
        "/org"
    )
    nobody = TestClient(app, headers={"Authorization": basic()})
    r = nobody.post("/admin/reset", follow_redirects=False)
    assert r.headers["location"] == "/org/login"
    # the admin's own button, pressed from another site
    evil = admin.post("/admin/reset", headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    assert {p.id for p in profiles()} == before


def _rows():
    return {o.id for o in orgs()}, {p.id for p in profiles()}


def _refuses_reset(monkeypatch, **env):
    """With env set, reset_preview raises before deleting a row. seed_preview is a no-op
    here, so a reset that got past its guards would leave the orgs and profiles empty."""
    monkeypatch.setattr(demo_seed, "seed_preview", lambda seed_dir=None: None)
    data.add_admin("boss@example.org", "Boss Person")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    before = _rows()
    assert all(before)
    with pytest.raises(RuntimeError, match="^reset_preview runs"):
        demo_seed.reset_preview()
    assert _rows() == before


def test_reset_preview_in_production_deletes_nothing(monkeypatch):
    _refuses_reset(monkeypatch, CAUSEMATCH_ENV="production")


def test_reset_preview_on_a_replicated_database_deletes_nothing(preview, monkeypatch):
    """Production switched to CAUSEMATCH_ENV=preview keeps its LITESTREAM_BUCKET, and its
    database Litestream's tables."""
    _refuses_reset(monkeypatch, LITESTREAM_BUCKET="b")
    monkeypatch.delenv("LITESTREAM_BUCKET")
    db.conn.execute(
        "CREATE TABLE _litestream_seq (id INTEGER PRIMARY KEY, seq INTEGER)"
    )
    try:
        _refuses_reset(monkeypatch)
    finally:
        db.conn.execute("DROP TABLE _litestream_seq")


# whether main.py added the reset's route and bound reset_demo
REGISTERED = (
    "import main; from app.routes import admin; "
    "paths = {getattr(r, 'path', '') for r in main.app.routes}; "
    "print('/admin/reset' in paths, admin.reset_demo is not None, "
    "'/admin/outbox' in paths)"
)


def test_only_a_preview_starts_with_reset_demo_data(tmp_path):
    production = {
        "CAUSEMATCH_ENV": "production",
        "CAUSEMATCH_FAKE_SMS": None,
        "CAUSEMATCH_FAKE_EMAIL": None,
        "EMAIL_API_KEY": "x",
        "EMAIL_FROM": "hello@causematch.test",
    }
    development = {"CAUSEMATCH_ENV": "development", "K_SERVICE": None}
    preview = {"CAUSEMATCH_ENV": "preview", "PREVIEW_PASSWORD": PASSWORD}
    for name, env, registered in (
        ("production", production, ["False", "False", "False"]),
        ("development", development, ["False", "False", "False"]),
        ("preview", preview, ["True", "True", "True"]),  # it sees a route that is there
    ):
        db_file = str(tmp_path / f"{name}.db")
        r = _start(tmp_path, REGISTERED, **env, CAUSEMATCH_DB=db_file)
        assert r.returncode == 0, r.stderr
        assert r.stdout.split() == registered, name


def test_a_second_reset_within_15_minutes_resets_nothing(demo, reset_routes, caplog):
    caplog.set_level("INFO", logger="causematch")
    admin = _demo_admin()
    assert "once every 15 minutes." in admin.get("/admin/reset").text
    assert admin.post("/admin/reset", follow_redirects=False).status_code == 303
    resets = [m for m in caplog.messages if "preview reset" in m]
    assert len(resets) == 1 and "testclient" not in resets[0]
    admin = _demo_admin()
    as_demo_volunteer()  # an account made since: a reset would remove it
    before = _rows()
    r = admin.post("/admin/reset", follow_redirects=False)
    assert r.status_code == 429 and "Too many tries" in r.text
    assert _rows() == before
    assert admin.get("/admin", follow_redirects=False).status_code == 200
    assert sum("preview reset" in m for m in caplog.messages) == 1


# --- the three roles with anyone's addresses ---------------------------------------


def test_every_role_rehearses_with_its_own_address(demo, reset_routes):
    """Staging: a new volunteer signs up by email, a new person claims a nonprofit, the
    admin approves it and reads the approval email on /admin/outbox, the new coordinator
    signs in with the claim's address and posts an opening, the volunteer likes it, the
    coordinator accepts and both chat. No demo address anywhere."""
    from conftest import FORM
    from test_openings import form

    # 1. a new volunteer, by email, through the confirm page and onboarding
    vol = browser()
    vol.get(_link(vol.post("/login/send", data={"email": "river@example.org"}).text))
    assert vol.post("/login/verify").url.path == "/onboarding"
    assert vol.post("/onboarding", data=FORM).url.path == "/deck"
    # 2. a new person claims an org nobody manages yet
    org = next(
        o for o in orgs()
        if o.ein and not db.q("SELECT 1 FROM org_member WHERE org_id = ?", [o.id])
    )  # fmt: skip
    claim = {"ein": org.ein, "org_name": org.name, "name": "Robin Claimer",
             "email": "robin@example.org", "authorized": "1"}  # fmt: skip
    assert "Request received" in browser().post("/org/claim", data=claim).text
    # 3. the admin approves it, and reads what was emailed
    admin = _demo_admin()
    (claim_id,) = [c.id for c in claim_requests(where="email = 'robin@example.org'")]
    r = admin.post(f"/admin/claims/{claim_id}/approve", follow_redirects=False)
    assert r.headers["location"] == "/admin/claims?done=approved"
    assert 'href="/admin/outbox"' in admin.get("/admin").text
    outbox = admin.get("/admin/outbox")
    assert outbox.headers["cache-control"] == "no-store"
    # a tester's address: masked, its kind, no subject or body (anyone can be admin)
    newest = outbox.text.split("Claim decision", 1)[1][:300]  # its card
    assert "To r***@e***.org" in newest and "not sent" in newest
    assert "robin@example.org" not in outbox.text and "approved on" not in outbox.text
    # 4. the new coordinator signs in with the claim's address and posts an opening
    robin = browser()
    page = robin.post("/org/login/send", data={"email": "robin@example.org"}).text
    robin.get(_link(page, "/org/login/verify"))
    assert robin.post("/org/login/verify").url.path == "/org"
    r = robin.post("/org/openings/new", data=form(org.id), follow_redirects=False)
    assert r.status_code == 303
    (opening,) = openings(where="org_id = ?", where_args=[org.id])
    # 5. the volunteer likes it, the coordinator sees them and accepts, both chat
    vol.post("/swipe", data={"opening_id": opening.id, "liked": "1"})
    (m,) = matches(where="opening_id = ?", where_args=[opening.id])
    assert not m.org_blind and "Sam" in robin.get("/org/inbox").text
    r = robin.post(f"/org/matches/{m.id}/decide", data={"decision": "accept"})
    assert r.status_code == 200 and matches[m.id].status == "accepted"
    vol.post(f"/chat/{m.id}/send", data={"msg": "Hi, see you Saturday"})
    robin.post(f"/org/chat/{m.id}/send", data={"msg": "Great, thank you"})
    assert _chat_bodies(m.id)[-2:] == ["Hi, see you Saturday", "Great, thank you"]
    # a reset empties the outbox with the rest
    assert admin.post("/admin/reset", follow_redirects=False).status_code == 303
    assert notify.get_emailer().outbox == []


def test_only_an_admin_reads_the_outbox_and_bodies_stay_text(demo, reset_routes):
    notify.get_emailer().send(
        "x@demo.causematch.test", "Hello", "<script>alert(1)</script>"
    )
    page = _demo_admin().get("/admin/outbox").text
    assert (
        "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert" not in page
    )
    sam = as_demo_volunteer()
    assert sam.get("/admin/outbox").status_code == 403
    pat = TestClient(app, headers={"Authorization": basic()})
    pat.post("/org/login/demo")
    r = pat.get("/admin/outbox", follow_redirects=False)
    assert r.headers["location"] == "/org"
    assert _demo_admin().post("/admin/outbox").status_code in (404, 405)


def test_on_staging_a_team_is_all_demo_addresses_or_none(demo, reset_routes):
    """Anyone may sign in as a demo address: a demo-address claim on an org a tester
    manages (who would then see the testers' likes there), or the other way round, is
    refused on the admin page."""
    org = next(
        o for o in orgs()
        if o.ein and not db.q("SELECT 1 FROM org_member WHERE org_id = ?", [o.id])
    )  # fmt: skip
    data.add_coordinator("lee@example.org", org.id, "owner")
    data.submit_claim(org.ein, org.name, "Mallory", "mal@demo.causematch.test", "")
    (c,) = claim_requests(where="email = 'mal@demo.causematch.test'")
    admin = _demo_admin()
    page = admin.post(f"/admin/claims/{c.id}/approve", data={"confirm": "1"}).text
    assert "all demo addresses or none" in page
    assert data.coordinator_by_email("mal@demo.causematch.test") is None
    # and a tester's claim on a demo org (Pat's, given an EIN to claim it by)
    pats = data.coordinator_org_ids(data.coordinator_by_email(DEMO_COORDINATOR))[0]
    orgs.update(id=pats, ein="530196605")
    data.submit_claim("530196605", orgs[pats].name, "Lee", "lee2@example.org", "")
    (c,) = claim_requests(where="email = 'lee2@example.org'")
    page = admin.post(f"/admin/claims/{c.id}/approve", data={"confirm": "1"}).text
    assert "all demo addresses or none" in page


def _gate(client, next_path, password=PASSWORD):
    return client.post(
        "/__preview",
        data={"access": password, "next": next_path},
        follow_redirects=False,
    )


def test_an_emailed_link_survives_the_password_gate(preview):
    """A tester opens the emailed link on a device that never had the preview's link:
    the gate's page carries it through the password, the token unused."""
    asker = TestClient(app, headers={"Authorization": basic()})
    link = _link(asker.post("/login/send", data={"email": "river@example.org"}).text)
    phone = TestClient(app, base_url="https://testserver")  # another device, no cookie
    r = phone.get(link)
    assert r.status_code == 401 and PRIVATE in r.text
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "strict-origin"  # see the Origin: null test
    (carried,) = re.findall(r"name='next' value='([^']+)'", r.text)
    assert html.unescape(carried) == link
    assert _gate(phone, "/", "w" * 20).status_code == 401  # a wrong password: no way in
    r = _gate(phone, html.unescape(carried))
    assert r.status_code == 303 and r.headers["location"] == link
    assert COOKIE in r.cookies
    phone.get(link)  # unused by the gate: the confirm page, then onboarding
    r = phone.post("/login/verify", follow_redirects=False)
    assert r.headers["location"] == "/onboarding"


@pytest.mark.parametrize(
    "bad",
    [
        "//evil.example",
        "https://evil.example",
        "/\\evil",
        "/x\r\nSet-Cookie: a=b",
        "/__preview",
        "/__preview?next=/x",
    ],
)
def test_the_gate_carries_only_a_path_here(preview, bad):
    """Never an open redirect, nor reflected unescaped: any other next lands on /."""
    client = TestClient(app, base_url="https://testserver")
    r = _gate(client, bad)
    assert r.status_code == 303 and r.headers["location"] == "/"
    # the link's own query stays the page's (an app's ?next=), never a place to go
    r = client.get(
        "/", params={"access": PASSWORD, "next": bad}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"].startswith("/?next=")
    assert security.local_path(r.headers["location"])
    # the page carries its own path and query back, quoted: still a path here
    page = TestClient(app).get("/x", params={"access": "w" * 20, "next": bad}).text
    (carried,) = re.findall(r"name='next' value='([^']*)'", page)
    assert security.local_path(html.unescape(carried)).startswith("/x?next=")
    assert "\r" not in page and "Set-Cookie:" not in page


def test_the_gate_forms_post_needs_the_sites_origin(preview):
    """Why the gate page is strict-origin, not no-referrer: under no-referrer a browser
    posts its form with "Origin: null", and Guard refuses that like any foreign site."""
    client = TestClient(app, base_url="https://testserver")
    r = client.post(
        "/__preview",
        data={"access": PASSWORD, "next": "/"},
        headers={"Origin": "null"},
        follow_redirects=False,
    )
    assert r.status_code == 403 and COOKIE not in r.cookies
    assert _gate(client, "/").status_code == 303  # its own Origin: let in


def test_the_gate_form_is_slowed_and_takes_only_a_small_post(preview):
    """Ten wrong passwords, then 429 even for the right one. A post from another site is
    never weighed, and a big body is refused before the password is read."""
    client = TestClient(app, base_url="https://testserver")
    cross = client.post(
        "/__preview",
        data={"access": PASSWORD, "next": "/"},
        headers={"Sec-Fetch-Site": "cross-site"},
        follow_redirects=False,
    )
    assert cross.status_code == 401 and "name='access'" not in cross.text
    assert not counted() and COOKIE not in cross.cookies
    big = {"access": PASSWORD, "next": "/" + "x" * security.GATE_BODY_MAX}
    r = client.post("/__preview", data=big, follow_redirects=False)
    assert r.status_code == 400 and COOKIE not in r.cookies
    for _ in range(10):
        assert _gate(client, "/", "w" * 20).status_code == 401
    assert _gate(client, "/", "w" * 20).status_code == 429
    assert _gate(client, "/").status_code == 429
