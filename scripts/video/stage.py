"""What the recorders share: the drawn cursor, the public address on screen, the watch on
console and server errors, and hands that move at a pace a viewer can follow."""

import json
import re
import time

problems = []
watched = []  # the pages on camera
looks = []  # (moment, page, y, extent): how far down the hand goes; None: a new page

# The laptop windows are filmed magnified, so compose.py can move the camera close to what is
# being talked about and the words stay sharp.
SHARP = 1.5
LAPTOP = {"width": int(1280 * SHARP), "height": int(800 * SHARP)}
MAGNIFY = f"""
(() => {{ const go = () => {{ document.documentElement.style.zoom = {SHARP}; }};
  if (document.documentElement) go(); else new MutationObserver((_, o) => {{
    if (document.documentElement) {{ go(); o.disconnect(); }} }}).observe(document, {{childList: true}});
}})();
"""

CURSOR = """
(() => {
  const go = () => {
    if (document.getElementById('cm-cursor')) return;
    const d = document.createElement('div');
    d.id = 'cm-cursor';
    Object.assign(d.style, {position: 'fixed', left: '-100px', top: '-100px', width: '26px',
      height: '26px', margin: '-13px 0 0 -13px', borderRadius: '50%', zIndex: 2147483647,
      background: 'rgba(192,69,42,0.30)', border: '2px solid rgba(192,69,42,0.85)',
      pointerEvents: 'none', transition: 'transform 120ms ease'});
    document.documentElement.appendChild(d);
    const z = () => parseFloat(document.documentElement.style.zoom) || 1;
    const at = (x, y) => { d.style.left = x / z() + 'px'; d.style.top = y / z() + 'px'; };
    addEventListener('mousemove', e => { at(e.clientX, e.clientY);
      sessionStorage.setItem('cm-xy', e.clientX + ',' + e.clientY); }, true);
    addEventListener('mousedown', () => { d.style.transform = 'scale(0.65)'; }, true);
    addEventListener('mouseup', () => { d.style.transform = 'scale(1)'; }, true);
    const last = sessionStorage.getItem('cm-xy');
    if (last) { const [x, y] = last.split(','); at(x, y); }
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go); else go();
})();
"""

# Runs in every page before it is drawn: the app's own (local) origin, wherever the page
# prints it as text (the certificate's check link), becomes the public one. Only text nodes
# change, so not even the first frames show a local address, and the app is untouched.
PUBLIC_TEXT = """
(() => {
  const from = location.origin, to = __PUBLIC__;
  if (!from.startsWith('http')) return;
  const fix = n => {
    if (n.nodeType === 3) { if (n.nodeValue.includes(from)) n.nodeValue = n.nodeValue.split(from).join(to); }
    else n.childNodes.forEach(fix);
  };
  new MutationObserver(ms => ms.forEach(m => {
    m.addedNodes.forEach(fix);
    if (m.type === 'characterData') fix(m.target);
  })).observe(document, {childList: true, subtree: true, characterData: true});
})();
"""


def public_text(origin):
    return PUBLIC_TEXT.replace("__PUBLIC__", json.dumps(origin))


def watch(name, page):
    """Collect what a person watching the browser's console would see go wrong, and when a
    new page comes up."""
    watched.append(page)
    page.on(
        "framenavigated",
        lambda f: (
            looks.append((time.monotonic(), page, None, None))
            if f == page.main_frame
            else None
        ),
    )
    page.on(
        "console",
        lambda m: (
            problems.append(
                f"{name} console {m.type}: {m.text} ({m.location.get('url')})"
            )
            if m.type in ("error", "assert")
            else None
        ),
    )
    page.on("pageerror", lambda e: problems.append(f"{name} page error: {e}"))
    page.on(
        "requestfailed", lambda r: problems.append(f"{name} request failed: {r.url}")
    )
    page.on(
        "response",
        lambda r: (
            problems.append(f"{name} HTTP {r.status}: {r.url}")
            if r.status >= 500
            else None
        ),
    )


def hold(s):
    """Wait, and still hear of what happens in the pages (time.sleep would not)."""
    if watched:
        watched[0].wait_for_timeout(s * 1000)
    else:
        time.sleep(s)


# The left and right edges of what the page shows, as shares of the window: a close-up never
# cuts a row in half.
EXTENT = """() => {
  let left = 1, right = 0;
  for (const e of document.body.querySelectorAll('*')) {
    if (e.children.length || e.closest('nav, header')) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || !e.checkVisibility()) continue;
    left = Math.min(left, r.left / innerWidth); right = Math.max(right, r.right / innerWidth);
  }
  return right > left ? [left, right] : [0, 1];
}"""


def look(page, loc):
    box = loc.bounding_box()
    y = (box["y"] + box["height"] / 2) / page.viewport_size["height"]
    looks.append((time.monotonic(), page, y, page.evaluate(EXTENT)))


def looks_of(pages, t0):
    """{name: [[t, x, y], ...]} for the timeline, in seconds since t0."""
    return {
        name: [[round(t - t0, 2), y, wide] for t, p, y, wide in looks if p is page]
        for name, page in pages.items()
    }


def point(page, loc, steps=12):
    """Move the cursor onto loc, first scrolling it clear of the fixed top bar and the
    phone's bottom tab bar (a tap under the tab bar would hit the tab instead)."""
    loc.scroll_into_view_if_needed()
    box = loc.bounding_box()
    vh = page.viewport_size["height"]
    if box["y"] < 80 or box["y"] + box["height"] > vh - 120:
        loc.evaluate("e => e.scrollIntoView({behavior: 'smooth', block: 'center'})")
        hold(0.8)
        box = loc.bounding_box()
    look(page, loc)
    page.mouse.move(
        box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=steps
    )
    hold(0.2)


def tap(page, loc):
    point(page, loc)
    loc.click()


def smooth_to(page, loc):
    loc.evaluate("e => e.scrollIntoView({behavior: 'smooth', block: 'center'})")
    hold(0.7)
    look(page, loc)


def type_in(page, loc, text, delay=45):
    tap(page, loc)
    loc.press_sequentially(text, delay=delay)
    hold(0.3)


def fill_in(page, loc, text):
    """Fill a field at once (no typing), the cursor on it first."""
    point(page, loc)
    loc.fill(text)
    hold(0.2)


def link_in_log(log, before, masked, path):
    """The sign-in link in the fake emailer's log line for the masked address, sent after
    the first `before` emails."""
    deadline = time.time() + 15
    while time.time() < deadline:
        text = log.read_text()
        if text.count("FAKE EMAIL") > before:
            hits = re.findall(
                rf"FAKE EMAIL to {re.escape(masked)}.*?({re.escape(path)}\?token=[\w-]+)",
                text,
                re.DOTALL,
            )
            if hits:
                return hits[-1]
        time.sleep(0.2)
    raise RuntimeError(f"no sign-in link for {masked}")


def server_errors(log):
    return [
        f"server: {line}"
        for line in log.read_text().splitlines()
        if "Traceback" in line or re.search(r"\b(ERROR|CRITICAL)\b", line)
    ]
