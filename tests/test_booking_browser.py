"""Browser contract tests on synthetic HTML. Every request is fulfilled or aborted in-process."""
from dataclasses import replace
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
import unittest
from unittest.mock import patch

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from nextfit.booking import run_booking
from nextfit.booking_store import BookingError, BookingLedger
from nextfit.calendar import BASE, EXTRACT, parse_rows
from nextfit.maple_ridge_account import has_new_scheduled_activity, inspect_account_controls, read_current_activities
from nextfit.maple_ridge_confirmation import verify_confirmation
from nextfit.maple_ridge_landing import verify_landing
from nextfit.maple_ridge_registration import verify_membership_fee_step, verify_participant_step
from nextfit.maple_ridge_review import inspect_review_controls, verify_store_item
from nextfit.perfectmind_booking import ConfirmationFields, MembershipFields, OccurrenceFields, PlaywrightBooking, Workflow
from nextfit.perfectmind_session import (
    CHECKOUT_ORIGIN, RECAPTCHA_ANCHOR, RECAPTCHA_CHALLENGE, RECAPTCHA_ORIGIN,
    BrowserDiagnostics, LocalSession, install_navigation_guard, portal_origin,
)
from nextfit.store import Store
from test_booking import ACCOUNT, CLASS, PASS, TARGET
from test_nextfit import CLOCK, ROW


FIELDS = OccurrenceFields(".class-id", ".class-name", ".start", ".room")
CAPTCHA_ANCHOR_URL = RECAPTCHA_ORIGIN + RECAPTCHA_ANCHOR + "?size=invisible&probe=private-fixture"
CAPTCHA_CHALLENGE_URL = RECAPTCHA_ORIGIN + RECAPTCHA_CHALLENGE + "?probe=private-fixture"
WORKFLOW = Workflow(
    history_url=BASE + "/fixture/history", history_ready="#complete-history", history_rows=".registration",
    registered_label="Registered", history_status=".registered", history_reference=".reference",
    history_participant=".attendee", history_occurrence=FIELDS, account="#account", login="#sign-in",
    challenges=("#challenge", "#consent"), landing="#landing", landing_occurrence=FIELDS,
    availability="#availability", available_label="Available", begin="#begin",
    selection="#selection", participant_select="#participant", membership_select="#pass", advance="#advance",
    membership_fields=MembershipFields(
        "#member-options", ".membership", ".label", ".participant", ".state", ".valid-from", ".valid-through",
        ".activity", ".facility",
    ),
    checkout="#review", checkout_items=".item", checkout_occurrence=FIELDS, checkout_participants=".attendee",
    checkout_availability="#review-availability",
    checkout_membership="#membership", membership_state="#validity", active_label="Active",
    amount_due="#amount-due", payment_state="#pay-state", no_payment_label="No payment required",
    payment_controls=("#card-number",), submit="#submit",
    confirmation=ConfirmationFields("#receipt", ".completed", "Order Complete", ".attendee", FIELDS, ".order-id"),
)


def occurrence_markup(location=CLASS["location"], identifier=CLASS["id"]):
    return "".join(
        f'<span class="{selector[1:]}">{escape(value)}</span>'
        for selector, value in zip(
            (FIELDS.identifier, FIELDS.name, FIELDS.start, FIELDS.location),
            (identifier, CLASS["name"], CLASS["start"], location),
        )
        if value is not None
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
        if url.hostname == "www.google.com" and self.scenario.startswith("recaptcha"):
            route.fulfill(content_type="text/html", body="<p id='widget'>Synthetic provider frame</p>")
            return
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
            elif self.scenario == "schedule calendar only":
                page = (Path(__file__).parent / "fixtures" / "maple_ridge_my_info.html").read_text()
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
        elif url.path == "/fixture/captcha-parent":
            if origin == BASE:
                page += (
                    f'<iframe id="store" src="{CHECKOUT_ORIGIN}/fixture/captcha-parent"></iframe>'
                    f'<iframe id="outside-store" src="{CAPTCHA_ANCHOR_URL}"></iframe>'
                )
            else:
                page += (
                    f'<iframe id="provider" src="{CAPTCHA_ANCHOR_URL}"></iframe>'
                    f'<iframe id="nonwidget" src="{RECAPTCHA_ORIGIN}/search?private-fixture"></iframe>'
                )
        elif url.path == "/fixture/selection":
            annual = self.scenario == "annual replacement"
            covered_activities = "Another class" if self.scenario == "membership wrong activity" else CLASS["name"]
            covered_facilities = (
                "Another facility" if self.scenario == "membership wrong facility" else "Maple Ridge Leisure Centre"
            )
            membership = f"""
                <div id="member-options">
                  <div class="membership"><span class="label">{ACCOUNT.membership}</span>
                    <span class="participant">{ACCOUNT.participant}</span>
                    <span class="state">{"Expired" if annual else "Active"}</span>
                    <span class="valid-from">2026-12-01</span><span class="valid-through">2027-01-01</span>
                    <span class="activity">{covered_activities}</span><span class="facility">{covered_facilities}</span>
                  </div>
                  <div class="membership"><span class="label">Adult 1 Year</span>
                    <span class="participant">{ACCOUNT.participant}</span>
                    <span class="state">{"Active" if annual else "Expired"}</span>
                    <span class="valid-from">2026-12-01</span><span class="valid-through">2027-12-01</span>
                    <span class="activity">{CLASS['name']}</span><span class="facility">Maple Ridge Leisure Centre</span>
                  </div>
                </div>"""
            page += (
                f'<section id="selection"><select id="participant"><option value="">Choose</option>'
                f'<option value="participant">{ACCOUNT.participant}</option></select>'
                f'<select id="pass"><option value="">Choose</option>'
                f'<option value="pass">{ACCOUNT.membership}</option><option value="annual">Adult 1 Year</option></select>'
                + membership +
                '<a id="advance" href="/fixture/review">Review</a></section>'
            )
        elif url.path == "/fixture/review":
            participant = "Other participant" if self.scenario == "wrong participant" else ACCOUNT.participant
            location = "Another facility" if self.scenario == "wrong class" else CLASS["location"]
            identifier = CLASS["id"]
            if self.scenario in {"linked room omitted", "linked wrong identifier"}:
                location = None
                if self.scenario == "linked wrong identifier":
                    identifier = "pm:aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa:20261220"
            validity = "Expired" if self.scenario == "expired pass" else "Active"
            membership_label = "Adult 1 Year" if self.scenario == "annual replacement" else ACCOUNT.membership
            total = {
                "paid": "CAD $7.00", "ambiguous": "CAD $0.00–$7.00", "missing total": "",
                "bare zero": "$0.00",
            }.get(self.scenario, "CAD $0.00")
            extra = '<input id="card-number">' if self.scenario == "payment form" else ""
            final_id = "unknown-submit" if self.scenario == "buttons changed" else "submit"
            page += (
                f'<section id="review"><div class="item">{occurrence_markup(location, identifier)}</div>'
                f'<p class="attendee">{participant}</p><p id="membership">{membership_label}</p>'
                f'<p id="validity">{validity}</p><p id="amount-due">{total}</p><p id="review-availability">Available</p>'
                f'<p id="pay-state">No payment required</p>{extra}'
                f'<a id="{final_id}" href="/fixture/receipt">Register</a></section>'
            )
            if self.scenario == "iframe console":
                page += "<script>console.warn('cookie warning at ?cart=private-fixture')</script>"
            if self.scenario == "recaptcha challenge":
                page += f'<iframe title="reCAPTCHA challenge" src="{CAPTCHA_CHALLENGE_URL}"></iframe>'
            if self.scenario == "recaptcha unavailable":
                page += ('<div role="alert">Could not connect to the reCAPTCHA service. '
                         'Please check your internet connection and reload to get a reCAPTCHA challenge.</div>')
        elif url.path == "/fixture/receipt":
            self.submissions += 1
            if self.scenario == "missing order confirmation":
                page += "<p>Thank you</p>"
            else:
                page += (
                    f'<section id="receipt">{occurrence_markup()}<p class="completed">Order Complete</p>'
                    f'<span class="attendee">{ACCOUNT.participant}</span><span class="order-id">MOCK-123</span></section>'
                )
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
            "schedule calendar only", "membership wrong activity", "membership wrong facility",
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

    def test_annual_replacement_is_verified_at_checkout(self):
        self.scenario = "annual replacement"
        self.assertEqual(self.status(), "dry_run")
        self.assertEqual(self.store.dashboard(CLOCK)["booking_history"][0]["membership_type"], "annual")
        self.assertEqual(self.submissions, 0)

    def test_receipt_without_history_is_unknown(self):
        self.scenario = "lost confirmation"
        self.assertEqual(self.status(lambda target: True), "unknown")
        self.assertEqual(self.submissions, 1)

    def test_history_without_immediate_order_confirmation_is_uncertain(self):
        self.scenario = "missing order confirmation"
        self.assertEqual(self.status(lambda target: True), "unknown")
        self.assertEqual(self.submissions, 1)

    def test_exact_checkout_occurrence_key_carries_verified_room_forward(self):
        self.portal = PlaywrightBooking(
            self.page, replace(WORKFLOW, checkout_occurrence=replace(FIELDS, location=None)),
        )
        self.scenario = "linked wrong identifier"
        self.assertEqual(self.status(), "blocked")
        self.scenario = "linked room omitted"
        self.assertEqual(self.status(), "dry_run")
        self.assertEqual(self.submissions, 0)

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
        for scenario in ("paid", "wrong participant", "expired pass", "wrong class", "bare zero", "duplicate"):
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

    def test_recaptcha_frame_requires_the_embedded_checkout_ancestor(self):
        self.scenario = "recaptcha navigation"
        url = BASE + "/fixture/captcha-parent"
        with patch("nextfit.perfectmind_session.checkout_recaptcha_navigation", return_value=False):
            self.page.goto(url)
            self.assertEqual(self.page.frame_locator("#store").frame_locator("#provider").locator("#widget").count(), 0)
            self.assertEqual(self.diagnostics.counts["www.google.com", "navigation blocked by NextFit"], 2)
        self.diagnostics.counts.clear()
        self.page.goto(url)
        store = self.page.frame_locator("#store")
        store.frame_locator("#provider").locator("#widget").wait_for()
        self.assertEqual(self.page.frame_locator("#outside-store").locator("#widget").count(), 0)
        self.assertEqual(store.frame_locator("#nonwidget").locator("#widget").count(), 0)
        with self.assertRaises(PlaywrightError):
            self.page.goto(CAPTCHA_ANCHOR_URL)
        self.assertEqual(self.diagnostics.counts["www.google.com", "checkout reCAPTCHA frame allowed"], 1)
        self.assertEqual(self.diagnostics.counts["www.google.com", "navigation blocked by NextFit"], 2)
        self.assertEqual(self.diagnostics.counts["other destination", "navigation blocked by NextFit"], 1)
        self.assertNotIn("private-fixture", str(self.diagnostics.counts))
        self.assertIsNone(portal_origin(CAPTCHA_ANCHOR_URL))

    def test_recaptcha_checkout_pauses_before_any_submission(self):
        self.embedded_workflow()
        for self.scenario, phrase in (
            ("recaptcha challenge", "Manual reCAPTCHA verification"),
            ("recaptcha unavailable", "could not connect to reCAPTCHA"),
        ):
            with self.subTest(scenario=self.scenario):
                outcome = run_booking(self.ledger, self.portal, ACCOUNT, CLASS["id"],
                                      approve=lambda target: self.fail("The review must pause"))
                self.assertEqual(outcome.status, "blocked")
                self.assertIn(phrase, outcome.detail)
                self.assertEqual(self.submissions, 0)

    def test_recaptcha_invisible_badge_preserves_payment_and_challenge_checks(self):
        self.scenario = "recaptcha badge"
        checkout = CHECKOUT_ORIGIN + "/fixture/observed-review"
        markup = (Path(__file__).parent / "fixtures" / "maple_ridge_store_review.html").read_text()
        markup += f'<div class="grecaptcha-badge"><iframe title="reCAPTCHA" src="{CAPTCHA_ANCHOR_URL}"></iframe></div>'
        markup += f'<iframe style="display:none" title="reCAPTCHA challenge" src="{CAPTCHA_CHALLENGE_URL}"></iframe>'
        self.page.route(checkout, lambda route: route.fulfill(body=markup, content_type="text/html"))
        self.page.route(BASE + "/fixture/observed-review", lambda route: route.fulfill(
            body=f'<div id="content-wrapper"><iframe src="{checkout}"></iframe></div>', content_type="text/html",
        ))
        self.page.goto(BASE + "/fixture/observed-review")
        review = self.page.frame_locator("#content-wrapper iframe")
        review.frame_locator(".grecaptcha-badge iframe").locator("#widget").wait_for()
        self.assertTrue(inspect_review_controls(self.page).payment_clear)
        review.locator("div.checkout-payment").evaluate("node => node.insertAdjacentHTML('beforeend', '<input required>')")
        self.assertFalse(inspect_review_controls(self.page).payment_clear)
        review.locator(".grecaptcha-badge").evaluate("node => node.classList.remove('grecaptcha-badge')")
        with self.assertRaises(BookingError) as blocked:
            inspect_review_controls(self.page)
        self.assertEqual(blocked.exception.code, "recaptcha_manual")

    def test_observed_public_landing_requires_exact_occurrence_and_available_action(self):
        markup = (Path(__file__).parent / "fixtures" / "maple_ridge_class_landing.html").read_text()
        self.page.route(CLASS["url"], lambda route: route.fulfill(body=markup, content_type="text/html"))
        self.page.goto(CLASS["url"])
        self.assertEqual(verify_landing(self.page, TARGET).inner_text(), "REGISTER")
        self.page.locator(".test-room").evaluate("(element) => element.remove()")
        with self.assertRaises(BookingError) as unrelated_room:
            verify_landing(self.page, TARGET)
        self.assertEqual(unrelated_room.exception.code, "room")
        self.assertEqual(verify_landing(self.page, TARGET, require_room=False).inner_text(), "REGISTER")
        self.assertEqual(verify_landing(self.page, replace(TARGET, room_required=False)).inner_text(), "REGISTER")
        self.page.reload()
        self.page.get_by_text("2 spots left").evaluate("(element) => element.textContent = 'Full'")
        with self.assertRaises(BookingError) as unavailable:
            verify_landing(self.page, TARGET)
        self.assertEqual(unavailable.exception.code, "availability")
        self.page.get_by_text("20/12/2026", exact=True).evaluate("(element) => element.textContent = '21/12/2026'")
        with self.assertRaises(BookingError) as wrong_day:
            verify_landing(self.page, TARGET)
        self.assertEqual(wrong_day.exception.code, "occurrence")

    def test_observed_store_review_allows_only_scoped_zero_and_one_final_button(self):
        checkout = CHECKOUT_ORIGIN + "/fixture/observed-review"
        markup = (Path(__file__).parent / "fixtures" / "maple_ridge_store_review.html").read_text()
        self.page.route(checkout, lambda route: route.fulfill(body=markup, content_type="text/html"))
        self.page.route(BASE + "/fixture/observed-review", lambda route: route.fulfill(
            body=f'<div id="content-wrapper"><div><div><iframe src="{checkout}"></iframe></div></div></div>',
            content_type="text/html",
        ))
        self.page.goto(BASE + "/fixture/observed-review")
        review = inspect_review_controls(self.page)
        self.assertTrue(review.amount.approved_zero)
        self.assertEqual(review.amount.audit_fields(), ("$0.00", False))
        self.assertTrue(review.payment_clear)
        verify_store_item(self.page, TARGET, ACCOUNT.participant, "#123456")
        with self.assertRaises(BookingError):
            verify_store_item(self.page, TARGET, ACCOUNT.participant, "#123457")
        with self.assertRaises(BookingError):
            verify_store_item(self.page, TARGET, "Another participant", "#123456")

        frame = self.page.frame_locator("#content-wrapper iframe")
        frame.locator(".total-amount").evaluate("(node) => node.textContent = '-$0.00'")
        self.assertFalse(inspect_review_controls(self.page).amount.approved_zero)
        frame.locator(".total-amount").evaluate("(element) => element.textContent = 'CAD $0.00'")
        review = inspect_review_controls(self.page)
        self.assertTrue(review.amount.approved_zero)
        self.assertEqual(review.amount.audit_fields(), ("CAD $0.00", True))
        self.assertTrue(review.payment_clear)
        frame.locator(".payment-type-disabled").evaluate("(node) => node.classList.remove('payment-type-disabled')")
        self.assertFalse(inspect_review_controls(self.page).payment_clear)
        frame.locator("div.checkout-payment").evaluate("(node) => node.insertAdjacentHTML('beforeend', '<p>No payment required</p>')")
        self.assertTrue(inspect_review_controls(self.page).payment_clear)
        frame.locator("input[type=radio]").check()
        self.assertFalse(inspect_review_controls(self.page).payment_clear)
        frame.locator("input[type=radio]").evaluate("(node) => node.checked = false")
        frame.locator("div.checkout-payment").evaluate("(node) => node.insertAdjacentHTML('beforeend', '<input required autocomplete=cc-number>')")
        self.assertFalse(inspect_review_controls(self.page).payment_clear)
        frame.locator("input[autocomplete=cc-number]").evaluate("(node) => node.remove()")
        frame.locator("div.checkout-payment").evaluate("(node) => node.insertAdjacentHTML('beforeend', '<p>Recurring payment</p>')")
        self.assertFalse(inspect_review_controls(self.page).payment_clear)
        frame.get_by_text("Recurring payment").evaluate("(node) => node.remove()")
        frame.locator(".total-label").evaluate("(node) => node.insertAdjacentHTML('afterend', '<p>Balance Due: $1.00</p>')")
        with self.assertRaises(BookingError):
            inspect_review_controls(self.page)
        frame.get_by_text("Balance Due: $1.00").evaluate("(node) => node.remove()")
        frame.locator("div.checkout-payment").evaluate(
            """node => node.insertAdjacentHTML('beforeend',
               '<div id="checkout-errors" class="checkout-errors" role="alert">An error occurred. Please try again.</div>')"""
        )
        with self.assertRaises(BookingError) as failed_checkout:
            inspect_review_controls(self.page)
        self.assertEqual(failed_checkout.exception.code, "checkout_error")
        frame.locator("#checkout-errors").evaluate("node => node.remove()")
        frame.get_by_role("button", name="Place My Order").evaluate("(element) => element.after(element.cloneNode(true))")
        with self.assertRaises(BookingError):
            inspect_review_controls(self.page)

    def test_observed_activity_list_checks_coverage_account_and_expired_pass(self):
        markup = (Path(__file__).parent / "fixtures" / "maple_ridge_schedule_list.html").read_text()
        profile = BASE + "/fixture/observed-profile"
        self.page.route(profile, lambda route: route.fulfill(body=markup, content_type="text/html"))
        self.page.goto(profile)
        observed = inspect_account_controls(self.page, TARGET, expected_account=ACCOUNT.account)
        self.assertEqual(observed.active_membership_types, ("annual",))
        self.assertFalse(observed.occurrence_in_schedule)

        with self.assertRaises(BookingError) as wrong_account:
            inspect_account_controls(self.page, TARGET, expected_account="Another account")
        self.assertEqual(wrong_account.exception.code, "auth")
        self.page.get_by_text("Fictional class").evaluate("(node) => node.textContent = 'Pilates'")
        self.assertTrue(inspect_account_controls(self.page, TARGET).occurrence_in_schedule)
        self.page.locator(".k-pager-info").evaluate("(node) => node.textContent = '1 - 1 of 2 items'")
        with self.assertRaises(BookingError):
            inspect_account_controls(self.page, TARGET)

    def test_observed_confirmation_requires_exact_success_and_one_new_activity(self):
        fixtures = Path(__file__).parent / "fixtures"
        profile = BASE + "/fixture/observed-profile"
        order = BASE + "/fixture/observed-order"
        schedule = (fixtures / "maple_ridge_schedule_list.html").read_text()
        addition = (fixtures / "maple_ridge_schedule_added_activity.html").read_text()
        confirmation = (fixtures / "maple_ridge_order_confirmation.html").read_text()
        self.page.route(profile, lambda route: route.fulfill(body=schedule, content_type="text/html"))
        self.page.route(order, lambda route: route.fulfill(body=confirmation, content_type="text/html"))
        self.page.goto(profile)
        before = read_current_activities(self.page, expected_account=ACCOUNT.account)
        self.assertFalse(has_new_scheduled_activity(before, before, TARGET))

        self.page.goto(order)
        self.assertIsNone(verify_confirmation(self.page, TARGET, ACCOUNT.participant).reference)
        with self.assertRaises(BookingError):
            verify_confirmation(self.page, TARGET, "Unexpected participant")
        self.page.locator(".bm-course-primary-inner h1").evaluate("node => node.textContent = 'Pending'")
        with self.assertRaises(BookingError):
            verify_confirmation(self.page, TARGET, ACCOUNT.participant)

        self.page.goto(profile)
        self.page.locator("tbody").evaluate("(node, html) => node.insertAdjacentHTML('beforeend', html)", addition)
        self.page.locator(".k-pager-info").evaluate("node => node.textContent = '1 - 2 of 2 items'")
        after = read_current_activities(self.page, expected_account=ACCOUNT.account)
        self.assertTrue(has_new_scheduled_activity(before, after, TARGET))
        self.assertFalse(has_new_scheduled_activity(after, after, TARGET))

    def test_observed_live_participant_and_membership_fee_steps(self):
        markup = (Path(__file__).parent / "fixtures" / "maple_ridge_participant_fee_steps.html").read_text()
        url = BASE + "/fixture/participant-fees"
        self.page.route(url, lambda route: route.fulfill(body=markup, content_type="text/html"))
        self.page.goto(url)
        self.assertEqual(verify_participant_step(self.page, TARGET, ACCOUNT.participant).inner_text(), "Next")
        self.page.locator('input[name="ParticipantsFamily.EventId"]').evaluate("(node) => node.value = 'different'")
        with self.assertRaises(BookingError):
            verify_participant_step(self.page, TARGET, ACCOUNT.participant)
        self.page.locator(".bm-course-form-page").evaluate(
            "(node) => {const contents=node.querySelector('template').content.cloneNode(true); node.replaceChildren(contents);}"
        )
        annual = replace(PASS, label="Adult 1 Year")
        self.assertEqual(verify_membership_fee_step(self.page, TARGET, annual, ACCOUNT.participant).inner_text(), "Next")
        self.page.locator("#drop-in").check()
        with self.assertRaises(BookingError):
            verify_membership_fee_step(self.page, TARGET, annual, ACCOUNT.participant)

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
