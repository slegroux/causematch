import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from app.forms import EMAIL

ROOT = Path(__file__).resolve().parent.parent
MIN_SECRET = 32  # characters, for every secret a production start requires
MIN_PREVIEW_PASSWORD = 16  # characters


def strong_secret(name, value, env):
    """value, unless production and it is shorter than MIN_SECRET."""
    if is_production(env) and len(value) < MIN_SECRET:
        raise RuntimeError(f"{name} must be at least {MIN_SECRET} random characters")
    return value


def is_production(env=os.environ):
    """Production's rules apply: CAUSEMATCH_ENV=production or preview, or Cloud Run
    (K_SERVICE), whatever CAUSEMATCH_ENV says. A preview is a production deploy behind a
    password: is_preview says what it may do on top."""
    return env.get("CAUSEMATCH_ENV") in ("production", "preview") or "K_SERVICE" in env


def is_preview(env=os.environ):
    """CAUSEMATCH_ENV=preview with a PREVIEW_PASSWORD of at least MIN_PREVIEW_PASSWORD
    characters: the password-protected demo deploy. On top of production's rules every
    request needs that password (security.PreviewGate), and fake SMS and email, the
    banner and the demo seed are allowed. Without the password it is not a preview, and
    require_env refuses to start."""
    return (
        env.get("CAUSEMATCH_ENV") == "preview"
        and len(env.get("PREVIEW_PASSWORD") or "") >= MIN_PREVIEW_PASSWORD
    )


def fakes_allowed(env=os.environ):
    """Fake SMS and email (every code 000000, links in the log): development, test and a
    preview; never production."""
    return is_dev(env) or is_preview(env)


def collect_phone(env=os.environ):
    """CAUSEMATCH_COLLECT_PHONE=1 offers the opt-in mobile number on Me (add-a-number, with a
    texted code). Off by default everywhere: for the beta the app asks volunteers for no
    phone number, and they are reached by email."""
    return env.get("CAUSEMATCH_COLLECT_PHONE") == "1"


def teens_on(env=os.environ):
    """CAUSEMATCH_TEENS=1 lets 14 to 17 year olds sign up with a parent's yes, and lets a
    nonprofit open an opening to them. Off by default everywhere, production included,
    until the under-18 rules are approved. Off only stops new ones: a student's account
    that exists keeps every limit (data.py never reads this to relax one), and can't like."""
    return env.get("CAUSEMATCH_TEENS") == "1"


def demo_matches(env=os.environ):
    """CAUSEMATCH_DEMO_MATCHES=1 (scripts/demo.py and the preview deploy set it): signing in
    with the demo number gives each visitor a fresh copy of the demo volunteer, and an org
    run by a stand-in demo coordinator says yes to a like a few seconds later
    (data.demo_accept_due). Allowed where the fakes are (development, test, a preview);
    anywhere else it raises, so production with it set refuses to start (main.py)."""
    if env.get("CAUSEMATCH_DEMO_MATCHES") != "1":
        return False
    if not fakes_allowed(env):
        raise RuntimeError(
            "CAUSEMATCH_DEMO_MATCHES=1 needs CAUSEMATCH_ENV=development, test or preview"
        )
    return True


# The demo volunteer's number (app/demo_seed.py ME_PHONE, "(310) 555-0100"), E.164, which
# "Try it as a volunteer" copies, and the demo coordinator's and admin's addresses
# (demo_seed.COORDINATOR and ADMIN)
DEMO_PHONE = "+13105550100"
DEMO_COORDINATOR = "pat@demo.causematch.test"
DEMO_ADMIN = "ada@demo.causematch.test"
# What a preview lets sign in: the demo seed's addresses (the demo coordinator and admin,
# and the stand-in coordinators at data.DEMO_TEAM_DOMAIN) and the fictional numbers
# 555-0100 to 555-0199, in any area code (the seed's are (310) 555-0100 to 0103)
DEMO_DOMAINS = ("@demo.causematch.test", "@team.demo.causematch.test")
DEMO_NUMBER = re.compile(r"\+1[2-9][0-9]{2}55501[0-9]{2}")


def demo_address(email):
    """An address on the demo seed's domains: on a preview, the only ones the on-page
    sign-in link and the fake Google and Apple page sign in."""
    return email.lower().endswith(DEMO_DOMAINS)


def demo_number(e164):
    """A fictional 555-01xx number, in E.164: on a preview, the only ones that get a
    (fake) code."""
    return bool(DEMO_NUMBER.fullmatch(e164))


def is_dev(env=os.environ):
    """Development is something you declare; an unset environment is not development."""
    return env.get("CAUSEMATCH_ENV") in ("development", "test") and not is_production(
        env
    )


def public_base_url(env=os.environ):
    """Origin used in emailed links. Always configured, never taken from a request."""
    url = (env.get("PUBLIC_BASE_URL") or "").rstrip("/")
    if not url:
        if is_dev(env):
            return "http://localhost:5001"
        raise RuntimeError("PUBLIC_BASE_URL must be set (e.g. https://causematch.org)")
    if not url.startswith(("https://", "http://")) or (
        is_production(env) and not url.startswith("https://")
    ):
        raise RuntimeError("PUBLIC_BASE_URL must be an https:// origin in production")
    u = urlsplit(url)
    if u.path or u.query or u.fragment:
        raise RuntimeError("PUBLIC_BASE_URL must be an origin only: no path or query")
    return url


def require_env(env=os.environ):
    """Refuse to start unless CAUSEMATCH_ENV is declared (Cloud Run counts as production),
    or when a preview has no strong PREVIEW_PASSWORD, or replicates (LITESTREAM_BUCKET):
    its admin may wipe its database (demo_seed.reset_preview), as entrypoint.sh refuses."""
    if env.get("CAUSEMATCH_ENV") == "preview":
        if env.get("LITESTREAM_BUCKET"):
            raise RuntimeError("a preview never replicates: unset LITESTREAM_BUCKET")
        if not is_preview(env):
            raise RuntimeError(
                f"PREVIEW_PASSWORD must be at least {MIN_PREVIEW_PASSWORD} characters "
                "for CAUSEMATCH_ENV=preview"
            )
        return
    if "K_SERVICE" in env:
        return
    if env.get("CAUSEMATCH_ENV") not in ("development", "test", "production"):
        raise RuntimeError(
            "CAUSEMATCH_ENV must be set to development, test, preview or production"
        )


def require_volunteer_sign_in(env=os.environ):
    """Refuse a production start where volunteers would have no way in: the emailed link
    (Resend or SMTP, or the fake on a preview), Google or Apple must be configured. Each
    one alone is enough. Twilio plays no part: a number is never a way in."""
    if not is_production(env):
        return
    resend = bool(env.get("EMAIL_API_KEY") and env.get("EMAIL_FROM"))
    # the fake counts here; notify.make_emailer refuses it where fakes aren't allowed
    fake = env.get("CAUSEMATCH_FAKE_EMAIL") == "1"
    email = resend or fake or smtp(env) is not None
    if not (email or google_oauth(env) or apple_oauth(env)):
        raise RuntimeError(
            "No volunteer sign-in is configured: set email (EMAIL_API_KEY, EMAIL_FROM, "
            "or SMTP_USERNAME, SMTP_PASSWORD), Google (GOOGLE_CLIENT_ID, "
            "GOOGLE_CLIENT_SECRET) or Apple (APPLE_*)"
        )


def tasks_token(env=os.environ):
    """Bearer token for the scheduler's /tasks/* calls. Required in production; elsewhere
    "" means those calls are always refused."""
    token = env.get("TASKS_TOKEN") or ""
    if not token and is_production(env):
        raise RuntimeError("TASKS_TOKEN must be set in production")
    return strong_secret("TASKS_TOKEN", token, env)


def contact_email(env=os.environ):
    """Where the privacy page tells people to write. Required in production."""
    addr = (env.get("CONTACT_EMAIL") or "").strip()
    if not addr:
        if is_dev(env):
            return "hello@causematch.test"
        raise RuntimeError("CONTACT_EMAIL must be set (the address on /privacy)")
    return addr


def admin_emails(env=os.environ):
    """ADMIN_EMAILS, comma-separated: the addresses startup makes admins (data.add_admins),
    lowercased, each a bare address as /login takes it. [] when unset or empty. Production
    and preview only, which have no shell for scripts/add_admin.py; anywhere else it refuses
    to start, so an address exported from a deploy shell never adds admins to a local or
    test database unnoticed."""
    addrs = [a.strip() for a in (env.get("ADMIN_EMAILS") or "").split(",") if a.strip()]
    if not addrs:
        return []
    if not is_production(env):
        raise RuntimeError(
            "ADMIN_EMAILS is for production and preview: locally use scripts/add_admin.py"
        )
    if not all(len(a) <= 254 and a.isascii() and EMAIL.fullmatch(a) for a in addrs):
        raise RuntimeError("ADMIN_EMAILS must be bare addresses separated by commas")
    return list(dict.fromkeys(a.lower() for a in addrs))


def phone_hash_key(env=os.environ):
    """Key for the hash kept of a deleted account's phone (see data.delete_account). Required
    in production; losing or changing it only means old blocks stop following a number."""
    key = env.get("PHONE_HASH_KEY") or ""
    if not key:
        if is_dev(env):
            return "dev-only-phone-hash-key"
        raise RuntimeError("PHONE_HASH_KEY must be set (any long random string)")
    return strong_secret("PHONE_HASH_KEY", key, env)


def certificate_key(env=os.environ):
    """Key that signs volunteers' hour certificates (app/signing.py). Required in production;
    changing it makes every certificate issued before read as not genuine."""
    key = env.get("CERTIFICATE_KEY") or ""
    if not key:
        if is_dev(env):
            return "dev-only-certificate-key"
        raise RuntimeError("CERTIFICATE_KEY must be set (any long random string)")
    return strong_secret("CERTIFICATE_KEY", key, env)


def google_oauth(env=os.environ):
    """(client id, client secret) of the Google OAuth client, or None when neither is set:
    then there is no Google button. One without the other refuses to start."""
    client_id = (env.get("GOOGLE_CLIENT_ID") or "").strip()
    secret = (env.get("GOOGLE_CLIENT_SECRET") or "").strip()
    if not client_id and not secret:
        return None
    if not (client_id and secret):
        raise RuntimeError(
            "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set together"
        )
    return client_id, strong_secret("GOOGLE_CLIENT_SECRET", secret, env)


APPLE_VARS = ("APPLE_CLIENT_ID", "APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY")


def apple_oauth(env=os.environ):
    """(Services ID, team id, key id, private key PEM) for Sign in with Apple, or None when
    none is set: then there is no Apple button. Some but not all refuses to start. A key
    stored with literal "\\n" sequences (as Secret Manager values often are) gets its
    newlines back."""
    values = [(env.get(k) or "").strip() for k in APPLE_VARS]
    if not any(values):
        return None
    if missing := [k for k, v in zip(APPLE_VARS, values) if not v]:
        raise RuntimeError(f"Sign in with Apple needs all four APPLE_* set: {missing}")
    client_id, team_id, key_id, pem = values
    return client_id, team_id, key_id, pem.replace("\\n", "\n")


SMTP_VARS = ("SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD")
SMTP_TLS_PORT = 465  # TLS from the first byte; any other port upgrades with STARTTLS
MIN_SMTP_PASSWORD = 16  # characters in production: a Gmail app password is 16 letters


def smtp(env=os.environ):
    """(host, port, username, password, sender) for email over SMTP (a Gmail account and
    its app password, for the beta), or None when no SMTP_* is set. SMTP_HOST defaults
    to smtp.gmail.com and SMTP_PORT to 587; sender is EMAIL_FROM, else the username, since
    Gmail rewrites From to the account signed in. Some set without both the username and
    password refuses to start. There is no plain SMTP: notify.SMTPEmailer always uses
    TLS. The password is a secret, but MIN_SECRET doesn't fit an app password: production
    asks for MIN_SMTP_PASSWORD."""
    values = [(env.get(k) or "").strip() for k in SMTP_VARS]
    if not any(values):
        return None
    host, port, username, password = values
    # Gmail shows an app password in four groups, and it has no spaces of its own. This
    # assumes every SMTP password is one: another provider's with a space would break.
    password = "".join(password.split())
    if not (username and password):
        raise RuntimeError(
            "SMTP is half configured: set SMTP_USERNAME and SMTP_PASSWORD, or none of "
            f"{', '.join(SMTP_VARS)}"
        )
    port = port or "587"
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise RuntimeError("SMTP_PORT must be a port number (587 or 465)")
    if is_production(env) and len(password) < MIN_SMTP_PASSWORD:
        raise RuntimeError(
            f"SMTP_PASSWORD must be at least {MIN_SMTP_PASSWORD} characters"
        )
    sender = (env.get("EMAIL_FROM") or "").strip() or username
    return host or "smtp.gmail.com", int(port), username, password, sender


# a free Gmail account may send to about 500 recipients a day: this keeps a margin
GMAIL_MAX_PER_DAY = 450


def smtp_max_per_day(env=os.environ):
    """The ceiling on emails sent over SMTP in any 24 hours, every kind together:
    SMTP_MAX_PER_DAY, default 400. Through smtp.gmail.com (the default host, in any
    case) it may not pass GMAIL_MAX_PER_DAY: Google may lock an account that goes over."""
    raw = (env.get("SMTP_MAX_PER_DAY") or "").strip() or "400"
    if not raw.isdigit() or int(raw) < 1:
        raise RuntimeError("SMTP_MAX_PER_DAY must be a positive whole number")
    host = (env.get("SMTP_HOST") or "").strip().lower() or "smtp.gmail.com"
    if host.rstrip(".") == "smtp.gmail.com" and int(raw) > GMAIL_MAX_PER_DAY:
        raise RuntimeError(
            f"SMTP_MAX_PER_DAY may be at most {GMAIL_MAX_PER_DAY} through smtp.gmail.com"
        )
    return int(raw)


def gmail_purge(env=os.environ):
    """GMAIL_PURGE=daily: the Gmail account's daily purge is installed (docs/OPERATIONS.md,
    Email through Gmail), so /privacy may say its copies go after a day. Unset: it says
    they stay. Anything else refuses to start."""
    raw = (env.get("GMAIL_PURGE") or "").strip().lower()
    if raw not in ("", "daily"):
        raise RuntimeError(
            "GMAIL_PURGE must be daily (once the purge is installed) or unset"
        )
    return raw == "daily"


def db_path(env=os.environ):
    """The SQLite file: CAUSEMATCH_DB, else data/causematch.db in the repo (not the cwd)."""
    return Path(env.get("CAUSEMATCH_DB") or ROOT / "data" / "causematch.db").resolve()


def trusted_proxy_hops(env=os.environ):
    """How many addresses the proxies in front of the app append to X-Forwarded-For; the
    client is the one that many places from the right (app/security.py, client_ip).

    0 (the default off Cloud Run) ignores the header and uses the socket peer. On Cloud Run
    it must be set, because the right value depends on what is in front: 1 for the plain
    *.run.app URL (Google's front end appends the client), 2 behind an external
    Application Load Balancer (it appends the client, then its own address). Too high a
    value lets a client choose its own address; too low makes every client one.
    """
    raw = (env.get("TRUSTED_PROXY_HOPS") or "").strip()
    if not raw:
        if "K_SERVICE" in env:
            raise RuntimeError(
                "TRUSTED_PROXY_HOPS must be set on Cloud Run: 1 for the run.app URL, "
                "2 behind an external load balancer"
            )
        return 0
    if not raw.isdigit():
        raise RuntimeError("TRUSTED_PROXY_HOPS must be a whole number (0, 1, 2, ...)")
    return int(raw)


def sms_ceilings(env=os.environ):
    """(per hour, per day): every text the app sends, codes and notifications together.
    SMS_MAX_PER_HOUR and SMS_MAX_PER_DAY; defaults 100 and 500."""
    out = []
    for name, default in (("SMS_MAX_PER_HOUR", 100), ("SMS_MAX_PER_DAY", 500)):
        raw = (env.get(name) or "").strip() or str(default)
        if not raw.isdigit() or int(raw) < 1:
            raise RuntimeError(f"{name} must be a positive whole number")
        out.append(int(raw))
    return tuple(out)


def demo_banner(env=os.environ):
    """CAUSEMATCH_DEMO_BANNER=1 (scripts/demo.py --seed-file, which loads real nonprofits
    with sample openings): every page says they are samples. Local demos and a preview
    (always on there) only: production refuses it, so a real deploy never shows sample
    openings as a demo."""
    if is_preview(env):
        return True
    if env.get("CAUSEMATCH_DEMO_BANNER") != "1":
        return False
    if is_production(env):
        raise RuntimeError("CAUSEMATCH_DEMO_BANNER is for local demos, not production")
    return True
