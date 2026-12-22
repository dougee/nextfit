"""Headed, local-only Playwright sessions for the Maple Ridge portal."""
import fcntl
import json
import os
import secrets
import select
import stat
import sys
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from .calendar import BASE, CALENDAR

CHECKOUT_ORIGIN = "https://store-ca.perfectmind.com"
PORTAL_ORIGINS = (BASE, CHECKOUT_ORIGIN)
RECAPTCHA_ORIGIN = "https://www.google.com"
RECAPTCHA_ANCHOR = "/recaptcha/api2/anchor"
RECAPTCHA_CHALLENGE = "/recaptcha/api2/bframe"
RECAPTCHA_DIAGNOSTIC_ORIGINS = (
    RECAPTCHA_ORIGIN, "https://www.gstatic.com", "https://recaptcha.google.com", "https://www.recaptcha.net",
)
BROWSER_ENGINES = ("chromium", "firefox")
DEFAULT_BROWSER = "firefox"


class SessionError(RuntimeError):
    """Only fixed diagnostics may leave the authenticated session."""


def same_origin(url, origin=BASE):
    try:
        actual, expected = urlsplit(url), urlsplit(origin)
        return (actual.scheme, actual.netloc) == (expected.scheme, expected.netloc)
    except ValueError:
        return False


def portal_origin(url):
    return next((origin for origin in PORTAL_ORIGINS if same_origin(url, origin)), None)


def recaptcha_frame_path(url):
    if url and same_origin(url, RECAPTCHA_ORIGIN):
        path = urlsplit(url).path
        if path in {RECAPTCHA_ANCHOR, RECAPTCHA_CHALLENGE}:
            return path
    return None


def checkout_recaptcha_navigation(request):
    path = recaptcha_frame_path(request.url)
    if request.method != "GET" or path is None:
        return False
    try:
        frame = request.frame
        parent = frame.parent_frame
        if path == RECAPTCHA_CHALLENGE and parent is not None and recaptcha_frame_path(parent.url) == RECAPTCHA_ANCHOR:
            parent = parent.parent_frame
        return (parent is not None and same_origin(parent.url, CHECKOUT_ORIGIN)
                and parent.parent_frame == frame.page.main_frame and same_origin(frame.page.main_frame.url, BASE))
    except PlaywrightError:
        return False


def disallowed_navigation(request):
    return (request.is_navigation_request() and portal_origin(request.url) is None
            and not checkout_recaptcha_navigation(request))


def _portal_storage(state):
    domains = {urlsplit(origin).hostname for origin in PORTAL_ORIGINS}
    domains |= {"." + host for host in domains} | {".perfectmind.com"}
    return {
        "cookies": [cookie for cookie in state["cookies"] if cookie["domain"] in domains],
        "origins": [entry for entry in state["origins"] if portal_origin(entry["origin"])],
    }


def storage_filename(engine):
    if engine not in BROWSER_ENGINES:
        raise SessionError("Choose Chromium or Firefox for the authenticated browser.")
    return f"storage_state.{engine}.json"


class LocalSession:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise SessionError("The local PerfectMind session directory must be owned by you and use mode 0700.")

    @contextmanager
    def private_file(self, name, flags):
        fd = os.open(self.directory / name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                raise SessionError("PerfectMind session files must be private, regular files using mode 0600.")
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def exclusive(self):
        with self.private_file("browser.lock", os.O_RDWR | os.O_CREAT) as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SessionError("Another NextFit PerfectMind session is open.") from None
            yield

    def load(self, name):
        try:
            with self.private_file(name, os.O_RDONLY) as fd, open(fd, encoding="utf-8", closefd=False) as stream:
                return json.load(stream)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise SessionError("A private PerfectMind configuration file could not be read.") from None

    def load_state(self, engine):
        state = self.load(storage_filename(engine))
        if state is None and engine == "chromium":
            state = self.load("storage_state.json")
        try:
            return _portal_storage(state) if state is not None else None
        except (TypeError, KeyError, AttributeError):
            raise SessionError("The saved PerfectMind browser state is invalid.") from None

    def save_state(self, context, engine):
        state = _portal_storage(context.storage_state(indexed_db=True))
        self._save_json(storage_filename(engine), state)

    def save_account(self, account):
        self._save_json("account.json", account)

    def _save_json(self, filename, value):
        # Keep NamedTemporaryFile's 0600 mode and atomically replace any old state.
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False) as pending:
            path = Path(pending.name)
            try:
                json.dump(value, pending)
                pending.flush()
                os.fsync(pending.fileno())
                os.replace(path, self.directory / filename)
            finally:
                path.unlink(missing_ok=True)

    def account_key(self):
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL
        try:
            with self.private_file("account.key", flags) as fd:
                key = secrets.token_bytes(32)
                with open(fd, "wb", closefd=False) as stream:
                    stream.write(key)
                    stream.flush()
                    os.fsync(fd)
                return key
        except FileExistsError:
            with self.private_file("account.key", os.O_RDONLY) as fd:
                key = os.read(fd, 33)
            if len(key) != 32:
                raise SessionError("The local account binding key is invalid.")
            return key

    def forget(self, engine):
        (self.directory / storage_filename(engine)).unlink(missing_ok=True)
        if engine == "chromium":
            (self.directory / "storage_state.json").unlink(missing_ok=True)


class BrowserDiagnostics:
    """Count fixed event categories without retaining URLs or message bodies."""

    def __init__(self):
        self.counts = Counter()

    @staticmethod
    def host(url):
        origin = portal_origin(url)
        if origin is None:
            origin = next((candidate for candidate in RECAPTCHA_DIAGNOSTIC_ORIGINS
                           if same_origin(url, candidate) and urlsplit(url).path.startswith("/recaptcha/")), None)
        return urlsplit(origin).hostname if origin else "other destination"

    def navigation_blocked(self, request):
        self.counts[self.host(request.url), "navigation blocked by NextFit"] += 1

    def recaptcha_navigation_allowed(self, request):
        self.counts[self.host(request.url), "checkout reCAPTCHA frame allowed"] += 1

    def response(self, response):
        if response.request.is_navigation_request() or (self.host(response.url) != "other destination" and response.status >= 400):
            self.counts[self.host(response.url), f"HTTP {response.status}"] += 1

    def request_failed(self, request):
        if not request.is_navigation_request() and self.host(request.url) == "other destination":
            return
        codes = (
            "ERR_ABORTED", "ERR_FAILED", "ERR_BLOCKED_BY_CLIENT", "ERR_BLOCKED_BY_RESPONSE",
            "ERR_NAME_NOT_RESOLVED", "ERR_CONNECTION_REFUSED", "ERR_TIMED_OUT",
            "NS_ERROR_FAILURE", "NS_BINDING_ABORTED", "NS_ERROR_UNKNOWN_HOST",
        )
        failure = request.failure or ""
        code = next((code for code in codes if failure == code or failure == "net::" + code), "request failed")
        self.counts[self.host(request.url), code] += 1

    def console(self, message):
        if message.type not in {"error", "warning"}:
            return
        markers = (
            ("content security policy", "content security policy"), ("frame-ancestors", "frame policy"),
            ("x-frame-options", "frame policy"), ("cookie", "cookie warning"),
            ("cors", "cross-origin resource"), ("recaptcha", "reCAPTCHA browser warning or error"),
            ("failed to load resource", "resource load"),
        )
        body = message.text.lower()
        category = next((category for marker, category in markers if marker in body), "other browser warning or error")
        self.counts[self.host(message.location.get("url", "")), category] += 1

    def frame(self, frame):
        if portal_origin(frame.url):
            kind = "frame loaded" if frame.parent_frame else "page loaded"
            self.counts[self.host(frame.url), kind] += 1

    def checkout_challenge(self, code):
        category = {"recaptcha_manual": "manual reCAPTCHA verification required",
                    "recaptcha_unavailable": "reCAPTCHA service unavailable"}.get(code)
        if category:
            self.counts[self.host(CHECKOUT_ORIGIN), category] += 1

    def report(self, engine):
        print(f"{engine} browser diagnostics", flush=True)
        for (host, event), count in sorted(self.counts.items()):
            print(f"{host} | {event} | {count}", flush=True)


def install_navigation_guard(context, diagnostics=None):
    def guard(route):
        request = route.request
        if disallowed_navigation(request):
            if diagnostics is not None:
                diagnostics.navigation_blocked(request)
            route.abort()
        else:
            if diagnostics is not None and request.is_navigation_request() and recaptcha_frame_path(request.url):
                diagnostics.recaptcha_navigation_allowed(request)
            route.fallback()

    context.route("**/*", guard)


@contextmanager
def headed_page(storage_state=None, *, engine=DEFAULT_BROWSER, diagnostics=None):
    from playwright.sync_api import sync_playwright

    if os.environ.get("DEBUG") or os.environ.get("PWDEBUG"):
        raise SessionError("Unset DEBUG and PWDEBUG before opening an authenticated browser.")
    storage_filename(engine)
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=False)
        try:
            context = browser.new_context(
                timezone_id="America/Vancouver", locale="en-CA", storage_state=storage_state,
                accept_downloads=False, service_workers="block",
            )
            context.set_default_timeout(7000)
            install_navigation_guard(context, diagnostics)
            page = context.new_page()
            if diagnostics is not None:
                context.on("requestfailed", diagnostics.request_failed)
                context.on("response", diagnostics.response)
                page.on("console", diagnostics.console)
                page.on("framenavigated", diagnostics.frame)
            yield page
        finally:
            browser.close()


def ask_in_terminal(page, prompt, *, timeout=600):
    """Keep routing and browser events active while the owner reviews the page."""
    from time import monotonic

    if not sys.stdin.isatty():
        raise SessionError("Run this command from a local interactive terminal.")
    print(prompt, flush=True)
    deadline = None if timeout is None else monotonic() + timeout
    while not page.is_closed() and portal_origin(page.url) and (deadline is None or monotonic() < deadline):
        if select.select([sys.stdin], [], [], 0)[0]:
            line = sys.stdin.readline()
            return line.strip() if line else None
        page.wait_for_timeout(125)
    return None


def walkthrough(session, *, engine=DEFAULT_BROWSER, fresh=False, save=False, review_url=None,
                review_check=None, final_check=None, check_prompt=None, diagnostics=None):
    if not sys.stdin.isatty():
        raise SessionError("Run this command from a local interactive terminal.")
    with session.exclusive():
        state = None if fresh else session.load_state(engine)
        with headed_page(state, engine=engine, diagnostics=diagnostics) as page:
            page.on("popup", lambda popup: popup.close())
            page.goto(CALENDAR)
            if review_url:
                page.goto(review_url)
                if review_check is not None:
                    review_check(page)
            if final_check is not None:
                answer = ask_in_terminal(page, check_prompt)
                if answer != "CHECK":
                    raise SessionError("The inspection ended before the requested controls could be checked.")
                final_check(page)
            if save:
                answer = ask_in_terminal(
                    page, "Use the portal in the browser and stop before final submission. When signed in, "
                    "type SAVE to retain this browser's session or press Enter to close.",
                )
                if answer != "SAVE" or not portal_origin(page.url):
                    raise SessionError("Session setup ended before storage was approved.")
                session.save_state(page.context, engine)
            elif final_check is None:
                ask_in_terminal(
                    page, "Inspect the portal in the browser. Stop before final submission. Press Enter here to close.",
                )
