"""The narrated tours: one video per role, a short story through its features, for
someone to watch alone. The words and the actions are in tour_volunteer.py,
tour_nonprofit.py and tour_admin.py; this file plays and records them.

python tours.py beats TOUR WORK          write WORK/beats.json (then tts.py voices it)
python tours.py record TOUR WORK [fast]  start serve.py and record WORK/take
fast: no waiting for the voice and one picture per beat in WORK/stills, to check a tour.

A tour is a list of beats in the order they play. A beat's action can wait for a sentence of
its own narration (t.line(2)), so the hand moves as the voice says so. What happens between
two beats (@tour.off) is off camera: compose.py cuts it. See README.md.
"""

import importlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import stage
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))  # app.totp, for an admin's second step
LA = ZoneInfo("America/Los_Angeles")
GAP = 0.7  # seconds of quiet after each beat's narration
LEAD = 0.25  # compose.py starts the voice this long after the beat
PAT, ADA = "pat@demo.causematch.test", "ada@demo.causematch.test"
ROLES = {
    "phone": "Volunteer",
    "org": "Nonprofit",
    "admin": "Admin",
    "guest": "Anyone",
}
URLS = {
    "org": "causematch / for nonprofits",
    "admin": "causematch / admin",
    "guest": "causematch / check a certificate",
}


def sentences(text):
    """As compose.py splits a line into captions."""
    return re.findall(r"[^.!?]+[.!?]+|[^.!?]+$", text)


class Tour:
    def __init__(self):
        self.steps = []  # (kind, beat, action)
        self.chapters = []
        self.students = False  # serve the app with CAUSEMATCH_TEENS on

    def card(self, bid, chapter, lines, say):
        """A still card: lines are (text, size, "ink" | "muted" | "brand"), and optionally
        the sentence of the narration that brings the line up."""
        tones = {"ink": "#2D1E17", "muted": "#6E5A4E", "brand": "#C0452A"}
        b = {"id": bid, "layout": "card", "role": "", "caption": "", "say": say}
        b["lines"] = [(text, size, tones[tone], *at) for text, size, tone, *at in lines]
        b["chapter"] = chapter
        self.steps.append(("card", b, None))

    def beat(self, chapter, src, caption, say, role=None, url=None):
        """The decorated function is what happens on screen; its name is the beat's id."""
        if chapter not in self.chapters:
            self.chapters.append(chapter)

        def add(fn):
            b = {
                "id": fn.__name__,
                "layout": "phone" if src == "phone" else "laptop",
                "src": src,
                "role": role or ROLES[src],
                "caption": caption,
                "say": say,
                "chapter": chapter,
                "n": self.chapters.index(chapter) + 1,
            }
            if url or src in URLS:
                b["url"] = url or URLS[src]
            self.steps.append(("beat", b, fn))
            return fn

        return add

    def off(self, fn):
        self.steps.append(("off", {"id": fn.__name__}, fn))
        return fn

    def beats(self):
        found = [b for kind, b, _ in self.steps if kind != "off"]
        ids = [b["id"] for b in found]
        if len(ids) != len(set(ids)):
            raise SystemExit("two beats share a name")
        return found


class Player:
    """What a tour's actions get: the pages, the hands, and the off-camera helpers."""

    point, tap = staticmethod(stage.point), staticmethod(stage.tap)
    smooth_to, type_in = staticmethod(stage.smooth_to), staticmethod(stage.type_in)
    fill_in = staticmethod(stage.fill_in)

    def __init__(self, base, log, db, fast):
        self.base, self.log, self.db, self.fast = base, log, db, fast
        self.t0 = time.monotonic()
        self.began, self.length, self.say = 0.0, 0.0, ""
        self.kept = {}  # what one beat leaves for a later one

    def now(self):
        return time.monotonic() - self.t0

    def hold(self, seconds):
        stage.hold(0.1 if self.fast else seconds)

    def until(self, moment):
        if not self.fast and self.now() < moment:
            stage.hold(moment - self.now())

    def line(self, n):
        """Wait until the voice starts the beat's nth sentence (from 1)."""
        said = sentences(self.say)
        before = sum(len(s) for s in said[: n - 1]) / sum(len(s) for s in said)
        self.until(self.began + LEAD + self.length * before)

    def show(self, page, loc):
        """Scroll slowly until loc is in the middle, the hand on it."""
        self.smooth_to(page, loc)
        self.point(page, loc)

    def go(self, page, path):
        page.goto(self.base + path)

    def emailed(self, email, ask, page):
        """Press `ask` (which sends a sign-in link to email) and open the link."""
        before = self.log.read_text().count("FAKE EMAIL")
        ask()
        user, host = email.split("@")
        path = "/login/verify" if "/org/" not in page.url else "/org/login/verify"
        link = stage.link_in_log(self.log, before, f"{user[0]}***@{host[0]}", path)
        self.hold(1.5)  # the "check your email" page
        self.go(page, link)

    def sign_in(self, page, email, door="/org/login"):
        self.go(page, door)
        page.get_by_label("Email").fill(email)
        press = page.get_by_role("button", name="Email me a link")
        self.emailed(email, press.click, page)
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_load_state()

    def volunteer(self, page, first, last, email, place="Palms"):
        """Sign a new volunteer up, off camera."""
        self.sign_in(page, email, "/login")
        page.locator("input[name=first_name]").fill(first)
        if (age := page.locator("select[name=age]")).count():
            age.select_option("adult")
        page.get_by_label("Neighborhood or ZIP").fill(place)
        page.locator("label:has(input[name=verified_hours])").click()
        page.locator("input[name=last_name]").fill(last)
        page.locator("input[name=consent]").check()
        page.get_by_role("button", name="Start swiping").click()
        page.wait_for_url("**/deck")

    def like(self, page, opening):
        self.go(page, f"/deck?card={opening}")
        page.get_by_role("button", name="Like").first.click()
        page.wait_for_timeout(1200)

    def accept(self, page, title, name):
        """The coordinator's yes, off camera."""
        self.go(page, "/org/inbox")
        self.waiting(page, name, title).get_by_role("button", name="Accept").click()
        page.wait_for_url("**accepted**")

    def waiting(self, page, name, title=""):
        """The inbox card of a volunteer who waits for an answer."""
        return (
            page.locator("div")
            .filter(has=page.get_by_text(name))
            .filter(has_text=title)
            .filter(has=page.get_by_role("button", name="Accept"))
            .last
        )

    def opening(self, title):
        with self.database() as db:
            return db.execute(
                "SELECT id FROM opening WHERE title = ?", [title]
            ).fetchone()[0]

    def shift_of(self, first_name, title):
        with self.database() as db:
            return db.execute(
                "SELECT s.id FROM shift s JOIN match m ON m.id = s.match_id "
                "JOIN opening o ON o.id = m.opening_id "
                "JOIN profile p ON p.id = m.volunteer_id "
                "WHERE p.display_name = ? AND o.title = ?",
                [first_name, title],
            ).fetchone()[0]

    def days_pass(self, shift):
        """Time can't pass during a recording: this shift moves to two days ago, 9 am, in
        the recording's own throwaway database (serve.py has just made it)."""
        began = (datetime.now(LA) - timedelta(days=2)).strftime("%Y-%m-%dT09:00")
        with self.database() as db:
            db.execute("UPDATE shift SET starts_at = ? WHERE id = ?", [began, shift])

    def database(self):
        if self.db.resolve().is_relative_to(ROOT):
            raise SystemExit(
                "only a throwaway database is edited, never one in the repo"
            )
        return sqlite3.connect(f"file:{self.db}?mode=rw", uri=True, timeout=10)


def day(ahead, hour=9):
    d = datetime.now(LA) + timedelta(days=ahead)
    return d.strftime(f"%Y-%m-%dT{hour:02}:00")


def serve(work, students=False):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    log, db = work / "server.log", work / "rec.db"
    for old in work.glob("rec.db*"):
        old.unlink()
    with log.open("w") as out:
        server = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts/video/serve.py"), str(port), str(db)],
            stdout=out,
            stderr=subprocess.STDOUT,
            env=os.environ
            | {"PYTHONUNBUFFERED": "1", "CAUSEMATCH_TEENS": "1" if students else "0"},
        )
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            urllib.request.urlopen(base + "/privacy", timeout=2)
            return server, base, log, db
        except OSError:
            time.sleep(0.5)
    server.kill()
    sys.exit(f"the server never answered: see {log}")


# An opacity nobody can see, switched on and off
REPAINT = """(() => { const s = document.documentElement.style;
  s.opacity = s.opacity === '0.999' ? '1' : '0.999'; })()"""


def film_length(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration"]
        + ["-of", "csv=p=0", str(path)]
    )
    return float(out)


def play(tour, t, pages, durations, stills):
    timeline = []
    for kind, b, act in tour.steps:
        if kind == "card":
            continue
        if kind == "off":
            act(t)
            continue
        t.began, t.length, t.say = t.now(), durations.get(b["id"], 3.0), b["say"]
        act(t)
        t.until(t.began + LEAD + t.length + GAP)
        timeline.append(
            {"id": b["id"], "t": round(t.began, 2), "end": round(t.now(), 2)}
        )
        page = pages[b["src"]]
        if "127.0.0.1" in page.locator("body").inner_text():
            stage.problems.append(f"{b['id']}: a local address on screen")
        wide = page.evaluate(
            "(e => e.scrollWidth - e.clientWidth)(document.documentElement)"
        )
        if wide > 0:
            stage.problems.append(f"{b['id']}: {page.url} scrolls sideways")
        if stills:
            page.screenshot(path=str(stills / f"{len(timeline):02}-{b['id']}.png"))
        for idle in pages.values():
            # a window that never repaints is filmed all at once when it finally does, and
            # on a busy machine the film ends before the recorder has caught up
            idle.evaluate(REPAINT)
        print(f"{b['id']} {t.now() - t.began:.1f}s", flush=True)
    return timeline


def record(tour, work, fast):
    take = work / "take"
    srcs = {b["id"]: b.get("src") for b in tour.beats()}
    shutil.rmtree(take, ignore_errors=True)
    take.mkdir(parents=True)
    stills = work / "stills" if fast else None
    if stills:
        shutil.rmtree(stills, ignore_errors=True)
        stills.mkdir()
    lengths = work / "voice" / "durations.json"
    durations = {} if fast else json.loads(lengths.read_text())
    server, base, log, db = serve(work, students=tour.students)
    failure = None
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            t = Player(base, log, db, fast)
            public = stage.public_text("https://causematch.example")
            contexts, pages, offsets = [], {}, {}
            for name in ("phone", "org", "admin", "guest"):
                size = stage.LAPTOP
                kw = {"viewport": size, "record_video_size": size}
                if name == "phone":
                    kw = dict(pw.devices["iPhone 13"])
                    kw["record_video_size"] = {"width": 390, "height": 664}
                c = browser.new_context(
                    base_url=base, record_video_dir=str(take / name), **kw
                )
                c.set_default_timeout(8000)
                c.add_init_script(stage.CURSOR)
                c.add_init_script(public)
                if name != "phone":
                    c.add_init_script(stage.MAGNIFY)
                contexts.append(c)
                pages[name] = c.new_page()
                offsets[name] = round(t.now(), 3)
                stage.watch(name, pages[name])
            t.phone, t.org = pages["phone"], pages["org"]
            t.admin, t.guest = pages["admin"], pages["guest"]
            # the other side of a story, never seen
            for name in ("riley", "pat", "dana", "ada"):
                c = browser.new_context(base_url=base)
                c.set_default_timeout(8000)
                contexts.append(c)
                setattr(t, f"hidden_{name}", c.new_page())
            timeline = []
            try:
                timeline = play(tour, t, pages, durations, stills)
            except Exception as e:  # noqa: BLE001  keep the recordings and stills to look at
                failure = e
                for name, page in pages.items():
                    page.screenshot(path=str(take / f"failed-{name}.png"))
            videos = {name: page.video.path() for name, page in pages.items()}
            for c in contexts:
                c.close()
            browser.close()
    finally:
        server.terminate()
        server.wait()
    for name, path in videos.items():
        film = Path(path).rename(take / f"{name}.webm")
        needed = [b["end"] for b in timeline if srcs[b["id"]] == name]
        if needed and film_length(film) < max(needed) - offsets[name] - 0.5:
            stage.problems.append(
                f"{name}'s film stops at {film_length(film):.0f}s, before its last beat"
            )
    (take / "timeline.json").write_text(
        json.dumps(
            {
                "offsets": offsets,
                "beats": timeline,
                "marks": {},
                "looks": stage.looks_of(pages, t.t0),
            },
            indent=1,
        )
    )
    problems = stage.problems + stage.server_errors(log)
    if failure:
        problems.append(f"stopped: {failure}")
    if problems:
        sys.exit("PROBLEMS:\n  " + "\n  ".join(problems))


def main():
    step, name, work = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    work.mkdir(parents=True, exist_ok=True)
    tour = importlib.import_module(f"tour_{name}").tour
    (work / "beats.json").write_text(json.dumps(tour.beats(), indent=1))
    if step == "record":
        record(tour, work, "fast" in sys.argv[4:])


if __name__ == "__main__":
    main()
