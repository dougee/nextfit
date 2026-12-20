"""Browser contract tests on synthetic HTML. Every request is fulfilled or aborted in-process."""
from dataclasses import replace
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
import unittest

from playwright.sync_api import sync_playwright

from nextfit.booking import run_booking
from nextfit.booking_store import BookingLedger
from nextfit.calendar import BASE, EXTRACT, parse_rows
from nextfit.perfectmind_booking import OccurrenceFields, PlaywrightBooking, Workflow
from nextfit.perfectmind_session import (
    CHECKOUT_ORIGIN, BrowserDiagnostics, LocalSession, install_navigation_guard, portal_origin,
)
from nextfit.store import Store
from test_booking import ACCOUNT, CLASS
from test_nextfit import CLOCK, ROW


FIELDS = OccurrenceFields(".class-id", ".class-name", ".start", ".room")
WORKFLOW = Workflow(
    history_url=BASE + "/fixture/history", history_ready="#complete-history", history_rows=".registration",
    registered_label="Registered", history_status=".registered", history_reference=".reference",
    history_participant=".attendee", history_occurrence=FIELDS, account="#account", login="#sign-in",
    challenges=("#challenge", "#consent"), landing="#landing", landing_occurrence=FIELDS,
    availability="#availability", available_label="Available", begin="#begin",
    selection="#selection", participant_select="#participant", membership_select="#pass", advance="#advance",
    checkout="#review", checkout_items=".item", checkout_occurrence=FIELDS, checkout_participants=".attendee",
    checkout_availability="#review-availability",
    checkout_membership="#membership", membership_state="#validity", active_label="Active",
    amount_due="#amount-due", payment_state="#pay-state", no_payment_label="No payment required",
    payment_controls=("#card-number",), submit="#submit",
)


def occurrence_markup(location=CLASS["location"]):
    return "".join(
        f'<span class="{selector[1:]}">{escape(value)}</span>'
        for selector, value in zip(
            (FIELDS.identifier, FIELDS.name, FIELDS.start, FIELDS.location),
            (CLASS["id"], CLASS["name"], CLASS["start"], location),
        )
    )


class BrowserContract:
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        engine = getattr(cls.playwright, cls.engine)
        if not Path(engine.executable_path).is_file():
            raise unittest.SkipTest(f"Playwright {cls.engine} is not installed")
        cls.browser = engine.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.store = Store(self.directory / "isolated.db")
        self.store.import_classes([CLASS], "perfectmind", CLOCK)
        self.store.follow(CLASS["id"])
        self.store.set_settings(False, None, None)
        self.ledger = BookingLedger(self.store, lambda: CLOCK, "fixture")
        self.context = self.browser.new_context(locale="en-CA", timezone_id="America/Vancouver", service_workers="block")
        self.addCleanup(self.context.close)
        self.context.set_default_timeout(750)
        self.context.route("**/*", self.route)
        self.diagnostics = BrowserDiagnostics()
        install_navigation_guard(self.context, self.diagnostics)
        self.context.on("requestfailed", self.diagnostics.request_failed)
        self.page = self.context.new_page()
        self.page.on("console", self.diagnostics.console)
        self.portal = PlaywrightBooking(self.page, WORKFLOW)
        self.scenario = ""
        self.submissions = 0
        self.embedded = False

    def route(self, route):
        url = urlsplit(route.request.url)
        origin = portal_origin(route.request.url)
        if not origin:
            route.abort()
            return
        account = f'<p id="account">{ACCOUNT.account}</p>'
        page = account
        headers = {}
        if self.embedded and origin == CHECKOUT_ORIGIN and url.path != "/fixture/login-to-checkout":
            cookies = route.request.all_headers().get("cookie", "")
            if "fixture-checkout=signed-in" not in cookies:
                route.fulfill(status=200, content_type="text/html", body='<form id="sign-in">Sign in</form>')
                return
        if url.path == "/fixture/history":
            if self.scenario == "expired":
                page = '<form id="sign-in">Sign in</form>'
            elif self.scenario == "challenge":
                page = '<div id="challenge">Challenge</div>'
            elif self.scenario != "history changed":
                registration = ""
                if (self.submissions and self.scenario != "lost confirmation") or self.scenario == "duplicate":
                    registration = (
                        f'<section class="registration">{occurrence_markup()}'
                        f'<span class="attendee">{ACCOUNT.participant}</span><span class="registered">Registered</span>'
                        '<span class="reference">MOCK-123</span></section>'
                    )
                page += f'<section id="complete-history"><h2>All registrations</h2>{registration}</section>'
        elif route.request.url == CLASS["url"]:
            availability = "Full" if self.scenario == "unavailable" else "Available"
            page += (
                f'<section id="landing">{occurrence_markup()}<p id="availability">{availability}</p>'
                f'<a id="begin" href="/fixture/{"wrapper" if self.embedded else "selection"}">Continue to registration</a></section>'
            )
        elif origin == BASE and url.path == "/fixture/wrapper":
            frame_origin = CHECKOUT_ORIGIN if self.scenario != "foreign iframe" else "https://store-ca.perfectmind.com.invalid"
            entry = "selection" if self.scenario == "restore session" else "login-to-checkout"
            page += f'<iframe id="checkout-frame" src="{frame_origin}/fixture/{entry}?cart=private-fixture"></iframe>'
        elif origin == CHECKOUT_ORIGIN and url.path == "/fixture/login-to-checkout":
            headers["Set-Cookie"] = "fixture-checkout=signed-in; Secure; HttpOnly; SameSite=Lax; Path=/"
            page += "<script>location.replace('/fixture/selection')</script>"
        elif url.path == "/fixture/selection":
            page += (
                f'<section id="selection"><select id="participant"><option value="">Choose</option>'
                f'<option value="participant">{ACCOUNT.participant}</option></select>'
                f'<select id="pass"><option value="">Choose</option>'
                f'<option value="pass">{ACCOUNT.membership}</option></select>'
                '<a id="advance" href="/fixture/review">Review</a></section>'
            )
        elif url.path == "/fixture/review":
            participant = "Other participant" if self.scenario == "wrong participant" else ACCOUNT.participant
            location = "Another facility" if self.scenario == "wrong class" else CLASS["location"]
            validity = "Expired" if self.scenario == "expired pass" else "Active"
            total = {
                "paid": "CAD $7.00", "ambiguous": "CAD $0.00–$7.00", "missing total": "",
            }.get(self.scenario, "CAD $0.00")
            extra = '<input id="card-number">' if self.scenario == "payment form" else ""
            final_id = "unknown-submit" if self.scenario == "buttons changed" else "submit"
            page += (
                f'<section id="review"><div class="item">{occurrence_markup(location)}</div>'
                f'<p class="attendee">{participant}</p><p id="membership">{ACCOUNT.membership}</p>'
                f'<p id="validity">{validity}</p><p id="amount-due">{total}</p><p id="review-availability">Available</p>'
                f'<p id="pay-state">No payment required</p>{extra}'
                f'<a id="{final_id}" href="/fixture/receipt">Register</a></section>'
            )
            if self.scenario == "iframe console":
                page += "<script>console.warn('cookie warning at ?cart=private-fixture')</script>"
        elif url.path == "/fixture/receipt":
            self.submissions += 1
            page += "<p>Receipt</p>"
        else:
            route.abort()
            return
        route.fulfill(status=200, content_type="text/html", body=page, headers=headers)

    def status(self, approve=None):
        return run_booking(self.ledger, self.portal, ACCOUNT, CLASS["id"], approve=approve).status

    def test_dry_run_and_history_verified_submission(self):
        self.assertEqual(self.status(), "dry_run")
        self.assertEqual(self.submissions, 0)
        self.assertEqual(self.status(lambda target: True), "confirmed")
        self.assertEqual(self.submissions, 1)
        self.assertEqual(self.store.dashboard(CLOCK)["booking_history"][0]["reference"], "MOCK-123")

    def test_checkout_and_auth_fail_closed(self):
        scenarios = (
            "unavailable", "wrong class", "wrong participant", "expired pass", "paid", "ambiguous",
            "missing total", "payment form", "buttons changed", "expired", "challenge", "history changed",
        )
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                self.scenario = scenario
                self.assertEqual(self.status(lambda target: self.fail("Unexpected approval request")), "blocked")
                self.assertEqual(self.submissions, 0)

    def test_duplicate_in_history_never_submits(self):
        self.scenario = "duplicate"
        self.assertEqual(self.status(lambda target: True), "duplicate")
        self.assertEqual(self.submissions, 0)

    def test_receipt_without_history_is_unknown(self):
        self.scenario = "lost confirmation"
        self.assertEqual(self.status(lambda target: True), "unknown")
        self.assertEqual(self.submissions, 1)

    def embedded_workflow(self):
        self.embedded = True
        self.portal = PlaywrightBooking(self.page, replace(
            WORKFLOW, checkout_frame="#checkout-frame", checkout_origin=CHECKOUT_ORIGIN, selection_in_checkout=True,
        ))

    def test_embedded_checkout_dry_run_with_session_restore(self):
        self.embedded_workflow()
        self.assertEqual(self.status(), "dry_run")
        self.assertEqual(self.submissions, 0)
        session = LocalSession(self.directory / "private")
        session.save_state(self.context, self.engine)
        another = self.browser.new_context(storage_state=session.load_state(self.engine))
        self.addCleanup(another.close)
        another.route("**/*", self.route)
        install_navigation_guard(another)
        self.scenario = "restore session"
        restored = another.new_page()
        restored.goto(BASE + "/fixture/wrapper")
        restored.frame_locator("#checkout-frame").locator("#selection").wait_for(timeout=2000)

    def test_embedded_checkout_enforces_safeguards(self):
        self.embedded_workflow()
        for scenario in ("paid", "wrong participant", "expired pass", "wrong class", "duplicate"):
            with self.subTest(scenario=scenario):
                self.scenario = scenario
                expected = "duplicate" if scenario == "duplicate" else "blocked"
                self.assertEqual(self.status(lambda target: self.fail("Unexpected approval request")), expected)
                self.assertEqual(self.submissions, 0)

    def test_embedded_checkout_never_uses_an_unapproved_host(self):
        self.embedded_workflow()
        self.scenario = "foreign iframe"
        self.assertEqual(self.status(), "blocked")
        self.assertEqual(self.diagnostics.counts["other destination", "navigation blocked by NextFit"], 1)
        self.assertNotIn("private-fixture", str(self.diagnostics.counts))

    def test_embedded_console_messages_are_classified_without_raw_text(self):
        self.embedded_workflow()
        self.scenario = "iframe console"
        self.assertEqual(self.status(), "dry_run")
        self.assertIn(("store-ca.perfectmind.com", "cookie warning"), self.diagnostics.counts)
        self.assertNotIn("private-fixture", str(self.diagnostics.counts))

    def test_public_card_dom_preserves_same_course_on_different_dates(self):
        def date_card(day, date, action):
            onclick = escape(ROW["onclick"].replace("20261220", date), quote=True)
            return f"""
                <tr class="bm-marker-row"><td><h2>{day}</h2></td></tr>
                <tr class="bm-class-row"><td>
                    <h3 class="bm-class-title">Pilates</h3>
                    <div class="bm-class-header-wrapper"><span class="bm-event-description">#100674</span></div>
                    <div><img alt="Time icon"><span>08:00 am - 09:00 am</span></div>
                    <div><img alt="Location icon"><span>Maple Ridge Leisure Centre</span></div>
                    <div><img alt="Dollar sign"><span>$0.00 - $6.48</span></div>
                    <input class="bm-class-details" type="button" value="{action}" onclick="{onclick}">
                </td></tr>"""

        earlier = date_card("Sun, Dec 20th, 2026", "20261220", "Closed")
        later = date_card("Sun, Dec 27th, 2026", "20261227", "Register")
        self.page.set_content(f'<table id="classes">{earlier}{later}</table>')
        result = parse_rows(self.page.evaluate(EXTRACT))
        self.assertEqual([item["action"] for item in result.items], ["Closed", "Register"])
        self.assertEqual({item["course"] for item in result.items}, {"#100674"})
        self.assertEqual(len({item["id"] for item in result.items}), 2)


class ChromiumBrowserTest(BrowserContract, unittest.TestCase):
    engine = "chromium"


class FirefoxBrowserTest(BrowserContract, unittest.TestCase):
    engine = "firefox"
