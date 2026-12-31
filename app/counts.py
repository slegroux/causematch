"""Anonymous daily counts of how the service is used before an account exists, and how fast
its pages are: front page views, ZIP searches, sign-ups, and page times in three groups.

Only a day, a name from NAMES and a number are ever kept. No address, ZIP code, account,
browser or cookie goes in, so nothing here can say who, or that two views were one person.
Counts wait in memory and are written at most once a minute, after a response is out, and
when the server stops; a crash loses the last minute.
"""

import logging
import re
import threading
import time
from datetime import date, datetime, timedelta

import anyio

from app import data
from app.match import LA

log = logging.getLogger("causematch")

FRONT_PAGE = "front_page"
ZIP_SEARCH = "zip_search"
SIGN_UP = "sign_up"
QUICK, SLOW, VERY_SLOW = "page_quick", "page_slow", "page_very_slow"
NAMES = (FRONT_PAGE, ZIP_SEARCH, SIGN_UP, QUICK, SLOW, VERY_SLOW)
QUICK_S, SLOW_S = 0.5, 2.0  # seconds; over SLOW_S is very slow
FLUSH_S = 60
# Programs that say so, uptime checks and link previews included, but not Cubot phones.
# Page views only. The header is looked at, never kept; one that poses as a browser counts.
BOT = re.compile(
    r"(?<!cu)bot|crawl|spider|slurp|monitor|uptime|preview|facebookexternalhit|headless|"
    r"lighthouse|curl|wget|python|httpx|go-http|scan",
    re.IGNORECASE,
)

_lock = threading.Lock()
_waiting = {}  # {(day, name): n}
_flushed = time.monotonic()


def add(name):
    if name not in NAMES:
        raise ValueError(name)
    key = (datetime.now(LA).date().isoformat(), name)
    with _lock:
        _waiting[key] = _waiting.get(key, 0) + 1


def flush():
    """Write what is waiting; kept for the next try if the database can't take it."""
    global _flushed
    with _lock:
        taken = dict(_waiting)
        _waiting.clear()
        _flushed = time.monotonic()
    if not taken:
        return
    try:
        data.add_daily_counts(taken)
    except Exception as e:  # noqa: BLE001  a count never breaks a page
        log.warning("daily counts not written yet: %s", type(e).__name__)
        with _lock:
            for key, n in taken.items():
                _waiting[key] = _waiting.get(key, 0) + n


def _due():
    return bool(_waiting) and time.monotonic() - _flushed >= FLUSH_S


def speed(seconds):
    return QUICK if seconds <= QUICK_S else SLOW if seconds <= SLOW_S else VERY_SLOW


class CountPages:
    """ASGI middleware (main.py): counts whole pages people opened, and how long the app
    took over each. Admin pages, htmx's parts of a page, errors and programs are left out."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET":
            return await self._then_flush(scope, receive, send)
        path = scope["path"]
        headers = dict(scope["headers"])
        agent = headers.get(b"user-agent", b"").decode("latin-1")
        if (
            path.startswith("/admin")
            or b"hx-request" in headers
            or not agent
            or BOT.search(agent)
        ):
            return await self._then_flush(scope, receive, send)
        began, page = time.perf_counter(), False

        async def watched(message):
            nonlocal page
            if message["type"] == "http.response.start":
                kind = dict(message.get("headers", ())).get(b"content-type", b"")
                page = message["status"] == 200 and kind.startswith(b"text/html")
            await send(message)
            if (
                page
                and message["type"] == "http.response.body"
                and not message.get("more_body")
            ):
                add(speed(time.perf_counter() - began))
                if path == "/welcome":
                    add(FRONT_PAGE)

        await self._then_flush(scope, receive, watched)

    async def _then_flush(self, scope, receive, send):
        await self.app(scope, receive, send)
        if scope["type"] == "http" and _due():
            await anyio.to_thread.run_sync(flush)


def summary(rows, today):
    """[(label, {name: n})] for the admin page, from [(day, name, n)] and a date."""
    back = lambda days: today - timedelta(days=days)
    periods = (
        ("Last 7 days", back(6), today),
        ("The 7 days before", back(13), back(7)),
        ("Last 30 days", back(29), today),
    )
    return [
        (
            label,
            {
                name: sum(
                    n
                    for day, kind, n in rows
                    if kind == name and first <= date.fromisoformat(day) <= last
                )
                for name in NAMES
            },
        )
        for label, first, last in periods
    ]
