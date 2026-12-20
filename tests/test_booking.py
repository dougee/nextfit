from dataclasses import replace
from contextlib import closing
from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from playwright.sync_api import Error as PlaywrightError

from nextfit.booking import Account, Registration, Review, reconcile, run_booking, validate_review
from nextfit.booking_store import BookingError, BookingLedger, LedgerConflict, Occurrence
from nextfit.calendar import localize, opening, parse_row, stamp
from nextfit.calendar_export import calendar_export
from nextfit.perfectmind_session import LocalSession, SessionError
from nextfit.store import Store
from test_nextfit import CLOCK, ROW


ACCOUNT = Account("Test account", "Test participant", "Test monthly pass")
CLASS = parse_row(ROW)
TARGET = Occurrence.from_row(CLASS, "id")
REVIEW = Review(
    ACCOUNT.account, (ACCOUNT.participant,), ACCOUNT.membership, True,
    (Registration.for_occurrence(TARGET),), "CAD $0.00", False, True,
)


class Portal:
    def __init__(self):
        self.registered = None
        self.review_data = REVIEW
        self.on_submit = lambda: None
        self.clicks = 0
        self.history_checks = 0

    def history(self, target, account):
        self.history_checks += 1
        return self.registered

    def prepare(self, target, account):
        pass

    def review(self):
        return self.review_data

    def final_control(self, target, account):
        validate_review(self.review(), target, account)
        return self.submit

    def submit(self):
        self.clicks += 1
        self.on_submit()


class LedgerTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "isolated.db")
        self.clock = CLOCK
        self.ledger = BookingLedger(self.store, lambda: self.clock, "fixture-account-binding")
        self.store.import_classes([CLASS], "perfectmind", self.clock)
        self.store.follow(CLASS["id"])
        self.store.set_settings(False, None, None)
        self.portal = Portal()

    def book(self, approve=None):
        return run_booking(self.ledger, self.portal, ACCOUNT, CLASS["id"], approve=approve)

    def test_migration_preserves_phase_one_history(self):
        self.store.tick(self.clock)
        with closing(sqlite3.connect(self.store.path)) as db:
            db.execute("DROP TABLE booking_attempts")
        reopened = Store(self.store.path)
        self.assertEqual(reopened.dashboard(self.clock)["history"][0]["status"], "manual_ready")
        self.assertEqual(reopened.dashboard(self.clock)["booking_history"], [])

    def test_dry_run_and_declined_leave_final_control_untouched(self):
        self.assertEqual(self.book().status, "dry_run")
        self.assertEqual(self.book(lambda target: False).status, "declined")
        self.assertEqual(self.portal.clicks, 0)
        self.assertEqual(self.store.confirmed_classes(), [])

    def test_confirmation_and_export_require_history(self):
        def submit():
            stored = self.store.dashboard(self.clock)["booking_history"][0]
            self.assertEqual(stored["status"], "submitting")
            self.portal.registered = "TEST-01"

        self.portal.on_submit = submit
        self.assertEqual(self.book(lambda target: True).status, "confirmed")
        self.assertEqual(self.portal.history_checks, 3)
        entry = self.store.dashboard(self.clock)["booking_history"][0]
        self.assertEqual(entry["reference"], "TEST-01")
        export = calendar_export(self.store.confirmed_classes())
        self.assertIn("DTSTART:20261220T150000Z", export)
        self.assertNotIn("TEST-01", export)
        with self.assertRaises(LedgerConflict):
            self.book(lambda target: True)
        self.assertEqual(self.portal.clicks, 1)

    def test_existing_registration_blocks_checkout(self):
        self.portal.registered = ""
        self.assertEqual(self.book(lambda target: True).status, "duplicate")
        self.assertEqual(self.portal.history_checks, 1)
        self.assertEqual(self.portal.clicks, 0)
        self.assertEqual(self.store.confirmed_classes(), [])

    def test_duplicate_appearing_during_review_blocks_submission(self):
        def approve(target):
            self.portal.registered = "TEST-01"
            return True

        self.assertEqual(self.book(approve).status, "duplicate")
        self.assertEqual(self.portal.clicks, 0)

    def test_supervised_success_never_enables_a_second_occurrence(self):
        def submit():
            self.portal.registered = "TEST-01"

        self.portal.on_submit = submit
        self.assertEqual(self.book(lambda target: True).status, "confirmed")
        another = parse_row({**ROW, "day": "Sun, Dec 27th, 2026",
                             "onclick": ROW["onclick"].replace("20261220", "20261227")})
        self.clock += timedelta(days=7)
        self.store.import_classes([another], "perfectmind", self.clock)
        with self.assertRaisesRegex(LedgerConflict, "first supervised registration"):
            self.ledger.claim(another["id"], "supervised")
        self.assertEqual(self.portal.clicks, 1)

    def test_transient_pre_submit_failure_has_cooldown(self):
        def offline(target, account):
            raise PlaywrightError("Synthetic checkout navigation failure")

        self.portal.prepare = offline
        self.assertEqual(self.book().status, "blocked")
        with self.assertRaisesRegex(LedgerConflict, "Wait one minute"):
            self.book()
        self.clock += timedelta(minutes=1)
        self.assertEqual(self.book().status, "blocked")
        self.assertEqual(self.portal.clicks, 0)

    def test_checkout_change_or_pause_during_approval(self):
        def price_changes(target):
            self.portal.review_data = replace(REVIEW, amount_due="CAD $5.00")
            return True

        self.assertEqual(self.book(price_changes).status, "blocked")
        self.portal.review_data = REVIEW

        def pause(target):
            self.store.set_settings(True, None, None)
            return True

        self.assertEqual(self.book(pause).status, "blocked")
        self.assertEqual(self.portal.clicks, 0)

    def test_uncertain_submission_never_replays(self):
        def lost():
            raise PlaywrightError("Synthetic private browser diagnostic")

        self.portal.on_submit = lost
        result = self.book(lambda target: True)
        self.assertEqual(result.status, "unknown")
        self.assertNotIn("Synthetic private", str(self.store.dashboard(self.clock)))
        with self.assertRaises(LedgerConflict):
            self.book()
        self.assertEqual(reconcile(self.ledger, self.portal, ACCOUNT, result.attempt_id).status, "unknown")
        self.portal.registered = "TEST-02"
        self.assertEqual(reconcile(self.ledger, self.portal, ACCOUNT, result.attempt_id).status, "confirmed")
        self.assertEqual(self.portal.clicks, 1)

    def test_restart_before_or_at_submission(self):
        for state in ("preparing", "review", "submitting"):
            with self.subTest(state=state):
                attempt, target = self.ledger.claim(CLASS["id"], "supervised")
                self.ledger.bind_account()
                if state != "preparing":
                    self.ledger.set_status(attempt, {"preparing"}, "review", "review")
                if state == "submitting":
                    self.ledger.begin_submission(attempt, target)
                reopened = Store(self.store.path)
                ledger = BookingLedger(reopened, lambda: self.clock, "fixture-account-binding")
                with self.assertRaises(LedgerConflict):
                    ledger.claim(CLASS["id"], "supervised")
                self.clock += timedelta(minutes=5)
                ledger.recover()
                row = next(row for row in reopened.dashboard(self.clock)["booking_history"] if row["attempt_id"] == attempt)
                self.assertEqual(row["status"], "unknown" if state == "submitting" else "interrupted")
                if state == "submitting":
                    self.assertEqual(ledger.uncertain(attempt), target)
                    with self.assertRaises(LedgerConflict):
                        ledger.claim(CLASS["id"], "supervised")
                self.clock += timedelta(minutes=1)

    def test_same_account_required_after_first_verified_review(self):
        self.book()
        second = BookingLedger(self.store, lambda: self.clock, "different-binding")
        with self.assertRaisesRegex(BookingError, "configured account"):
            second.claim(CLASS["id"], "dry_run")

    def test_rule_holiday_staleness_and_window_are_rechecked(self):
        start = datetime.fromisoformat(CLASS["start"])
        self.clock = opening(start) - timedelta(seconds=1)
        self.store.import_classes([CLASS], "perfectmind", self.clock)
        with self.assertRaises(BookingError):
            self.ledger.eligible(CLASS["id"])
        self.clock += timedelta(seconds=1)
        self.assertEqual(self.ledger.eligible(CLASS["id"]), TARGET)
        self.store.set_settings(False, "2026-12-20", "2026-12-20")
        with self.assertRaises(BookingError):
            self.ledger.eligible(CLASS["id"])
        self.store.set_settings(False, None, None)
        rule = self.store.dashboard(self.clock)["rules"][0]
        self.store.toggle_rule(rule["id"], False)
        with self.assertRaises(BookingError):
            self.ledger.eligible(CLASS["id"])
        self.store.toggle_rule(rule["id"], True)
        self.clock += timedelta(hours=24)
        with self.assertRaises(BookingError):
            self.ledger.eligible(CLASS["id"])
        self.clock = start
        self.store.import_classes([CLASS], "perfectmind", self.clock)
        with self.assertRaises(BookingError):
            self.ledger.eligible(CLASS["id"])

    def test_fifty_elapsed_hours_across_clock_change(self):
        spring = parse_row({**ROW, "day": "Sun, Mar 8th, 2026",
                            "onclick": ROW["onclick"].replace("20261220", "20260308")})
        start = localize(datetime(2026, 3, 8, 8))
        self.clock = opening(start) - timedelta(seconds=1)
        self.store.import_classes([spring], "perfectmind", self.clock)
        self.store.follow(spring["id"])
        with self.assertRaises(BookingError):
            self.ledger.eligible(spring["id"])
        self.clock += timedelta(seconds=1)
        self.assertEqual(self.ledger.eligible(spring["id"]).start, stamp(start))


class ReviewTest(unittest.TestCase):
    def test_reject_unsafe_checkout(self):
        for changes in (
            {"amount_due": "CAD $0.00 - $6.48"}, {"amount_due": "$0.00"},
            {"amount_due": ""}, {"amount_due": "CAD $0.01"}, {"amount_due": "USD $0.00"},
            {"account": "Different account"}, {"participants": ("Wrong participant",)},
            {"participants": (ACCOUNT.participant, ACCOUNT.participant)}, {"membership_valid": False},
            {"membership": "Another pass"}, {"payment_required": True}, {"items": ()}, {"available": False},
            {"items": REVIEW.items * 2}, {"items": (replace(REVIEW.items[0], start="another date"),)},
        ):
            with self.subTest(changes=changes), self.assertRaises(BookingError):
                validate_review(replace(REVIEW, **changes), TARGET, ACCOUNT)


class SessionTest(unittest.TestCase):
    def test_booking_defaults_to_firefox_and_keeps_chromium_selectable(self):
        from nextfit.booking_cli import arguments

        with patch.dict(os.environ, clear=True):
            self.assertEqual(arguments(["login"]).browser, "firefox")
        with patch.dict(os.environ, NEXTFIT_BOOKING_BROWSER="chromium"):
            self.assertEqual(arguments(["login"]).browser, "chromium")
            self.assertEqual(arguments(["--browser", "firefox", "login"]).browser, "firefox")

    def test_checkout_origin_requires_the_exact_https_host(self):
        from nextfit.perfectmind_session import CHECKOUT_ORIGIN, portal_origin

        self.assertEqual(portal_origin(CHECKOUT_ORIGIN + "/test"), CHECKOUT_ORIGIN)
        for url in (
            "http://store-ca.perfectmind.com",
            "https://store-ca.perfectmind.com.invalid",
            "https://store-ca.perfectmind.com:444",
            "https://other.perfectmind.com",
            "https://store-ca.perfectmind.com@unrelated.example",
        ):
            with self.subTest(url=url):
                self.assertIsNone(portal_origin(url))

    def test_private_state_and_single_process_lock(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "private"
            session = LocalSession(path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            with session.exclusive():
                with self.assertRaises(SessionError), LocalSession(path).exclusive():
                    self.fail("A second lock was acquired")
                self.assertEqual(session.account_key(), session.account_key())
            self.assertEqual((path / "account.key").stat().st_mode & 0o777, 0o600)
            os.chmod(path, 0o755)
            with self.assertRaises(SessionError):
                LocalSession(path)

    def test_state_filters_origins_and_rejects_read_through_symlink(self):
        from nextfit.calendar import BASE
        from nextfit.perfectmind_session import CHECKOUT_ORIGIN

        class Context:
            def storage_state(self, *, indexed_db):
                if not indexed_db:
                    raise AssertionError("The snapshot should include IndexedDB")
                return {
                    "cookies": [
                        {"domain": "cityofmapleridge.perfectmind.com"},
                        {"domain": "store-ca.perfectmind.com", "sameSite": "Lax", "secure": True},
                        {"domain": ".perfectmind.com"},
                        {"domain": ".com"},
                        {"domain": "unrelated.example"},
                    ],
                    "origins": [{"origin": BASE}, {"origin": CHECKOUT_ORIGIN}, {"origin": "https://unrelated.example"}],
                }

        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "private"
            session = LocalSession(path)
            with session.exclusive():
                session.save_state(Context(), "chromium")
                self.assertEqual((path / "storage_state.chromium.json").stat().st_mode & 0o777, 0o600)
                self.assertIsNone(session.load_state("firefox"))
                state = session.load_state("chromium")
                self.assertEqual(state["cookies"], Context().storage_state(indexed_db=True)["cookies"][:3])
                self.assertEqual(state["origins"], [{"origin": BASE}, {"origin": CHECKOUT_ORIGIN}])
                (path / "storage_state.chromium.json").rename(path / "storage_state.json")
                self.assertEqual(session.load_state("chromium"), state)
                self.assertIsNone(session.load_state("firefox"))
                session.save_state(Context(), "firefox")
                session.forget("chromium")
                self.assertIsNotNone(session.load_state("firefox"))
                (path / "storage_state.json").symlink_to(path / "browser.lock")
                with self.assertRaises(SessionError):
                    session.load_state("chromium")
