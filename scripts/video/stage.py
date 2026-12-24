"""What the recorders share: the drawn cursor, the public address on screen, the watch on
console and server errors, and hands that move at a pace a viewer can follow."""

import json
import re
import time

problems = []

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
    const at = (x, y) => { d.style.left = x + 'px'; d.style.top = y + 'px'; };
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
    """Collect what a person watching the browser's console would see go wrong."""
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
    time.sleep(s)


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
