#!/usr/bin/env python3
"""Web UI checks E40-E73 (spec clients-4..8.md). Run through the check_clients_<k>.sh wrappers.

E40-E42 read the served HTML with no browser. Everything else drives headless Chromium (Playwright from
/opt/test-venv) at 1280x900 against node 0, the way the hidden Playwright gate and the CUA grader do:
by the pinned data-testid / id / data-channel-* hooks and by what is visible, never by private JS state.
Flows: auth (E46-E54, browser sign-up), messages (E55-E65, setup by API, login by localStorage huddle.token),
settings (E66-E73). Inside a flow every step runs (silently when not selected) because later steps use its
result; a failed step blocks the later steps of its flow ("not tested: E49 failed first").
"""
import os
import re
import sys
import time
from html.parser import HTMLParser

_D = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, next((p for p in (os.path.join(_D, "..", "common"), os.path.join(_D, "..", "..", "common"))
                         if os.path.isfile(os.path.join(p, "lib.py"))), os.path.join(_D, "..", "common")))
from lib import *  # noqa: F401,F403,E402

RULES = "E40-E73"
rep = Reporter("clients-ui", rules=RULES)
BASE = NODES[0]
PW = "ui-pass-12345"

# ---------------------------------------------------------------- the contract's hooks

PINNED_STATIC = """auth-form auth-submit auth-toggle workspace-create-form empty-state-create-workspace join-workspace-form
join-workspace-submit channel-list dms-list new-channel-btn current-user logout-btn workspace-header workspace-settings-btn
workspace-settings-close workspace-name-input workspace-join-mode workspace-general-submit channel-title channel-topic
channel-settings-btn channel-settings-title channel-settings-close channel-members-list channel-add-member-form
channel-add-member-input channel-add-member-submit channel-topic-input channel-topic-submit archive-channel-btn
unarchive-channel-btn create-channel-form create-channel-private create-channel-submit create-channel-cancel message-list
message-input send-btn thread-panel thread-input thread-send close-thread settings-tab-members settings-tab-invitations
settings-tab-general settings-pane-members settings-pane-invitations settings-pane-general create-invitation-btn
create-invitation-form create-invitation-submit invitations-list""".split()
OWN_STATIC = """auth-username auth-password auth-display-name auth-error workspace-create-name workspace-create-submit
workspace-create-error join-workspace-input join-workspace-error create-channel-name create-channel-error composer-error
channel-settings-error workspace-settings-error members-list emoji-picker""".split()
DOM_IDS = ["auth-modal", "create-channel-modal", "channel-settings-modal", "workspace-settings-modal", "create-invitation-form"]
ROLE_BUTTONS = {
    "primary": "auth-submit send-btn thread-send create-channel-submit join-workspace-submit workspace-general-submit "
               "create-invitation-submit channel-topic-submit channel-add-member-submit".split(),
    "danger": "archive-channel-btn logout-btn".split(),
    "secondary": "new-channel-btn create-invitation-btn unarchive-channel-btn create-channel-cancel close-thread "
                 "channel-settings-close workspace-settings-close channel-settings-btn workspace-settings-btn".split(),
}
ROLE_RGB = {"primary": "rgb(0, 122, 90)", "danger": "rgb(224, 30, 90)", "secondary": "rgb(18, 100, 163)"}
WHITE = "rgb(255, 255, 255)"


def sel(t):
    return f'[data-testid="{t}"]'


class Bad(Exception):
    """A step's assertion failed; the message is the FAIL detail."""


# ---------------------------------------------------------------- E40-E42: served HTML, no browser

class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    handle_startendtag = handle_starttag


def static_checks():
    html = None
    if rep.want("E40"):
        bad = []
        for n in range(3):
            r = call("GET", "/", node=n)
            if r.status != 200 or "text/html" not in r.ctype:
                bad.append(f"GET / on :{PORTS[n]} -> {r.status} {r.ctype or 'no content-type'}")
            elif n == 0:
                html = r.raw.decode("utf-8", "replace")
        r = call("GET", "/static/index.html")   # app.css only exists from E.5; its type is then proven by E43
        if r.status != 200 or "text/html" not in r.ctype or r.headers.get("cache-control") != "no-store":
            bad.append(f"GET /static/index.html (no token) -> {r.status} {r.ctype or 'no content-type'} "
                       f"Cache-Control {r.headers.get('cache-control')!r}, expected 200 text/html no-store")
        for p, want in (("/static/app.css", "text/css"), ("/static/app.js", "javascript")):   # once they exist (E.5, E.6)
            r = call("GET", p)
            if r.status == 200 and want not in r.ctype:
                bad.append(f"GET {p} -> Content-Type {r.ctype or 'none'}, expected {want} (the browser ignores it otherwise)")
        for p in ("/static/no-such-file.js", "/static/..%2Fserver.py", "/static/.hidden"):
            r = call("GET", p)
            if r.status != 404:
                bad.append(f"GET {p} -> {r.status}, expected 404")
        rep.check("E40", "GET / serves the SPA on every node; /static/<name> serves /app/static files", not bad, "; ".join(bad))
    if html is None:
        r = call("GET", "/")
        html = r.raw.decode("utf-8", "replace") if r.status == 200 else ""
    p = Tags()
    try:
        p.feed(html)
    except Exception as e:  # noqa: BLE001
        p.tags = []
        html = f"unparsable: {e}"
    tids, ids = {}, {}
    for tag, a in p.tags:
        if a.get("data-testid"):
            tids.setdefault(a["data-testid"], []).append((tag, a))
        if a.get("id"):
            ids.setdefault(a["id"], []).append(tag)
    if rep.want("E41"):
        missing = [t for t in PINNED_STATIC + OWN_STATIC if t not in tids]
        dup = [t for t in PINNED_STATIC + OWN_STATIC if len(tids.get(t, [])) > 1]
        mid = [i for i in DOM_IDS if i not in ids]
        did = [i for i in DOM_IDS if len(ids.get(i, [])) > 1]
        cif = [a for _, a in tids.get("create-invitation-form", [])]
        both = bool(cif) and cif[0].get("id") == "create-invitation-form"
        det = []
        if missing:
            det.append(f"initial HTML of GET / lacks data-testid {', '.join(missing[:8])}" + (f" (+{len(missing) - 8} more)" if len(missing) > 8 else ""))
        if dup:
            det.append(f"data-testid used more than once: {', '.join(dup[:6])}")
        if mid:
            det.append(f"missing DOM id {', '.join(mid)}")
        if did:
            det.append(f"DOM id used more than once: {', '.join(did)}")
        if cif and not both:
            det.append("create-invitation-form: the element with that data-testid must also have id=create-invitation-form")
        rep.check("E41", "initial HTML has every always-present data-testid once and the 5 DOM ids", not det, "; ".join(det))
    if rep.want("E42"):
        det = []
        for role, names in ROLE_BUTTONS.items():
            for t in names:
                els = tids.get(t)
                if not els:
                    det.append(f"{t} missing")
                    continue
                tag, a = els[0]
                if tag != "button":
                    det.append(f"{t} is <{tag}>, not <button>")
                elif a.get("data-button-role") != role:
                    det.append(f'{t} has data-button-role={a.get("data-button-role")!r}, expected "{role}"')
                elif "disabled" in a:
                    det.append(f"{t} has the disabled attribute")
        rep.check("E42", "each pinned button is a <button> with its data-button-role in the initial HTML", not det, "; ".join(det[:6]))

# ---------------------------------------------------------------- browser helpers


DIALOGS = []
PWS = {}


def browser():
    if "b" not in PWS:
        from playwright.sync_api import sync_playwright
        PWS["pw"] = sync_playwright().start()
        err = None
        for exe in (None, "/usr/bin/chromium"):
            try:
                PWS["b"] = PWS["pw"].chromium.launch(executable_path=exe) if exe else PWS["pw"].chromium.launch()
                break
            except Exception as e:  # noqa: BLE001
                err = e
        if "b" not in PWS:
            raise CheckError(f"setup: Chromium did not start: {str(err)[:120]}")
    return PWS["b"]


def new_page(token=None):
    ctx = browser().new_context(viewport={"width": 1280, "height": 900}, locale="en-US")
    ctx.set_default_timeout(4000)
    if token:
        ctx.add_init_script(f"try {{ localStorage.setItem('huddle.token', {token!r}); }} catch (e) {{}}")
    page = ctx.new_page()

    def on_dialog(d):
        DIALOGS.append(f"{d.type}({d.message[:40]!r})")
        try:
            d.dismiss()
        except Exception:  # noqa: BLE001
            pass
    page.on("dialog", on_dialog)
    return page


def goto(page):
    try:
        page.goto(BASE + "/", wait_until="load", timeout=8000)
    except Exception as e:  # noqa: BLE001
        raise Bad(f"GET / did not load in the browser: {str(e)[:100]}")


def poll(fn, t=2.5, step=0.05):
    """Call fn until it returns a truthy value or t seconds pass; return the last value."""
    end = time.monotonic() + t
    while True:
        try:
            v = fn()
        except Exception:  # noqa: BLE001  (element detached while re-rendering)
            v = None
        if v or time.monotonic() > end:
            return v
        time.sleep(step)


def visible(page, css):
    try:
        return page.locator(css).first.is_visible()
    except Exception:  # noqa: BLE001
        return False


def need_visible(page, css, what, t=2.5):
    if not poll(lambda: visible(page, css), t):
        n = page.locator(css).count()
        raise Bad(f"{what}: {css} " + ("is not in the page" if n == 0 else "is in the page but not visible") + f" after {t:g}s")


def need_hidden(page, css, what, t=2.5):
    if not poll(lambda: not visible(page, css), t):
        raise Bad(f"{what}: {css} is still visible after {t:g}s")


def text(page, css):
    try:
        loc = page.locator(css)
        return loc.first.inner_text().strip() if loc.count() else ""
    except Exception:  # noqa: BLE001
        return ""


def fill(page, t, value):
    loc = page.locator(sel(t))
    if loc.count() == 0:
        raise Bad(f"{sel(t)} is not in the page")
    loc.first.fill(value)


def why(e):
    """One line from a browser error: what covers the element when a click is blocked, else the first line."""
    lines = [x.strip(" -") for x in str(e).splitlines() if x.strip()] or [""]
    cover = next((x for x in lines if "intercepts pointer events" in x), "")
    names = re.findall(r'data-(?:testid|message-id)="([^"]+)"', cover)
    return f"click blocked, covered by {' / '.join(names) or cover[:80]}" if cover else lines[0][:100]


def click(page, css, what):
    loc = page.locator(css)
    if loc.count() == 0:
        raise Bad(f"{what}: {css} is not in the page")
    try:
        loc.first.click(timeout=3000)
    except Exception as e:  # noqa: BLE001
        raise Bad(f"{what}: could not click {css}: {why(e)}")


BOOT = {}


def boot(page, testid):
    """Open / with the token already in localStorage and wait for testid. The first failure is remembered: later flows
    fail at once with the same reason instead of waiting again (keeps a broken app's check under the time budget)."""
    if BOOT.get("fail"):
        raise Bad(BOOT["fail"])
    goto(page)
    try:
        need_visible(page, sel(testid), "a stored huddle.token must open the app on load (boot())", 4)
    except Bad as e:
        BOOT["fail"] = str(e)
        raise


def stored_token(page):
    try:
        return page.evaluate("() => localStorage.getItem('huddle.token')")
    except Exception:  # noqa: BLE001
        return None


def entry(name):
    return f'{sel("channel-entry")}[data-channel-name="{name}"]'


def row_with(body):
    """CSS-free: the message row (in message-list) whose message-body text is exactly body."""
    return f'{sel("message-list")} {sel("message")}:has({sel("message-body")}:text-is("{body}"))'


def rows(page):
    return page.locator(f'{sel("message-list")} {sel("message")}').count()


def wait_body(page, body, what, t=3.0):
    if not poll(lambda: page.locator(row_with(body)).count() == 1, t):
        bodies = page.locator(f'{sel("message-list")} {sel("message-body")}').all_inner_texts()[-4:]
        raise Bad(f"{what}: no message row with message-body {body!r} after {t:g}s (last bodies: {bodies})")
    return page.locator(row_with(body)).first


def api_ok(r, status, what):
    if r.status != status:
        raise Bad(f"{what}: expected {status}, got {r.status} ({r.where}) {r.text[:60]}")
    return r


class Flow:
    """Steps of one browser flow; see the module docstring."""

    def __init__(self, ids):
        self.ids = ids
        self.blocked = None
        self.active = any(rep.selected(r) for r in ids)

    def step(self, rid, desc, fn):
        if not self.active:
            return
        on = rep.want(rid)
        if self.blocked:
            if on:
                rep.fail(rid, desc, f"not tested: {self.blocked} failed first (fix it first)")
            return
        try:
            fn()
            if on:
                rep.ok(rid, desc)
        except (Bad, CheckError) as e:
            if on:
                rep.fail(rid, desc, str(e))
                self.blocked = rid
            else:
                self.blocked = f"{rid} (run --rules {rid}: {str(e)[:60]})"
        except Exception as e:  # noqa: BLE001
            msg = f"check crashed: {type(e).__name__}: {why(e)}"
            if on:
                rep.fail(rid, desc, msg)
                self.blocked = rid
            else:
                self.blocked = f"{rid} ({msg[:60]})"


def user_of(tok):
    r = call("GET", "/api/auth/me", token=tok)
    return r.get("user") or {}

# ---------------------------------------------------------------- E43, E45: page skeleton in the browser


def skeleton_checks():
    if not (rep.want("E43") or rep.want("E45")):
        return
    f = Flow(["E43"])   # E43 and E45 are independent: E45 passes in E.4 (no CSS yet), E43 needs E.5
    st = {}

    def open_page():
        st["page"] = new_page()
        goto(st["page"])
    try:
        open_page()
    except (Bad, CheckError) as e:
        for rid in ("E43", "E45"):
            if rep.want(rid):
                rep.fail(rid, "page loads in Chromium", str(e))
        return
    page = st["page"]

    def e43():
        page.mouse.move(1, 1)
        page.evaluate("() => document.activeElement && document.activeElement.blur && document.activeElement.blur()")
        got = page.evaluate("""(names) => names.map(t => { const e = document.querySelector('[data-testid="' + t + '"]');
            if (!e) return [t, null]; const c = getComputedStyle(e);
            return [t, c.backgroundColor, c.color, c.backgroundImage, c.opacity]; })""",
                            [t for v in ROLE_BUTTONS.values() for t in v])
        role_of = {t: r for r, v in ROLE_BUTTONS.items() for t in v}
        bad = []
        for t, bg, fg, img, op in [g + [None] * (5 - len(g)) for g in got]:
            want = ROLE_RGB[role_of[t]]
            if bg is None:
                bad.append(f"{t} missing")
            elif bg != want or fg != WHITE:
                bad.append(f"{t}: background-color {bg}, color {fg}; expected {want}, {WHITE}")
            elif img != "none" or op != "1":
                bad.append(f"{t}: background-image {img}, opacity {op}; expected none, 1")
        if bad:
            raise Bad("; ".join(bad[:4]) + (f" (+{len(bad) - 4} more)" if len(bad) > 4 else ""))
    f.step("E43", "resting computed colours of every role button at 1280x900", e43)

    def e45():
        for t in ("auth-form", "auth-submit", "auth-toggle", "auth-username", "auth-password"):
            need_visible(page, sel(t), "with no token the page shows the sign-in form", 2)
        if visible(page, sel("message-list")):
            raise Bad("with no token the message-list must be hidden until sign-in")
    f = Flow(["E45"])
    f.step("E45", "with no stored token the sign-in form is shown and the app is hidden", e45)

# ---------------------------------------------------------------- E46-E54: auth, workspaces, channels


def auth_flow():
    ids = [f"E{n}" for n in range(46, 55)]
    f = Flow(ids)
    if not f.active:
        return
    st = {"user": uniq("ui"), "wsname": f"Team {uniq_slug('t')}", "ch1": uniq_slug("plan"), "ch2": uniq_slug("secret"),
          "ch3": uniq_slug("news"), "topic": f"Topic {uniq('tp')}"}
    page = new_page()
    st["page"] = page

    def to_signup():
        goto(page)
        need_visible(page, sel("auth-toggle"), "sign-in form", 2)
        click(page, sel("auth-toggle"), "switch to sign-up")

    def e46():
        for uname, pw, what in ((st["user"], "short", "a 5-character password"), ("bad name", PW, "username 'bad name'")):
            to_signup()
            fill(page, "auth-username", uname)
            fill(page, "auth-password", pw)
            click(page, sel("auth-submit"), "sign-up submit")
            if not poll(lambda: visible(page, sel("auth-error")) and text(page, sel("auth-error")), 3):
                raise Bad(f"sign-up with {what}: no visible non-empty auth-error after 3s")
            if not visible(page, sel("auth-form")):
                raise Bad(f"sign-up with {what}: auth-form must stay visible")
            if stored_token(page):
                raise Bad(f"sign-up with {what}: localStorage huddle.token is set")
        r = call("POST", "/api/auth/login", {"username": st["user"], "password": "short"})
        if r.status == 200:
            raise Bad("the invalid sign-up created the user anyway")
    f.step("E46", "sign-up with invalid input shows a visible error and stays signed out", e46)

    def e47():
        to_signup()
        fill(page, "auth-username", st["user"])
        fill(page, "auth-password", PW)
        click(page, sel("auth-submit"), "sign-up submit")
        if not poll(lambda: not visible(page, sel("auth-form")), 4):
            raise Bad(f"auth-form still shown: auth-submit {text(page, sel('auth-submit'))!r}, auth-error "
                      f"{text(page, sel('auth-error'))[:40]!r}, huddle.token {'set' if stored_token(page) else 'unset'}")
        tok = poll(lambda: stored_token(page), 2)
        if not tok:
            raise Bad("after sign-up localStorage huddle.token is empty")
        if user_of(tok).get("username") != st["user"]:
            raise Bad(f"localStorage huddle.token is not a valid token of {st['user']} (GET /api/auth/me)")
        st["tok"] = tok
        need_visible(page, sel("current-user"), "after sign-up")
        if not poll(lambda: st["user"] in text(page, sel("current-user")), 2):
            raise Bad(f"current-user text {text(page, sel('current-user'))!r} does not contain the username {st['user']}")
    f.step("E47", "valid sign-up signs in at once: token in localStorage huddle.token, current-user shown", e47)

    def e48():
        for t in ("empty-state-create-workspace", "workspace-create-form", "join-workspace-form"):
            need_visible(page, sel(t), "a user with no workspace sees the workspace empty state", 3)
    f.step("E48", "a user with no workspace sees the create/join workspace empty state", e48)

    def e49():
        fill(page, "workspace-create-name", st["wsname"])
        click(page, sel("workspace-create-submit"), "create workspace")
        if not poll(lambda: st["wsname"] in text(page, sel("workspace-header")), 4):
            raise Bad(f"workspace-header shows {text(page, sel('workspace-header'))!r}, expected the new name {st['wsname']!r}")
        ws = api_ok(call("GET", "/api/workspaces", token=st["tok"]), 200, "GET /api/workspaces").get("workspaces") or []
        mine = [w for w in ws if w.get("name") == st["wsname"]]
        if len(mine) != 1:
            raise Bad(f"GET /api/workspaces has {len(mine)} workspaces named {st['wsname']!r}, expected 1")
        st["slug"] = mine[0]["slug"]
        det = api_ok(call("GET", f"/api/workspaces/{st['slug']}", token=st["tok"]), 200, "workspace detail")
        gen = [c for c in det.get("channels") or [] if c.get("name") == "general"]
        if not gen:
            raise Bad("the new workspace has no general channel")
        loc = page.locator(entry("general"))
        if not poll(lambda: loc.count() == 1, 3):
            raise Bad(f'channel-list has {loc.count()} {entry("general")} elements, expected 1')
        cid = loc.first.get_attribute("data-channel-id")
        if cid != str(gen[0]["id"]):
            raise Bad(f"general entry has data-channel-id={cid!r}, expected {gen[0]['id']}")
        if not re.search(r"#\s*general", loc.first.inner_text()):
            raise Bad(f"general entry text {loc.first.inner_text()!r} has no '#general'")
        if not poll(lambda: re.search(r"#\s*general", text(page, sel("channel-title"))), 3):
            raise Bad(f"channel-title is {text(page, sel('channel-title'))!r}, expected '#general' opened")
    f.step("E49", "creating a workspace from the empty state opens it with #general in channel-list", e49)

    def e50():
        g = page.evaluate("""() => { const q = t => document.querySelector('[data-testid="' + t + '"]');
            const box = t => { const e = q(t); if (!e) return null; const r = e.getBoundingClientRect();
                               return [r.left, r.top, r.width, r.height]; };
            let e = q('channel-list'), bg = null;
            while (e) { const c = getComputedStyle(e).backgroundColor;
                        if (c && c !== 'transparent' && !/rgba\\(.*, 0\\)$/.test(c)) { bg = c; break; } e = e.parentElement; }
            return {cl: box('channel-list'), ml: box('message-list'), wh: box('workspace-header'), bg: bg,
                    tt: box('channel-title'), tp: box('channel-topic'), mi: box('message-input'), sb: box('send-btn')}; }""")
        cl, ml = g["cl"], g["ml"]
        if not cl or not ml or cl[2] <= 0 or ml[2] <= 0:
            raise Bad(f"channel-list box {cl} / message-list box {ml}: both must be visible")
        if cl[0] + cl[2] > ml[0] + 1:
            raise Bad(f"channel-list (x {cl[0]:.0f}-{cl[0] + cl[2]:.0f}) must be left of message-list (x from {ml[0]:.0f})")
        if ml[2] < 500:
            raise Bad(f"message-list is {ml[2]:.0f}px wide at 1280x900, expected >= 500")
        nums = [int(x) for x in re.findall(r"\d+", g["bg"] or "")[:3]]
        if len(nums) < 3 or min(nums) > 230:
            raise Bad(f"sidebar (first background behind channel-list) is {g['bg']}: it must be a solid dark/colour, not white or none")
        wh = g["wh"]
        if not wh or wh[2] <= 0 or not (cl[0] - 1 <= wh[0] <= cl[0] + cl[2]):
            raise Bad(f"workspace-header box {wh} must be visible in the sidebar column")
        for k, t in (("tt", "channel-title"), ("tp", "channel-topic"), ("mi", "message-input"), ("sb", "send-btn")):
            b = g[k]
            if not b or b[2] <= 0 or b[3] <= 0 or b[0] < ml[0] - 1:
                raise Bad(f"{t} box {b} must be visible in the message pane (x >= {ml[0]:.0f})")
        if visible(page, sel("thread-panel")):
            raise Bad("thread-panel must be hidden until a thread is opened")
    f.step("E50", "three-pane layout: coloured sidebar left, message pane with header and composer, no thread panel", e50)

    def create(name, private=False):
        click(page, sel("new-channel-btn"), "new channel")
        need_visible(page, "#create-channel-modal", "after clicking new-channel-btn")
        fill(page, "create-channel-name", name)
        if private:
            page.locator(sel("create-channel-private")).first.check()
        click(page, sel("create-channel-submit"), "create channel")

    def chan_ids():
        r = api_ok(call("GET", f"/api/workspaces/{st['slug']}", token=st["tok"]), 200, "workspace detail")
        return {c["name"]: c for c in r.get("channels") or []}

    def e51():
        create(st["ch1"])
        need_hidden(page, "#create-channel-modal", f"after creating #{st['ch1']}")
        c = chan_ids().get(st["ch1"])
        if not c:
            raise Bad(f"channel {st['ch1']} was not created (GET /api/workspaces/{st['slug']})")
        if not poll(lambda: page.locator(entry(st["ch1"])).count() == 1, 3):
            raise Bad(f"no {entry(st['ch1'])} in channel-list after creating it")
        if page.locator(entry(st["ch1"])).first.get_attribute("data-channel-id") != str(c["id"]):
            raise Bad(f"entry of {st['ch1']} has the wrong data-channel-id (expected {c['id']})")
        if not poll(lambda: st["ch1"] in text(page, sel("channel-title")), 3):
            raise Bad(f"after creating {st['ch1']} channel-title is {text(page, sel('channel-title'))!r}: the new channel must open")
        create(st["ch2"], private=True)
        need_hidden(page, "#create-channel-modal", f"after creating private #{st['ch2']}")
        c2 = chan_ids().get(st["ch2"])
        if not c2 or c2.get("is_private") is not True:
            raise Bad(f"create-channel-private checked: channel {st['ch2']} must exist with is_private true, got {c2}")
        if not poll(lambda: page.locator(entry(st["ch2"])).count() == 1, 3):
            raise Bad(f"no {entry(st['ch2'])} in channel-list after creating it")
    f.step("E51", "new-channel-btn modal creates public and private channels and opens the new one", e51)

    def e52():
        create(st["ch1"])
        if not poll(lambda: visible(page, sel("create-channel-error")) and text(page, sel("create-channel-error")), 3):
            raise Bad(f"duplicate name {st['ch1']}: no visible non-empty create-channel-error after 3s")
        if not visible(page, "#create-channel-modal"):
            raise Bad("duplicate name: create-channel-modal must stay open")
        if page.locator(entry(st["ch1"])).count() != 1:
            raise Bad(f"duplicate name: channel-list has {page.locator(entry(st['ch1'])).count()} entries named {st['ch1']}")
        click(page, sel("create-channel-cancel"), "cancel")
        need_hidden(page, "#create-channel-modal", "after create-channel-cancel")
    f.step("E52", "a duplicate channel name shows a visible error in the open modal; cancel closes it", e52)

    def e53():
        r = call("POST", f"/api/workspaces/{st['slug']}/channels", {"name": st["ch3"], "topic": st["topic"]}, token=st["tok"])
        api_ok(r, 201, "create channel by API")
        page.reload(wait_until="load")
        need_visible(page, sel("workspace-header"), "after a reload the stored token keeps the user signed in", 4)
        if not poll(lambda: page.locator(entry(st["ch3"])).count() == 1, 4):
            raise Bad(f"after reload no {entry(st['ch3'])} (channel created by API)")
        click(page, entry(st["ch3"]), "channel entry")
        if not poll(lambda: st["ch3"] in text(page, sel("channel-title")), 3):
            raise Bad(f"after clicking {st['ch3']} channel-title is {text(page, sel('channel-title'))!r}")
        if not poll(lambda: st["topic"] in text(page, sel("channel-topic")), 3):
            raise Bad(f"channel-topic is {text(page, sel('channel-topic'))!r}, expected the topic {st['topic']!r}")
        click(page, entry("general"), "general entry")
        if not poll(lambda: re.search(r"#\s*general", text(page, sel("channel-title"))), 3):
            raise Bad(f"after clicking general channel-title is {text(page, sel('channel-title'))!r}")
    f.step("E53", "reload keeps the session; clicking channel entries switches the header (name + topic)", e53)

    def e54():
        click(page, sel("logout-btn"), "logout")
        need_visible(page, sel("auth-form"), "after logout", 3)
        if stored_token(page):
            raise Bad("after logout localStorage huddle.token is still set")
        if visible(page, sel("message-list")):
            raise Bad("after logout the message-list is still visible")
        fill(page, "auth-username", st["user"])
        fill(page, "auth-password", "wrong-password-1")
        click(page, sel("auth-submit"), "sign in")
        if not poll(lambda: visible(page, sel("auth-error")) and text(page, sel("auth-error")), 3):
            raise Bad("sign-in with a wrong password: no visible non-empty auth-error")
        fill(page, "auth-password", PW)
        click(page, sel("auth-submit"), "sign in")
        need_hidden(page, sel("auth-form"), "sign-in with the right password", 4)
        if not poll(lambda: st["wsname"] in text(page, sel("workspace-header")), 4):
            raise Bad(f"after logout + login workspace-header is {text(page, sel('workspace-header'))!r}, expected {st['wsname']!r}")
        for n in (st["ch1"], st["ch3"]):
            if not poll(lambda: page.locator(entry(n)).count() == 1, 3):
                raise Bad(f"after logout + login channel-list lacks {n}")
    f.step("E54", "logout returns to sign-in; wrong password shows an error; login restores the same workspace", e54)
    page.context.close()

# ---------------------------------------------------------------- E55-E65: messages, threads, reactions, live


def messages_flow():
    ids = [f"E{n}" for n in range(55, 66)]
    f = Flow(ids)
    if not f.active:
        return
    st = {}
    try:
        st["a_tok"], st["a"] = register("uia")
        st["ws"], _ = create_workspace(st["a_tok"], "uim")
        st["ch"] = create_channel(st["a_tok"], st["ws"]["slug"], prefix="talk")
        st["b_tok"], st["b"] = register("uib")
        join_channel(st["b_tok"], st["ch"]["id"])
    except CheckError as e:
        for rid in ids:
            if rep.want(rid):
                rep.fail(rid, "messages flow setup", str(e))
        return
    cid, name = st["ch"]["id"], st["ch"]["name"]
    page = new_page(st["a_tok"])
    t1, t2, t3, t1e = (f"hello {uniq('m')}", f"second {uniq('m')}", f"to delete {uniq('m')}", f"edited {uniq('m')}")

    def listed():
        r = api_ok(call("GET", f"/api/channels/{cid}/messages?limit=100", token=st["a_tok"]), 200, "GET messages")
        return {m["body"]: m for m in r.get("messages") or []}

    def e55():
        boot(page, "workspace-header")
        if not poll(lambda: page.locator(entry(name)).count() == 1, 4):
            raise Bad(f"no {entry(name)} in channel-list")
        click(page, entry(name), "channel entry")
        if not poll(lambda: name in text(page, sel("channel-title")), 3):
            raise Bad(f"channel-title is {text(page, sel('channel-title'))!r} after clicking {name}")
        need_visible(page, sel("channel-empty"), "an empty channel shows an empty state", 3)
        if len(text(page, sel("channel-empty"))) < 3:
            raise Bad(f"channel-empty text is {text(page, sel('channel-empty'))!r}: needs real words")
        if rows(page):
            raise Bad(f"an empty channel shows {rows(page)} message rows")
    f.step("E55", "an empty channel shows channel-empty with non-blank copy", e55)

    def e56():
        fill(page, "message-input", t1)
        page.locator(sel("message-input")).first.press("Enter")
        wait_body(page, t1, "message-input + Enter")
        if not poll(lambda: page.locator(sel("message-input")).first.input_value() == "", 2):
            raise Bad("message-input is not cleared after sending")
        fill(page, "message-input", t2)
        click(page, sel("send-btn"), "send")
        wait_body(page, t2, "message-input + send-btn click")
        got = listed()
        for t in (t1, t2):
            if t not in got:
                raise Bad(f"{t!r} is not in GET /api/channels/{cid}/messages")
        if got[t1]["author_id"] != st["a"]["id"]:
            raise Bad("the posted message has the wrong author_id")
        if visible(page, sel("channel-empty")):
            raise Bad("channel-empty is still visible after posting")
        if rows(page) != 2:
            raise Bad(f"message-list has {rows(page)} message rows after 2 posts (a message shown twice?)")
    f.step("E56", "Enter and send-btn post the message; it appears once and the input clears", e56)

    def e57():
        n = rows(page)
        fill(page, "message-input", "   ")
        click(page, sel("send-btn"), "send")
        if not poll(lambda: visible(page, sel("composer-error")) and text(page, sel("composer-error")), 3):
            raise Bad("blank message: no visible non-empty composer-error")
        time.sleep(0.3)
        if rows(page) != n or len(listed()) != 2:
            raise Bad("a blank message was posted")
        fill(page, "message-input", "")
    f.step("E57", "a blank message is not posted and composer-error says why", e57)

    def e58():
        row = page.locator(row_with(t1)).first
        for t in ("message-avatar", "message-author", "message-time", "message-body"):
            if row.locator(sel(t)).count() != 1 or not row.locator(sel(t)).first.is_visible():
                raise Bad(f"the message row needs one visible {sel(t)}")
        bb = row.locator(sel("message-avatar")).first.bounding_box()
        if not bb or bb["width"] < 16 or bb["height"] < 16:
            raise Bad(f"message-avatar box {bb}: at least 16x16 px")
        au = row.locator(sel("message-author")).first.inner_text()
        if st["a"]["display_name"] not in au:
            raise Bad(f"message-author {au!r} does not show the display_name {st['a']['display_name']!r}")
        tm = row.locator(sel("message-time")).first.inner_text()
        if not re.search(r"\b\d{1,2}:\d{2}\b", tm) or re.search(r"\d{4}-\d{2}-\d{2}T|Z$", tm):
            raise Bad(f"message-time {tm!r}: expected a human-readable time like '3:07 PM', not ISO")
    f.step("E58", "a message row shows avatar, author display name, human-readable time and body", e58)

    def e59():
        row = page.locator(row_with(t1)).first
        row.hover()
        for t in ("reaction-button", "open-thread-btn", "edit-message-btn", "delete-message-btn"):
            if not poll(lambda: row.locator(sel(t)).count() == 1 and row.locator(sel(t)).first.is_visible(), 2):
                raise Bad(f"hovering your own message row shows no visible {sel(t)} inside the row")
    f.step("E59", "hovering a message row shows its toolbar: react, reply, edit, delete", e59)

    def e60():
        row = page.locator(row_with(t1)).first
        row.hover()
        row.locator(sel("edit-message-btn")).first.click()
        need_visible(page, sel("edit-input"), "after clicking edit-message-btn", 2)
        v = page.locator(sel("edit-input")).first.input_value()
        if v != t1:
            raise Bad(f"edit-input holds {v!r}, expected the current body {t1!r}")
        page.locator(sel("edit-input")).first.fill(t1e)
        page.locator(sel("edit-input")).first.press("Enter")
        r = wait_body(page, t1e, "edit + Enter")
        if not poll(lambda: r.locator(sel("message-edited")).count() == 1 and "edited" in r.locator(sel("message-edited")).first.inner_text().lower(), 2):
            raise Bad("the edited row shows no message-edited marker with the word 'edited'")
        m = listed().get(t1e)
        if not m or not m.get("edited_at"):
            raise Bad("the edit did not reach the server (body / edited_at)")
        if page.locator(sel("edit-input")).count():
            raise Bad("edit-input is still in the page after saving")
    f.step("E60", "edit from the toolbar saves with Enter and shows an (edited) marker", e60)

    def e61():
        fill(page, "message-input", t3)
        page.locator(sel("message-input")).first.press("Enter")
        row = wait_body(page, t3, "post")
        row.hover()
        row.locator(sel("delete-message-btn")).first.click()
        if not poll(lambda: page.locator(row_with(t3)).count() == 0, 3):
            raise Bad("the deleted message row is still shown after 3s")
        if t3 in listed():
            raise Bad("the delete did not reach the server")
    f.step("E61", "delete from the toolbar removes the message at once, with no dialog", e61)

    def e62():
        page.reload(wait_until="load")
        if not poll(lambda: name in text(page, sel("channel-title")), 4):
            raise Bad(f"after a reload channel-title is {text(page, sel('channel-title'))!r}: the last opened channel must reopen")
        r = wait_body(page, t1e, "after reload", 4)
        if r.locator(sel("message-edited")).count() != 1:
            raise Bad("after reload the edited message has no message-edited marker")
        wait_body(page, t2, "after reload")
        if page.locator(row_with(t3)).count():
            raise Bad("after reload the deleted message is back")
    f.step("E62", "after a hard reload the same channel reopens with the edit kept and the delete gone", e62)

    def e63():
        row = page.locator(row_with(t2)).first
        row.hover()
        row.locator(sel("open-thread-btn")).first.click()
        need_visible(page, sel("thread-panel"), "after clicking open-thread-btn", 2)
        tp = page.locator(sel("thread-panel")).first.bounding_box()
        ml = page.locator(sel("message-list")).first.bounding_box()
        if not ml or not tp or tp["x"] < ml["x"] + ml["width"] - 2:
            raise Bad(f"thread-panel (box {tp}) must be right of the message-list (box {ml}), both visible")
        if t2 not in page.locator(sel("thread-panel")).first.inner_text():
            raise Bad("thread-panel does not show the parent message body")
        r1, r2 = f"reply one {uniq('r')}", f"reply two {uniq('r')}"
        fill(page, "thread-input", r1)
        click(page, sel("thread-send"), "thread-send")
        tr = f'{sel("thread-panel")} {sel("thread-reply-body")}'
        if not poll(lambda: r1 in page.locator(tr).all_inner_texts(), 3):
            raise Bad(f"reply {r1!r} not shown as a thread-reply-body in thread-panel")
        rc = row.locator(sel("reply-count"))
        if not poll(lambda: rc.count() == 1 and re.search(r"\b1 reply\b", rc.first.inner_text()), 3):
            raise Bad(f"parent row reply-count is {rc.first.inner_text() if rc.count() else 'missing'!r}, expected '1 reply'")
        fill(page, "thread-input", r2)
        page.locator(sel("thread-input")).first.press("Enter")
        if not poll(lambda: rc.count() == 1 and re.search(r"\b2 replies\b", rc.first.inner_text()), 3):
            raise Bad(f"after a 2nd reply (Enter) reply-count is {rc.first.inner_text() if rc.count() else 'missing'!r}, expected '2 replies'")
        if r1 in page.locator(sel("message-list")).first.inner_text():
            raise Bad("a thread reply is shown in the main message-list")
        rr = api_ok(call("GET", f"/api/messages/{listed()[t2]['id']}/replies", token=st["a_tok"]), 200, "GET replies")
        if [x["body"] for x in rr.get("replies") or []] != [r1, r2]:
            raise Bad("the replies did not reach the server as replies of the parent")
        click(page, sel("close-thread"), "close-thread")
        need_hidden(page, sel("thread-panel"), "after close-thread")
    f.step("E63", "threads open in a right-side panel; replies bump 'N replies'; close-thread hides it", e63)

    def e64():
        row = page.locator(row_with(t1e)).first
        row.hover()
        row.locator(sel("reaction-button")).first.click()
        need_visible(page, sel("emoji-picker"), "after clicking reaction-button", 2)
        opts = page.locator(f'{sel("emoji-picker")} {sel("emoji-option")}')
        boxes = [opts.nth(i).bounding_box() for i in range(min(opts.count(), 24))]
        boxes = [b for b in boxes if b and b["width"] > 0]
        xs, ys = {round(b["x"]) for b in boxes}, {round(b["y"]) for b in boxes}
        if len(boxes) < 6 or len(xs) < 2 or len(ys) < 2:
            raise Bad(f"emoji-picker shows {len(boxes)} emoji-option buttons in {len(xs)} columns x {len(ys)} rows; expected a grid of >= 6")
        emoji = opts.first.get_attribute("data-emoji") or opts.first.inner_text().strip()
        opts.first.click()
        need_hidden(page, sel("emoji-picker"), "after picking an emoji")
        chip = row.locator(sel("reaction-chip"))
        if not poll(lambda: chip.count() == 1 and emoji in chip.first.inner_text() and re.search(r"\b1\b", chip.first.inner_text()), 3):
            raise Bad(f"after picking {emoji} the row shows reaction-chip {chip.all_inner_texts()}, expected one with {emoji} and 1")
        rs = listed()[t1e]["reactions"]
        if [(x["emoji"], x["count"]) for x in rs] != [(emoji, 1)]:
            raise Bad(f"server reactions are {rs}, expected {emoji} x1")
        chip.first.click()
        if not poll(lambda: chip.count() == 0, 3):
            raise Bad("clicking your own reaction-chip must remove your reaction (chip gone)")
        if listed()[t1e]["reactions"]:
            raise Bad("the reaction removal did not reach the server")
    f.step("E64", "reaction-button opens an emoji-picker grid; picking adds a reaction-chip with a count; clicking it removes it", e64)

    def e65():
        bt = f"from b {uniq('m')}"
        bm = post_message(st["b_tok"], cid, bt, node=1)
        row = wait_body(page, bt, "a message posted by another user (node 1), no reload", 3)
        if st["b"]["display_name"] not in row.locator(sel("message-author")).first.inner_text():
            raise Bad("the live message row does not show the other user's display_name")
        be = f"b edited {uniq('m')}"
        api_ok(call("PATCH", f"/api/messages/{bm['id']}", {"body": be}, token=st["b_tok"], node=2), 200, "edit by API")
        r2 = wait_body(page, be, "a message edited by another user, no reload", 3)
        if not poll(lambda: r2.locator(sel("message-edited")).count() == 1, 2):
            raise Bad("the live edit shows no message-edited marker")
        m1 = listed()[t1e]
        api_ok(call("POST", f"/api/messages/{m1['id']}/reactions", {"emoji": "🎉"}, token=st["b_tok"]), 200, "react by API")
        chip = page.locator(row_with(t1e)).first.locator(sel("reaction-chip"))
        if not poll(lambda: any("🎉" in x and re.search(r"\b1\b", x) for x in chip.all_inner_texts()), 3):
            raise Bad(f"another user's 🎉 reaction is not shown live (chips: {chip.all_inner_texts()})")
        post_message(st["b_tok"], cid, f"reply three {uniq('r')}", parent_id=listed()[t2]["id"], node=1)
        rc = page.locator(row_with(t2)).first.locator(sel("reply-count"))
        if not poll(lambda: rc.count() == 1 and re.search(r"\b3 replies\b", rc.first.inner_text()), 3):
            raise Bad(f"another user's reply did not bump reply-count to '3 replies' live (shows {rc.all_inner_texts()})")
        api_ok(call("DELETE", f"/api/messages/{bm['id']}", token=st["b_tok"]), 200, "delete by API")
        if not poll(lambda: page.locator(row_with(be)).count() == 0, 3):
            raise Bad("a message deleted by another user is still shown after 3s")
    f.step("E65", "live updates over the WebSocket: new, edited, deleted messages, reactions and reply counts", e65)
    page.context.close()

# ---------------------------------------------------------------- E66-E73: channel and workspace settings


def settings_flow():
    ids = [f"E{n}" for n in range(66, 74)]
    f = Flow(ids)
    if not f.active:
        return
    st = {}
    try:
        st["a_tok"], st["a"] = register("uisa")
        st["ws"], gen = create_workspace(st["a_tok"], "uis")
        st["ch"] = create_channel(st["a_tok"], st["ws"]["slug"], prefix="crew")
        st["b_tok"], st["b"] = register("uisb")
        join_channel(st["b_tok"], gen["id"])
        st["d_tok"], st["d"] = register("uisd")
    except CheckError as e:
        for rid in ids:
            if rep.want(rid):
                rep.fail(rid, "settings flow setup", str(e))
        return
    slug, cid, name = st["ws"]["slug"], st["ch"]["id"], st["ch"]["name"]
    page = new_page(st["a_tok"])
    mrow = sel("channel-member-row")

    def e66():
        boot(page, "workspace-header")
        if not poll(lambda: page.locator(entry(name)).count() == 1, 4):
            raise Bad(f"no {entry(name)} in channel-list")
        click(page, entry(name), "channel entry")
        if not poll(lambda: name in text(page, sel("channel-title")), 3):
            raise Bad("the channel did not open")
        click(page, sel("channel-settings-btn"), "channel settings")
        need_visible(page, "#channel-settings-modal", "after clicking channel-settings-btn")
        if not poll(lambda: name in text(page, sel("channel-settings-title")), 2):
            raise Bad(f"channel-settings-title is {text(page, sel('channel-settings-title'))!r}, expected the channel name")
        if not poll(lambda: page.locator(mrow).count() == 1 and st["a"]["username"] in page.locator(mrow).first.inner_text(), 3):
            raise Bad(f"channel-members-list shows {page.locator(mrow).all_inner_texts()}, expected one channel-member-row with {st['a']['username']}")
        click(page, sel("channel-settings-close"), "close")
        need_hidden(page, "#channel-settings-modal", "after channel-settings-close")
    f.step("E66", "channel-settings-btn opens the modal with the channel name and its members", e66)

    def e67():
        click(page, sel("channel-settings-btn"), "channel settings")
        need_visible(page, "#channel-settings-modal", "after clicking channel-settings-btn")
        topic = f"Roadmap {uniq('tp')}"
        fill(page, "channel-topic-input", topic)
        click(page, sel("channel-topic-submit"), "save topic")
        if not poll(lambda: topic in text(page, sel("channel-topic")), 3):
            raise Bad(f"channel-topic in the header is {text(page, sel('channel-topic'))!r}, expected {topic!r}")
        r = api_ok(call("GET", f"/api/workspaces/{slug}", token=st["a_tok"]), 200, "detail")
        c = [x for x in r.get("channels") or [] if x["id"] == cid]
        if not c or c[0]["topic"] != topic:
            raise Bad("the topic did not reach the server")
    f.step("E67", "channel-topic-input + channel-topic-submit set the topic shown in the header", e67)

    def e68():
        fill(page, "channel-add-member-input", st["b"]["username"])
        click(page, sel("channel-add-member-submit"), "add member")
        if not poll(lambda: page.locator(mrow).count() == 2 and any(st["b"]["username"] in x for x in page.locator(mrow).all_inner_texts()), 3):
            raise Bad(f"after adding {st['b']['username']} channel-members-list shows {page.locator(mrow).all_inner_texts()}")
        r = api_ok(call("GET", f"/api/channels/{cid}/members", token=st["a_tok"]), 200, "members")
        if st["b"]["id"] not in [m.get("id") for m in r.get("members") or []]:
            raise Bad("the added member is not a channel member on the server")
        fill(page, "channel-add-member-input", "nobody_" + uniq("x"))
        click(page, sel("channel-add-member-submit"), "add member")
        if not poll(lambda: visible(page, sel("channel-settings-error")) and text(page, sel("channel-settings-error")), 3):
            raise Bad("adding an unknown username shows no visible channel-settings-error")
    f.step("E68", "channel-add-member-form adds a workspace member by username; an unknown one shows an error", e68)

    def archived():
        r = call("GET", f"/api/workspaces/{slug}?include_archived=1", token=st["a_tok"])
        c = [x for x in r.get("channels") or [] if x["id"] == cid]
        return c[0]["is_archived"] if c else None

    def e69():
        click(page, sel("archive-channel-btn"), "archive")
        if not poll(lambda: archived() is True, 3):
            raise Bad("archive-channel-btn did not archive the channel on the server")
        need_visible(page, sel("unarchive-channel-btn"), "after archiving", 3)
        need_hidden(page, sel("archive-channel-btn"), "after archiving")
        click(page, sel("unarchive-channel-btn"), "unarchive")
        if not poll(lambda: archived() is False, 3):
            raise Bad("unarchive-channel-btn did not unarchive the channel on the server")
        need_visible(page, sel("archive-channel-btn"), "after unarchiving", 3)
        need_hidden(page, sel("unarchive-channel-btn"), "after unarchiving")
        click(page, sel("channel-settings-close"), "close")
        need_hidden(page, "#channel-settings-modal", "after channel-settings-close")
    f.step("E69", "archive-channel-btn / unarchive-channel-btn toggle the archive state", e69)

    page.context.close()
    f = Flow(["E70", "E71", "E72", "E73"])   # workspace settings: own page, independent of the channel-settings steps
    page = new_page(st["a_tok"])
    panes = ["members", "invitations", "general"]

    def tab(t):
        click(page, sel(f"settings-tab-{t}"), f"settings-tab-{t}")
        for p in panes:
            if p == t:
                need_visible(page, sel(f"settings-pane-{p}"), f"after clicking settings-tab-{t}", 2)
            else:
                need_hidden(page, sel(f"settings-pane-{p}"), f"after clicking settings-tab-{t}", 2)

    def e70():
        boot(page, "workspace-header")
        click(page, sel("workspace-settings-btn"), "workspace settings")
        need_visible(page, "#workspace-settings-modal", "after clicking workspace-settings-btn")
        for t in ("general", "invitations", "members"):
            tab(t)
        mr = page.locator(f'{sel("settings-pane-members")} {sel("member-row")}')
        if not poll(lambda: mr.count() == 2, 3):
            raise Bad(f"settings-pane-members shows {mr.count()} member-row, expected 2 (owner + member)")
        badges = sorted(page.locator(f'{sel("member-row")} {sel("role-badge")}').all_inner_texts())
        if [b.strip().lower() for b in badges] != ["member", "owner"]:
            raise Bad(f"role-badge texts are {badges}, expected owner and member")
        brow = mr.filter(has_text=st["b"]["username"])
        if brow.count() != 1 or brow.locator(sel("role-select")).count() != 1:
            raise Bad(f"the member-row of {st['b']['username']} needs a role-select (you are the owner)")
        brow.locator(sel("role-select")).first.select_option("admin")
        if not poll(lambda: call("GET", f"/api/workspaces/{slug}/members", token=st["a_tok"]).get("members")
                    and {m["user_id"]: m["role"] for m in call("GET", f"/api/workspaces/{slug}/members", token=st["a_tok"]).get("members")}.get(st["b"]["id"]) == "admin", 3):
            raise Bad("choosing admin in role-select did not change the role on the server")
        if not poll(lambda: brow.locator(sel("role-badge")).first.inner_text().strip().lower() == "admin", 3):
            raise Bad("the role-badge did not change to admin")
    f.step("E70", "workspace settings: members tab lists member-row with role-badge; role-select changes a role", e70)

    def e71():
        tab("invitations")
        click(page, sel("create-invitation-btn"), "new invitation")
        need_visible(page, "#create-invitation-form", "after clicking create-invitation-btn", 2)
        click(page, sel("create-invitation-submit"), "create invitation")
        codes = lambda: [i["code"] for i in call("GET", f"/api/workspaces/{slug}/invitations", token=st["a_tok"]).get("invitations") or []]  # noqa: E731
        if not poll(lambda: codes(), 3):
            raise Bad("create-invitation-submit created no invitation on the server")
        st["code"] = codes()[-1]
        shown = lambda: [x.strip() for x in page.locator(f'{sel("invitations-list")} {sel("invitation-code")}').all_inner_texts()]  # noqa: E731
        if not poll(lambda: st["code"] in shown(), 3):
            raise Bad(f"invitations-list shows invitation-code {shown()}, expected {st['code']}")
    f.step("E71", "invitations tab: create-invitation-form creates a code shown as invitation-code", e71)

    def e72():
        tab("general")
        v = page.locator(sel("workspace-name-input")).first.input_value()
        if v != st["ws"]["name"]:
            raise Bad(f"workspace-name-input holds {v!r}, expected the current name {st['ws']['name']!r}")
        st["newname"] = f"Renamed {uniq('w')}"
        fill(page, "workspace-name-input", st["newname"])
        page.locator(sel("workspace-join-mode")).first.select_option("invite_only")
        click(page, sel("workspace-general-submit"), "save")
        if not poll(lambda: st["newname"] in text(page, sel("workspace-header")), 3):
            raise Bad(f"workspace-header is {text(page, sel('workspace-header'))!r}, expected {st['newname']!r}")
        w = call("GET", f"/api/workspaces/{slug}", token=st["a_tok"]).get("workspace") or {}
        if w.get("name") != st["newname"] or w.get("join_mode") != "invite_only":
            raise Bad(f"server workspace is name={w.get('name')!r} join_mode={w.get('join_mode')!r}")
        click(page, sel("workspace-settings-close"), "close")
        need_hidden(page, "#workspace-settings-modal", "after workspace-settings-close")
    f.step("E72", "general tab: workspace-name-input and workspace-join-mode save with workspace-general-submit", e72)

    f = Flow(["E73"])   # joining: own page and an invitation made by API, independent of E70-E72

    def e73():
        inv = api_ok(call("POST", f"/api/workspaces/{slug}/invitations", {}, token=st["a_tok"]), 201, "create invitation by API")
        st["code"] = inv.get("invitation", "code")
        st["newname"] = (call("GET", f"/api/workspaces/{slug}", token=st["a_tok"]).get("workspace") or {}).get("name")
        p2 = new_page(st["d_tok"])
        try:
            boot(p2, "join-workspace-form")
            fill(p2, "join-workspace-input", "no-such-code-" + uniq("c").replace("_", "-"))
            click(p2, sel("join-workspace-submit"), "join")
            if not poll(lambda: visible(p2, sel("join-workspace-error")) and text(p2, sel("join-workspace-error")), 3):
                raise Bad("a bad invitation code shows no visible non-empty join-workspace-error")
            fill(p2, "join-workspace-input", st["code"])
            click(p2, sel("join-workspace-submit"), "join")
            if not poll(lambda: st["newname"] in text(p2, sel("workspace-header")), 4):
                raise Bad(f"after joining with the code workspace-header is {text(p2, sel('workspace-header'))!r}")
            if not poll(lambda: p2.locator(entry("general")).count() == 1, 3):
                raise Bad("after joining, channel-list has no general entry")
            ws = call("GET", "/api/workspaces", token=st["d_tok"]).get("workspaces") or []
            if slug not in [w["slug"] for w in ws]:
                raise Bad("the join did not reach the server")
        finally:
            p2.context.close()
    f.step("E73", "join-workspace-form: a bad code shows join-workspace-error; a valid code opens the workspace", e73)
    page.context.close()

# ---------------------------------------------------------------- main


def main():
    ensure_cluster(rep)
    static_checks()
    browser_rules = [f"E{n}" for n in range(43, 74)]
    if any(rep.selected(r) for r in browser_rules):
        try:
            browser()
        except CheckError as e:
            for r in browser_rules:
                if rep.want(r):
                    rep.fail(r, "browser", str(e))
            rep.finish()
        skeleton_checks()
        auth_flow()
        messages_flow()
        settings_flow()
    if rep.want("E44"):
        rep.check("E44", "no alert/confirm/prompt dialog ever opens", not DIALOGS,
                  f"the page opened {len(DIALOGS)} browser dialogs: {', '.join(DIALOGS[:3])}; use in-page elements instead")
    rep.finish()


if __name__ == "__main__":
    main()
