"""client/tests/web_smoke.py DEPS NICOTINA ARIGL_WEB SHELL_DOC: the app as a web page, end to end, in
headless Chromium (CLIENT_UI §8.4, §8.5).

It starts a hub with TX.WTF embedded (DEPS: arisrvx and a python with txwtf), builds the page with
client/web/build.sh (NICOTINA: nicotina's share/nicotina; ARIGL_WEB: arigl-web's share/arigl-web),
and serves the page, the relay's WebSocket and TX.WTF on one origin, as thistledown does. Then, in
the browser, it checks that:
  - the relay joins and the hub's name arrives (the app prints "sublevels: hub: <name>");
  - Messages' encrypted conversations are the page's copy, which keeps no keys (DM1: "sublevels:
    encrypted messages: locked: a browser keeps no keys");
  - the page runs libcvc's shell (SHELL_DOC, its shell.ari) with the hub app and nicotina's full
    app as its catalog's applications, the hub app joined through its own relay: block;
  - the shell's Windows menu (libcvc 4.0.14's SH19: grouped per application) brings nicotina's Sign
    in back in front of the hub's window;
  - signing in to TX.WTF in nicotina's form links the hub app's connection to the account
    ("sublevels: you are: <user> (linked)"), with no second sign-in;
  - nicotina then loads its feed as the user (a signed-in GET /social/timeline that TX.WTF
    answers 200, seen at the page's origin);
  - build.sh staged every one of libcvc's page helpers (cvc-*.js) the package has, and the page
    loads each from beside arigl.js, as JavaScript; cvc-image-worker.js starts as a Worker and says
    it is ready.

Run with a python that has playwright (and its chromium) and aiohttp. Exits 0 when all pass.
"""

from __future__ import annotations

import asyncio
import filecmp
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import aiohttp
from aiohttp import web

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
HUB_NAME = "Smoke Test Hub"
# Where to press in an 800x600 page: the hub window's chat, the shell's Windows menu, and nicotina's
# sign-in window's Username, Password and Sign in. Since libcvc 4.0.14 (SH19) the shell's bar is
# Apps, Settings, Help, Windows: the applications' menus are inside Apps, so Windows sits fourth. The
# Windows menu's entries are not at fixed rows: they are grouped per application (the shell's own,
# then sublevels', then nicotina's under "nicotina › <site>"), each group under a header that is not
# a row's height, and the order changes between libcvc releases. The test walks the menu instead,
# half a row at a time (MENU_FIRST, MENU_STEP, at most MENU_STEPS) so that every row is pressed,
# headers or not, until the sign-in window is in front again: its title bar (SIGNIN_TITLE) looks as it
# did when the page started, with that window in front. A header or a separator pressed does nothing;
# a window's entry brings it to the front. arigl-web's page report of what it drew
# (ariadneWeb.watchUi, transfix/libcvc#1779) would name the rows, but it came after 4.0.14.
HUB_CHAT = (300, 450)
WINDOWS_MENU = (WIN_X := 215, 10)
MENU_X, MENU_FIRST, MENU_STEP, MENU_STEPS = WIN_X + 80, 38, 10, 40
SIGNIN_TITLE = (20, 57, 340, 74)  # left, top, right, bottom: "Sign in to <site>"
SIGNIN_USER = (150, 186)
SIGNIN_PASSWORD = (150, 212)
SIGNIN_BUTTON = (55, 238)
USER = "smoke"
# Loads one of libcvc's page helpers from the page's directory, where arigl.js does (locateFile,
# beside itself): "" when it loads, else why not. Each must be served as JavaScript, and the picture
# worker must start and post {ready: true}. The audio worklet is only fetched: Playwright's headless
# shell (Chromium 140) never settles audioWorklet.addModule, for any module, in a realtime
# AudioContext, nor the first one in an OfflineAudioContext.
LOAD_HELPER = """async (name) => {
  const r = await fetch(name, {cache: "no-store"});
  const type = (r.headers.get("content-type") || "").split(";")[0].trim();
  if (!r.ok) return `HTTP ${r.status}`;
  if (!["text/javascript", "application/javascript"].includes(type))
    return `served as ${type || "no type"}, not JavaScript`;
  if (name === "cvc-image-worker.js") {
    return await new Promise((done) => {
      const w = new Worker(name);
      const end = (why) => { clearTimeout(t); w.terminate(); done(why); };
      const t = setTimeout(() => end("no {ready: true} from the worker in 15 s"), 15000);
      w.onmessage = (e) => end(e.data && e.data.ready ? "" : "its first message wasn't {ready: true}");
      w.onerror = (e) => end(`the worker failed: ${e.message || "it didn't start"}`);
    });
  }
  return "";
}"""


def free_ports(n: int) -> list[int]:
    socks = [socket.socket() for _ in range(n)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


def wait_http(url: str, seconds: float = 60) -> None:
    end = time.time() + seconds
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=2).close()
            return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError(f"nothing answers at {url}")


def start_hub(deps: str, work: str) -> tuple[subprocess.Popen, dict]:
    st, me, ws, ht, nm, tp = free_ports(6)
    tx = os.path.join(work, "txwtf")
    os.makedirs(os.path.join(tx, "storage"))
    env = dict(os.environ, TXWTF_DB_URL=f"sqlite+aiosqlite:///{tx}/txwtf.sqlite3",
               TXWTF_STORAGE_PATH=os.path.join(tx, "storage"),
               TXWTF_API_JWT_SECRET=secrets.token_hex(32))
    py = os.path.join(deps, "bin", "python3.12")
    subprocess.run([py, "-m", "txwtf", "init-db", "--skip-root-user"], cwd=tx, env=env, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    env.update(SUBLEVELS_HTTP_LISTEN=f"127.0.0.1:{ht}", SUBLEVELS_NMDC_LISTEN=f"127.0.0.1:{nm}",
               SUBLEVELS_NMDCS_LISTEN="off", SUBLEVELS_DATA_DIR=os.path.join(work, "data"),
               SUBLEVELS_HUBLISTS="off", SUBLEVELS_HUB_NAME=HUB_NAME, SUBLEVELS_TXWTF="embedded",
               SUBLEVELS_TXWTF_LISTEN=f"127.0.0.1:{tp}")
    log = open(os.path.join(work, "hub.log"), "w")
    hub = subprocess.Popen(
        [os.path.join(deps, "bin", "arisrvx"), "--python", "main.py", "--doc",
         "share/sublevels/server.ari", "--state-listen", f"127.0.0.1:{st}", "--media-listen",
         f"127.0.0.1:{me}", "--ws-listen", f"127.0.0.1:{ws}", "--shutdown-timeout", "5"],
        cwd=os.path.join(REPO, "server"), env=env, stdout=log, stderr=subprocess.STDOUT)
    wait_http(f"http://127.0.0.1:{tp}/docs", 120)
    return hub, {"ws": ws, "tx": tp}


def tracebacks(log: str) -> list[str]:
    """Each traceback's last line in a hub log: the error, without the log's whole tail."""
    out, inside = [], False
    for line in log.splitlines():
        if line.startswith("Traceback") or line.endswith("Traceback (most recent call last):"):
            inside = True
        elif inside and line and not line[0].isspace():
            out.append(line)
            inside = False
    return out


def register(tx_port: int, password: str) -> None:
    body = json.dumps({"username": USER, "password": password, "verify_password": password,
                       "name": "Smoke", "email": f"{USER}@example.org"}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{tx_port}/user/register", data=body,
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=10).close()


def same_origin(webdir: str, ws_port: int, tx_port: int, seen: list) -> web.Application:
    """/apps/sublevels/ is the page, /relay-ws the relay's WebSocket, the rest TX.WTF. Each TX.WTF
    request goes in `seen` as (method, path, status, signed in)."""

    async def relay(req):
        ours = web.WebSocketResponse()
        await ours.prepare(req)
        async with aiohttp.ClientSession() as s, s.ws_connect(f"ws://127.0.0.1:{ws_port}/") as up:
            async def pump(a, b):
                async for m in a:
                    if m.type == aiohttp.WSMsgType.BINARY:
                        await b.send_bytes(m.data)
                    elif m.type == aiohttp.WSMsgType.TEXT:
                        await b.send_str(m.data)
                    else:
                        break
                await b.close()
            await asyncio.gather(pump(ours, up), pump(up, ours), return_exceptions=True)
        return ours

    async def txwtf(req):
        drop = {"host", "content-length"}
        async with aiohttp.ClientSession() as s, s.request(
                req.method, f"http://127.0.0.1:{tx_port}{req.rel_url}", data=await req.read(),
                headers={k: v for k, v in req.headers.items() if k.lower() not in drop},
                allow_redirects=False) as r:
            body = await r.read()
            seen.append((req.method, req.path, r.status, "authorization" in req.headers))
            if r.status >= 500:
                print(f"  TX.WTF answered {r.status}: {req.method} {req.path}")
            skip = {"content-length", "transfer-encoding", "content-encoding", "connection"}
            return web.Response(status=r.status, body=body,
                                headers={k: v for k, v in r.headers.items() if k.lower() not in skip})

    app = web.Application(client_max_size=64 << 20)
    app.router.add_get("/relay-ws", relay)
    app.router.add_get("/apps/sublevels/", lambda r: web.FileResponse(f"{webdir}/index.html"))
    app.router.add_static("/apps/sublevels/", webdir)
    app.router.add_route("*", "/{tail:.*}", txwtf)
    return app


async def page_state(page, keys: list[str]) -> dict:
    """The values of KEYS in the page's state (under the shell's prefix), by ariadneWeb.watchUi
    (arigl-web 4.0.15+): asked, then read from the next frame's report, then no longer asked."""
    try:
        await page.evaluate("keys => ariadneWeb.watchUi(keys)", keys)
        await page.wait_for_function(
            "keys => ariadneWeb.ui && ariadneWeb.ui.state && keys.every(k => k in ariadneWeb.ui.state)",
            arg=keys, timeout=15_000)
        got = await page.evaluate("() => ariadneWeb.ui.state")
        await page.evaluate("() => ariadneWeb.watchUi(null)")
        return got
    except Exception as e:  # an older page, or one that stopped drawing
        return {"(no report)": str(e)}


async def why_nothing_came(page) -> None:
    """What the page knows and the console doesn't say: its warnings, the shell's catalog (each
    entry's app: open, refused, closed, with why), and the notification feed, where a refused mount
    goes ("Not opened: URI: why")."""
    warnings = await page.evaluate("() => JSON.stringify((window.ariadneWeb && ariadneWeb.warnings) || [])")
    print(f"  page warnings: {warnings}")
    rows = await page_state(page, [f"shell.catalog.{i}.{k}" for i in range(4) for k in ("uri", "slug", "id")])
    print(f"  shell catalog: {json.dumps(rows)}")
    ids = sorted({v for k, v in rows.items() if k.endswith(".id") and v} | {"sublevels", "nicotina"})
    apps = await page_state(page, [f"shell.apps.{i}.{k}" for i in ids
                                   for k in ("uri", "status", "error", "principal", "name")])
    print(f"  shell apps: {json.dumps(apps)}")
    feed = await page_state(page, ["notify.count", "notify.unread", "notify.worst", "notify.rev"]
                            + [f"notify.items.{n}.{k}" for n in range(1, 41) for k in ("level", "source", "text")])
    print(f"  notifications: count {feed.get('notify.count')}, unread {feed.get('notify.unread')}, "
          f"worst {feed.get('notify.worst')}")
    for n in range(1, 41):
        text = feed.get(f"notify.items.{n}.text")
        if text:
            print(f"  notification {n}: [{feed.get(f'notify.items.{n}.level')}] "
                  f"{feed.get(f'notify.items.{n}.source')}: {text}")


async def browse(url: str, password: str, shots: str, seen: list, helpers: list[str]) -> list[str]:
    from playwright.async_api import async_playwright

    lines: list[str] = []
    failures: list[str] = []

    async def until(text: str, seconds: float) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if any(text in line for line in lines):
                return True
            await asyncio.sleep(0.25)
        return False

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        page = await browser.new_page(viewport={"width": 800, "height": 600})
        page.on("console", lambda m: lines.append(m.text))
        await page.goto(url)
        # ... and Messages' encrypted conversations, the page's copy (DM1: no keys in a browser)
        checks = [("relay: joined", 90), (f"sublevels: hub: {HUB_NAME}", 60),
                  ("sublevels: encrypted messages: locked: a browser keeps no keys", 30)]
        for text, seconds in checks:
            if not await until(text, seconds):
                failures.append(f"never saw {text!r}")
        if not failures:
            # nicotina's sign-in window (its first view for a guest): the page's loading overlay
            # lingers a few seconds and eats clicks, so wait it out; then each press is held over
            # a few frames, as ImGui wants, and the keys are real key events (SDL's text input).
            await page.wait_for_function("window.ariadneWeb && window.ariadneWeb.state === 'running'",
                                         timeout=60_000)
            await asyncio.sleep(6)
            await page.screenshot(path=os.path.join(shots, "1-start.png"))

            async def title_bar():
                from io import BytesIO

                from PIL import Image
                left, top, right, bottom = SIGNIN_TITLE
                png = await page.screenshot(clip={"x": left, "y": top, "width": right - left,
                                                  "height": bottom - top})
                return Image.open(BytesIO(png)).convert("RGB")

            def same(a, b) -> bool:
                """Whether two crops show the same thing (a small tolerance for anti-aliasing)."""
                from PIL import ImageChops, ImageStat
                return max(ImageStat.Stat(ImageChops.difference(a, b)).mean) < 6

            async def press(x, y):
                await page.mouse.move(x, y)
                await page.mouse.down()
                await asyncio.sleep(0.15)
                await page.mouse.up()
                await asyncio.sleep(0.3)

            # Where nicotina's sign-in window lays its fields out in an 800x600 page (arigl's own
            # fonts, so the same on every Chromium): Username, Password, then its Sign in button.
            # The central window to the front (a click on its chat), as a user would: nicotina's
            # window goes under it. The shell's Windows menu must bring it back (libcvc#1715).
            reference = await title_bar()
            await press(*HUB_CHAT)
            await page.screenshot(path=os.path.join(shots, "1b-hub-in-front.png"))
            if same(await title_bar(), reference):
                failures.append("the hub's window didn't come in front of nicotina's sign-in")
            at = None
            for i in range(MENU_STEPS):
                await press(*WINDOWS_MENU)
                if i == 0:
                    await page.screenshot(path=os.path.join(shots, "1c-windows-menu.png"))
                await press(MENU_X, MENU_FIRST + i * MENU_STEP)
                await asyncio.sleep(0.5)
                if same(await title_bar(), reference):
                    at = MENU_FIRST + i * MENU_STEP
                    break
                await page.keyboard.press("Escape")  # a menu left open, or a window it opened
            await page.screenshot(path=os.path.join(shots, "1d-txwtf-in-front.png"))
            if at is None:
                failures.append("no Windows menu entry brought nicotina's sign-in back in front")
            else:
                print(f"  the Windows menu's entry at y={at} brought nicotina's sign-in back in front")
            await press(*SIGNIN_USER)
            await page.keyboard.type(USER, delay=60)
            await press(*SIGNIN_PASSWORD)
            await page.keyboard.type(password, delay=60)
            await page.screenshot(path=os.path.join(shots, "2-form.png"))
            await press(*SIGNIN_BUTTON)
            if not await until(f"sublevels: you are: {USER} (linked)", 60):
                failures.append(f"signing in as {USER} in nicotina didn't link the hub connection")
            end = time.time() + 60
            while time.time() < end and not any(
                    p.startswith("/social/timeline") and st == 200 and auth for _, p, st, auth in seen):
                await asyncio.sleep(0.5)
            if not any(p.startswith("/social/timeline") and st == 200 and auth for _, p, st, auth in seen):
                failures.append("nicotina never loaded its feed signed in (GET /social/timeline)")
            await page.screenshot(path=os.path.join(shots, "3-signed-in.png"))
        # libcvc's page helpers, which arigl.js loads only when a picture comes in or a conference
        # opens its audio: the page loads each here instead, from the same place.
        for name in helpers:
            why = await page.evaluate(LOAD_HELPER, name)
            if why:
                failures.append(f"the page can't load {name}: {why}")
            else:
                print(f"  the page loads {name}")
        bad = [m for m in lines if "Not opened" in m or "refused" in m]
        failures += [f"console: {m}" for m in bad]
        if failures:
            state = await page.evaluate("window.ariadneWeb ? JSON.stringify({state: ariadneWeb.state,"
                                        " log: ariadneWeb.log.slice(-20)}) : 'no ariadneWeb'")
            print(f"  page: {state}")
            print("\n".join(f"  console (all): {m}" for m in lines[-30:]))
            await why_nothing_came(page)
            await page.screenshot(path=os.path.join(shots, "failed.png"))
        await browser.close()
    print("\n".join(f"  console: {m}" for m in lines if m.startswith(("sublevels:", "relay:"))))
    return failures


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    deps, nicotina, arigl_web, shell_doc = (os.path.abspath(a) for a in argv)
    work = tempfile.mkdtemp(prefix="web-smoke-")
    shots = os.environ.get("WEB_SMOKE_OUT", work)
    os.makedirs(shots, exist_ok=True)
    hub, ports = start_hub(deps, work)
    password = "Aa1#" + secrets.token_urlsafe(12)  # this run's only, never printed
    try:
        register(ports["tx"], password)
        (port,) = free_ports(1)
        origin = f"http://localhost:{port}"
        out = os.path.join(work, "web")
        subprocess.run(["bash", os.path.join(REPO, "client", "web", "build.sh"), out,
                        "--nicotina", nicotina, "--arigl-web", arigl_web, "--origin", origin,
                        "--room", "standup", "--shell-doc", shell_doc], check=True,
                       stdout=subprocess.DEVNULL)
        # Every page helper the package has, staged as it is (each is optional).
        helpers = sorted(f for f in os.listdir(arigl_web) if re.fullmatch(r"cvc-[a-z0-9-]+\.js", f))
        unstaged = [f for f in helpers if not os.path.isfile(os.path.join(out, f))
                    or not filecmp.cmp(os.path.join(arigl_web, f), os.path.join(out, f), shallow=False)]
        if unstaged:
            print(f"web: FAIL build.sh didn't stage {', '.join(unstaged)} from {arigl_web}")
            return 1

        async def run() -> list[str]:
            seen: list = []
            runner = web.AppRunner(same_origin(out, ports["ws"], ports["tx"], seen))
            await runner.setup()
            await web.TCPSite(runner, "localhost", port).start()
            try:
                return await browse(f"{origin}/apps/sublevels/", password, shots, seen, helpers)
            finally:
                await runner.cleanup()

        failures = asyncio.run(run())
    finally:
        hub.terminate()
        try:
            hub.wait(15)
        except subprocess.TimeoutExpired:
            hub.kill()
    for f in failures:
        print(f"web: FAIL {f}")
    if failures:
        log = open(os.path.join(work, "hub.log")).read()
        errors = tracebacks(log)
        if errors:  # the log's tail is its shutdown: name each error the hub raised, too
            print(f"hub.log: {len(errors)} traceback(s); their errors:")
            print("\n".join(f"  {e}" for e in dict.fromkeys(errors)))
        print(log[-3000:])
        return 1
    print("web: PASS the page joins, shows the hub, runs nicotina beside it; nicotina's sign-in "
          "links the hub connection, and nicotina loads its feed; the page loads "
          + (", ".join(helpers) or "no page helper (the package has none)"))
    if shots == work:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
