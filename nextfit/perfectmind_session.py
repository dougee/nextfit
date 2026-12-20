"""Headed, local-only Playwright sessions for the Maple Ridge portal."""
import fcntl
import json
import os
import secrets
import select
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from .calendar import BASE, CALENDAR


class SessionError(RuntimeError):
    """Only fixed diagnostics may leave the authenticated session."""


def same_origin(url, origin=BASE):
    try:
        actual, expected = urlsplit(url), urlsplit(origin)
        return (actual.scheme, actual.netloc) == (expected.scheme, expected.netloc)
    except ValueError:
        return False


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

    def save_state(self, context):
        state = context.storage_state()
        hostname = urlsplit(BASE).hostname
        state["origins"] = [entry for entry in state["origins"] if same_origin(entry["origin"])]
        state["cookies"] = [
            cookie for cookie in state["cookies"]
            if hostname == cookie["domain"].lstrip(".")
            or (cookie["domain"].startswith(".") and hostname.endswith(cookie["domain"]))
        ]
        # Keep NamedTemporaryFile's 0600 mode and atomically replace any old state.
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False) as pending:
            path = Path(pending.name)
            try:
                json.dump(state, pending)
                pending.flush()
                os.fsync(pending.fileno())
                os.replace(path, self.directory / "storage_state.json")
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

    def forget(self):
        (self.directory / "storage_state.json").unlink(missing_ok=True)


@contextmanager
def headed_page(storage_state=None):
    from playwright.sync_api import sync_playwright

    if os.environ.get("DEBUG") or os.environ.get("PWDEBUG"):
        raise SessionError("Unset DEBUG and PWDEBUG before opening an authenticated browser.")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        try:
            context = browser.new_context(
                timezone_id="America/Vancouver", locale="en-CA", storage_state=storage_state,
                accept_downloads=False, service_workers="block",
            )
            context.set_default_timeout(7000)
            page = context.new_page()

            def guard(route):
                request = route.request
                if request.is_navigation_request() and not same_origin(request.url):
                    route.abort()
                else:
                    route.continue_()

            context.route("**/*", guard)
            yield page
        finally:
            browser.close()


def ask_in_terminal(page, prompt, *, timeout=600):
    """Keep routing and browser events active while the owner reviews the page."""
    from time import monotonic

    if not sys.stdin.isatty():
        raise SessionError("Run this command from a local interactive terminal.")
    print(prompt, flush=True)
    deadline = monotonic() + timeout
    while monotonic() < deadline and not page.is_closed() and same_origin(page.url):
        if select.select([sys.stdin], [], [], 0)[0]:
            line = sys.stdin.readline()
            return line.strip() if line else None
        page.wait_for_timeout(125)
    return None


def walkthrough(session, *, login=False, save=False, review_url=None):
    if not sys.stdin.isatty():
        raise SessionError("Run this command from a local interactive terminal.")
    with session.exclusive():
        state = None if login else session.load("storage_state.json")
        with headed_page(state) as page:
            page.on("popup", lambda popup: popup.close())
            page.goto(CALENDAR)
            if save:
                answer = ask_in_terminal(
                    page, "Log in manually in Chromium. When the signed-in account is visible, type SAVE here.",
                )
                if answer != "SAVE" or not same_origin(page.url):
                    raise SessionError("Session setup ended before storage was approved.")
                session.save_state(page.context)
            else:
                if review_url:
                    page.goto(review_url)
                ask_in_terminal(
                    page, "Inspect the portal in Chromium. Stop before final submission. Press Enter here to close.",
                )
