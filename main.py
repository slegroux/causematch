import logging
import os
from pathlib import Path

from fasthtml.common import Link, Meta, Script, fast_app, serve
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles

from app import counts, data, demo_seed, notify, oauth, security, ui
from app.auth import SESSION_MAX_AGE, beforeware, session_cookie, session_secret
from app.config import (
    admin_emails,
    certificate_key,
    contact_email,
    demo_banner,
    demo_matches,
    gmail_purge,
    is_preview,
    is_production,
    phone_hash_key,
    public_base_url,
    require_env,
    require_volunteer_sign_in,
    sms_ceilings,
    tasks_token,
    trusted_proxy_hops,
)
from app.routes import (
    admin,
    browse,
    chat,
    claim,
    deck,
    hours,
    matches,
    onboarding,
    org,
    org_auth,
    org_profile,
    photos,
    prefs,
    profile,
    pwa,
    safety,
    second_step,
    shifts,
    tasks,
    teens,
)
from app.routes import auth as auth_routes
from app.routes import oauth as oauth_routes
from app.routes.safety import not_found

require_env()  # an undeclared environment, or a preview without its password, never runs
require_volunteer_sign_in()  # ... nor production with no emailed link, Google or Apple
notify.get_verifier()  # ... or Twilio Verify is half set (unset: Me adds no number)
notify.get_emailer()  # ... or sign-in links (volunteers' and staff's)
notify.get_sms()  # ... or texts
oauth.enabled_providers()  # ... or Google is half set, Apple's key unreadable, or faked
tasks_token()  # ... or the scheduler can't call in
public_base_url()  # ... or links have no configured origin
contact_email()  # ... or the privacy page has no contact
admin_emails()  # ... or ADMIN_EMAILS is set outside production, or not addresses
phone_hash_key()  # ... or deleted accounts' blocks can't be kept
certificate_key()  # ... or hour certificates can't be signed
trusted_proxy_hops()  # ... or, on Cloud Run, rate limits can't tell clients apart
sms_ceilings()  # ... or the SMS ceiling is unreadable
gmail_purge()  # ... or what /privacy says of Gmail's copies is unreadable
demo_banner()  # ... or production was asked to show the demo banner
demo_matches()  # ... or production was asked to clone the demo volunteer and auto-accept
# uvicorn settings; the Procfile runs the same ones.
UVICORN = {
    "ws_max_size": 65536,  # bytes per websocket frame (default 16 MiB); a message is <= 2000 chars
    "limit_concurrency": 200,  # connections and open sockets; past it uvicorn answers 503
    "timeout_keep_alive": 15,
    "timeout_graceful_shutdown": 8,  # inside Cloud Run's 10 s after SIGTERM
    "proxy_headers": False,  # app/security.py reads X-Forwarded-For itself, only on Cloud Run
}
logging.getLogger("uvicorn.access").addFilter(security.RedactTokens())
# The app's own lines on stderr (Cloud Run collects it). CAUSEMATCH_LOG_LEVEL=DEBUG adds the
# hashed client key that the X-Forwarded-For check (TRUSTED_PROXY_HOPS) reads.
_log = logging.getLogger("causematch")
_log.setLevel(os.environ.get("CAUSEMATCH_LOG_LEVEL") or "INFO")
if not _log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    _log.addHandler(_handler)

app, rt = fast_app(
    before=(beforeware, security.throttle),
    # outside the session: covers every request. The preview's password, inside Guard so
    # its 401 carries the headers too.
    middleware=(
        Middleware(security.Guard),
        Middleware(security.PreviewGate),
        Middleware(counts.CountPages),  # anonymous daily totals (app/counts.py)
        Middleware(notify.RunAfter),  # notify.after's notices, once the response is out
    ),
    secret_key=session_secret(os.environ),
    session_cookie=session_cookie(),
    sess_https_only=is_production(),
    sess_path="/",
    same_site="lax",
    max_age=SESSION_MAX_AGE,
    on_shutdown=[counts.flush],  # what the last minute counted
    debug=False,  # no traceback pages; security.Guard serves a plain 500 in production
    title="Causematch",
    htmlkw={"lang": "en"},
    body_wrap=ui.body_wrap,  # the demo banner; each APIRouter passes it too
    exception_handlers={404: not_found},  # the shared look instead of a bare "404"
    # Self-hosted, pinned htmx. Not loaded: fasthtml's surreal@main, css-scope-inline@main,
    # pico@latest (unpinned CDN branches the app doesn't use) and fasthtml.js.
    htmx=False,
    surreal=False,
    pico=False,
    hdrs=(
        # htmx would otherwise inject its indicator styles inline, which the CSP forbids
        # Eval and script tags off too: the CSP blocks them already; nothing here uses them.
        Meta(
            name="htmx-config",
            content='{"includeIndicatorStyles": false, "allowEval": false, '
            '"allowScriptTags": false}',
        ),
        Script(src="/static/vendor/htmx-2.0.7.min.js"),
        Script(src="/static/vendor/htmx-ext-ws-2.0.4.min.js"),
        # MonsterUI's Theme.blue.headers(), self-hosted so the CSP allows only 'self': its
        # inline script and styles live in static/theme.js and static/theme.css, and the
        # Tailwind Play CDN is replaced by static/vendor/app.css (scripts/build_css.sh).
        # Not loaded: Franken UI's icon script (no UkIcon here).
        Script(src="/static/theme.js"),
        *[Link(rel="stylesheet", href=href) for href in security.STYLESHEETS],
        Script(type="module", src="/static/vendor/franken-ui-2.0.0/core.iife.js"),
        Link(rel="manifest", href="/static/manifest.webmanifest"),
        Link(rel="icon", href="/favicon.ico", sizes="any"),
        Link(rel="apple-touch-icon", href="/static/icons/apple-touch-icon.png"),
        Meta(name="theme-color", content="#FFF8F0"),  # static/theme.css: cream
        Meta(name="mobile-web-app-capable", content="yes"),
        Meta(name="apple-mobile-web-app-capable", content="yes"),
        Meta(name="apple-mobile-web-app-title", content="Causematch"),
        Script(src="/static/a2hs.js", defer=True),
    ),
)
# fast_app registers a catch-all that serves any file under the working directory
# (and, through an encoded "..", outside it). Drop it; only /static is served.
app.routes[:] = [
    r for r in app.routes if getattr(r, "path", "") != "/{fname:path}.{ext:static}"
]
# gzip for the static files only (daisyUI's CSS is 2.9 MB raw, 170 kB gzipped); pages stay
# uncompressed, so no secret is ever compressed next to reflected input.
app.mount(
    "/static",
    GZipMiddleware(
        StaticFiles(directory=Path(__file__).parent / "static"), minimum_size=1024
    ),
)
# the demo number's sign-in (config.demo_matches): set here, since no route imports the
# demo seed; it only runs while demo_matches() is on
auth_routes.demo_volunteer = demo_seed.demo_volunteer
for routes in (
    browse,
    auth_routes,
    oauth_routes,
    org_auth,
    claim,
    second_step,
    admin,
    onboarding,
    teens,
    deck,
    matches,
    chat,
    org,
    shifts,
    hours,
    safety,
    prefs,
    tasks,
    pwa,
    profile,
    photos,
    org_profile,
):
    routes.ar.to_app(app)
# invented orgs and openings: never in production
data.start(not is_production())
# after the migrations (app.db's import): the first admins, with no shell in production
data.add_admins(admin_emails())
# this database's session epoch, made now: a database that can't take the write stops
# the start here rather than failing the first sign-in
data.session_epoch()
if is_preview():  # the demo's orgs and people, reseeded at each cold start
    seed_dir = os.environ.get("PREVIEW_SEED_DIR")
    demo_seed.seed_preview(seed_dir)
    # ... and by the admin's "Reset demo data", whose routes exist on a preview only
    admin.reset_demo = lambda: demo_seed.reset_preview(seed_dir)
    admin.preview_ar.to_app(app)

if __name__ == "__main__":
    serve(**UVICORN)
