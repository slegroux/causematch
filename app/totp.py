"""An admin's second step: 6-digit authenticator codes (RFC 6238: SHA-1, 30 seconds) and
one-time recovery codes. Pure functions, no database.
"""

import base64
import hashlib
import hmac
import re
import secrets
import time
from urllib.parse import quote, urlencode

STEP = 30  # seconds a code is shown for
RECOVERY_CODES = 10


def new_secret():
    """160 random bits in base32, what an authenticator app stores."""
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret, step):
    """The code an authenticator shows during this step (unix time // STEP)."""
    mac = hmac.new(base64.b32decode(secret), step.to_bytes(8, "big"), hashlib.sha1)
    digest = mac.digest()
    at = digest[-1] & 15
    n = int.from_bytes(digest[at : at + 4], "big") & 0x7FFFFFFF
    return f"{n % 10**6:06d}"


def matching_step(secret, code, now=None):
    """The step this code belongs to: now's, or one either side (a slow clock, a code
    typed as it changed). None when it is none of theirs."""
    current = int(time.time() if now is None else now) // STEP
    for step in (current, current - 1, current + 1):
        if hmac.compare_digest(code_at(secret, step).encode(), code.encode()):
            return step
    return None


def clean(raw):
    """A typed code without spaces or dashes, upper case: "123 456", "abcd-efgh"."""
    return re.sub(r"[\s-]", "", raw or "")[:64].upper()


def is_recovery_code(raw):
    """Whether this has a recovery code's shape, genuine or not."""
    return re.fullmatch(r"[A-Z2-7]{16}", clean(raw)) is not None


def new_recovery_codes():
    """RECOVERY_CODES codes of 80 random bits each, in groups of four."""
    raw = [
        base64.b32encode(secrets.token_bytes(10)).decode()
        for _ in range(RECOVERY_CODES)
    ]
    return ["-".join(c[i : i + 4] for i in range(0, 16, 4)) for c in raw]


def uri(secret, account):
    """What the QR code holds: the otpauth link authenticator apps read."""
    return f"otpauth://totp/{quote(f'Causematch:{account}')}?" + urlencode(
        {"secret": secret, "issuer": "Causematch"}
    )
