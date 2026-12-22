from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
import hmac
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from nextfit.app import create_app
from nextfit.booking import HistoryMatch, HistoryStatus, OrderConfirmation, Registration, reconcile, run_booking
from nextfit.booking_store import BookingError, BookingLedger, LedgerConflict, TRIAL_START_GRACE
from nextfit.calendar import TZ, opening, parse_row
from nextfit.store import Store
from nextfit.trial import RUN_LEASE, Trial, TrialError
from nextfit.trial_runner import run_trial
from test_booking import ACCOUNT, REVIEW, Portal
from test_nextfit import ROW


CLASS = parse_row(ROW)
OPENS = opening(datetime.fromisoformat(CLASS["start"]))
BASELINE = ("synthetic-activity-fingerprint",)


class TrialTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.store = Store(self.directory / "trial.db")
        self.store.set_settings(False, None, None)
        self.time = OPENS - timedelta(days=7)
        self.clock = lambda: self.time
        earlier = parse_row(dict(ROW, name="Earlier supervised class", day="Sun, Dec 13th, 2026",
                                 onclick=ROW["onclick"].replace("20261220", "20261213")))
        self.store.import_classes([earlier], "perfectmind", self.time)
        self.store.follow(earlier["id"])
        ledger = BookingLedger(self.store, self.clock, "synthetic-account-binding")
        attempt, target = ledger.claim(earlier["id"], "supervised")
        ledger.bind_account()
        ledger.set_status(attempt, {"preparing"}, "review", "review")
        ledger.begin_submission(attempt, target)
        ledger.record_order_confirmation(attempt, None)
        ledger.set_status(attempt, {"submitting"}, "confirmed", "confirmed")
        self.time = OPENS - timedelta(minutes=15)
        self.store.import_classes([dict(CLASS, action="More Info")], "perfectmind", self.time)
        self.rule = self.store.follow(CLASS["id"])
        self.notifications = []
        self.trial = self.controller()
        self.trial.select_rule(self.rule)

    def controller(self, *, approved=True):
        return Trial(Store(self.store.path), self.clock, approved_rule=self.rule if approved else None,
                     notify=lambda category, detail: self.notifications.append((category, detail)))

    def arm(self):
        self.trial.set_mode("enabled")

    def open_class(self):
        self.time = OPENS
        self.store.import_classes([CLASS], "perfectmind", self.time)

    def reserve(self):
        self.arm()
        self.open_class()
        run, _ = self.trial.poll()
        self.assertIsNotNone(run)
        return run

    def ledger(self, run):
        return BookingLedger(self.store, self.clock, "synthetic-account-binding", trial=run.authorization)

    def book(self, run, portal):
        return run_booking(self.ledger(run), portal, ACCOUNT, run.class_id, activity_baseline=lambda: BASELINE)

    def test_disabled_draft_needs_matching_approval_and_enabled_rule(self):
        unapproved = self.controller(approved=False)
        with self.assertRaises(TrialError):
            unapproved.set_mode("enabled")
        self.store.toggle_rule(self.rule, False)
        with self.assertRaises(TrialError):
            self.arm()
        self.assertEqual(self.trial.snapshot()["mode"], "disabled")
        self.open_class()
        self.assertIsNone(self.trial.poll()[0])

    def test_exact_utc_opening_and_single_claim_after_restart(self):
        self.arm()
        self.assertEqual(datetime.fromisoformat(self.trial.snapshot()["opening_utc"]), OPENS)
        self.time = OPENS - timedelta(milliseconds=250)
        self.assertEqual(self.trial.poll(), (None, 0.25))
        self.open_class()
        controllers = [self.controller(), self.controller()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(lambda control: control.poll()[0], controllers))
        runs = [run for run in claims if run is not None]
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].class_id, CLASS["id"])
        self.assertIsNone(self.controller().poll()[0])

    def test_fall_back_uses_elapsed_hours_for_the_draft_preview(self):
        item = parse_row(dict(ROW, name="Autumn fixture", day="Sun, Nov 2nd, 2025",
                              onclick=ROW["onclick"].replace("20261220", "20251102")))
        start = datetime.fromisoformat(item["start"])
        due = opening(start)
        self.time = due - timedelta(minutes=10)
        self.store.import_classes([item], "perfectmind", self.time)
        self.trial.select_rule(self.store.follow(item["id"]))
        opening_value = datetime.fromisoformat(self.trial.snapshot()["opening_utc"])
        self.assertEqual((start - opening_value).total_seconds(), 50 * 3600)
        self.assertEqual(opening_value.astimezone(TZ).strftime("%A %H:%M"), "Friday 07:00")
        self.assertIsNone(self.trial.poll()[0])

    def test_missed_opening_never_switches_to_another_week(self):
        self.arm()
        self.time = OPENS + TRIAL_START_GRACE + timedelta(seconds=1)
        next_week = parse_row(dict(ROW, day="Sun, Dec 27th, 2026",
                                   onclick=ROW["onclick"].replace("20261220", "20261227")))
        self.store.import_classes([next_week], "perfectmind", self.time)
        self.assertIsNone(self.controller().poll()[0])
        self.assertEqual(self.trial.snapshot()["outcome"], "missed")
        with self.assertRaises(TrialError):
            self.trial.set_mode("enabled")

    def test_other_rules_cannot_use_the_trial_slot(self):
        other = parse_row(dict(ROW, name="Another recurring class", onclick=ROW["onclick"].replace(
            "5234ef27-563a-1b69-64c3-35418679e723", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")))
        self.store.follow(CLASS["id"])
        self.arm()
        self.open_class()
        self.store.import_classes([CLASS, other], "perfectmind", self.time)
        self.store.follow(other["id"])
        run, _ = self.trial.poll()
        with self.assertRaises(BookingError):
            self.ledger(run).claim(other["id"], "trial")
        with self.assertRaises(LedgerConflict):
            BookingLedger(self.store, self.clock, "synthetic-account-binding").claim(other["id"], "dry_run")

    def test_pause_between_review_and_submission_prevents_click(self):
        run = self.reserve()
        portal = Portal()
        original = portal.final_control
        def pause_before_final_marker():
            self.controller().set_mode("paused")
            return original()
        portal.final_control = pause_before_final_marker
        result = self.book(run, portal)
        self.assertEqual((result.status, portal.clicks), ("blocked", 0))
        self.trial.finish(run, result.status, result.detail)
        self.assertEqual(self.controller().snapshot()["mode"], "disabled")

    def test_nonzero_checkout_blocks_the_only_trial_attempt(self):
        run = self.reserve()
        portal = Portal()
        portal.review_data = replace(REVIEW, amount_due="CAD $1.00")
        result = self.book(run, portal)
        self.assertEqual((result.status, portal.clicks), ("blocked", 0))
        self.assertIn("zero", result.detail)
        with self.assertRaises(BookingError):
            self.book(run, portal)

    def test_existing_registration_prevents_trial_checkout(self):
        run = self.reserve()
        portal = Portal()
        portal.registered = HistoryMatch(HistoryStatus.REGISTERED)
        with patch.object(portal, "prepare", side_effect=AssertionError("Unexpected checkout")):
            result = self.book(run, portal)
        self.assertEqual((result.status, portal.clicks), ("duplicate", 0))

    def test_master_pause_prevents_claim_at_the_opening(self):
        self.arm()
        self.store.set_settings(True, None, None)
        self.open_class()
        self.assertIsNone(self.trial.poll()[0])
        self.assertEqual(self.trial.snapshot()["outcome"], "blocked")
        self.assertIsNone(self.trial.snapshot()["attempt_id"])

    def test_crash_after_reserving_the_opening_never_replays_preflight(self):
        self.reserve()
        self.time += RUN_LEASE + timedelta(seconds=1)
        reopened = self.controller()
        self.assertIsNone(reopened.poll()[0])
        self.assertEqual(reopened.snapshot()["outcome"], "interrupted")
        self.assertIsNone(reopened.snapshot()["attempt_id"])

    def test_restart_after_final_marker_reconciles_without_clicking(self):
        run = self.reserve()
        ledger = self.ledger(run)
        attempt, target = ledger.claim(run.class_id, "trial")
        ledger.set_status(attempt, {"preparing"}, "review", "review")
        ledger.begin_submission(attempt, target, activity_baseline=BASELINE)
        ledger.record_order_confirmation(attempt, "ORDER-FIXTURE")
        self.time += RUN_LEASE + timedelta(seconds=1)
        self.assertIsNone(self.controller().poll()[0])
        self.assertEqual(self.trial.snapshot()["outcome"], "unknown")
        reader = Portal()
        reader.registered = HistoryMatch(HistoryStatus.REGISTERED, "ORDER-FIXTURE")
        reopened = BookingLedger(Store(self.store.path), self.clock, "synthetic-account-binding")
        self.assertEqual(reopened.activity_baseline(attempt), BASELINE)
        self.assertEqual(reconcile(reopened, reader, ACCOUNT, attempt).status, "confirmed")
        self.assertEqual(reader.clicks, 0)
        self.assertEqual(self.controller().snapshot()["outcome"], "confirmed")
        with self.assertRaises(TrialError):
            self.trial.set_mode("enabled")

    def test_success_is_single_use_and_reported_as_trial_in_history(self):
        run = self.reserve()
        self.trial.set_desktop_events(["success"])
        portal = Portal()
        portal.confirmation = OrderConfirmation("ORDER-FIXTURE")
        portal.on_submit = lambda: setattr(portal, "registered", "ORDER-FIXTURE")
        result = self.book(run, portal)
        self.trial.finish(run, result.status, result.detail)
        self.assertEqual((result.status, portal.clicks), ("confirmed", 1))
        self.assertEqual([event for event, _ in self.notifications], ["success"])
        self.assertEqual(self.store.dashboard(self.time)["booking_history"][0]["mode"], "trial")
        self.assertIsNone(self.controller().poll()[0])

    def test_missing_local_session_has_its_own_notice(self):
        run = self.reserve()
        self.trial.set_desktop_events(["session"])
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.directory / "state")}):
            run_trial(self.trial, run)
        self.assertEqual(self.trial.snapshot()["outcome"], "session")
        self.assertEqual([event for event, _ in self.notifications], ["session"])
        self.assertIsNone(self.trial.snapshot()["attempt_id"])

    def test_runner_uses_saved_account_and_calls_the_approved_adapter_once(self):
        run = self.reserve()
        session, page, portal = Mock(), Mock(), Portal()
        session.exclusive.return_value = nullcontext()
        session.load_state.return_value = {"cookies": [], "origins": []}
        session.load.return_value = {"account": ACCOUNT.account, "participant": ACCOUNT.participant}
        key = b"synthetic-account-key"
        session.account_key.return_value = key
        binding = hmac.digest(key, json.dumps([ACCOUNT.account, ACCOUNT.participant]).encode(), "sha256").hex()
        with self.store.connection(True) as db:
            db.execute("UPDATE booking_account SET binding=?", (binding,))
        portal.activity_baseline = lambda: BASELINE
        portal.on_submit = lambda: setattr(portal, "registered", "ORDER-FIXTURE")
        with patch("nextfit.trial_runner.LocalSession", return_value=session), patch(
            "nextfit.trial_runner.headed_page", return_value=nullcontext(page),
        ), patch("nextfit.trial_runner.profile_link", return_value="https://example.invalid"), patch(
            "nextfit.trial_runner.MapleRidgeBooking", return_value=portal,
        ):
            run_trial(self.trial, run)
        self.assertEqual(portal.clicks, 1)
        self.assertEqual(self.trial.snapshot()["outcome"], "confirmed")
        self.assertIsNone(self.controller().poll()[0])

    def test_manual_notification_requires_explicit_continuation(self):
        run = self.reserve()
        self.trial.set_desktop_events(["manual"])
        self.assertTrue(self.trial.request_manual(run))
        self.assertFalse(self.trial.take_manual_response(run))
        self.assertTrue(self.trial.snapshot()["manual_verification"])
        self.controller().continue_manual()
        self.assertTrue(self.trial.take_manual_response(run))
        self.assertFalse(self.trial.take_manual_response(run))
        self.assertEqual([event for event, _ in self.notifications], ["manual"])

    def test_dashboard_cannot_enable_an_unapproved_rule(self):
        with TestClient(create_app(self.store.path, background=False)) as client:
            self.assertFalse(client.get("/api/dashboard").json()["booking_trial"]["approval_ready"])
            self.assertEqual(client.put("/api/trial/mode", json={"mode": "enabled"}).status_code, 403)
            headers = {"X-NextFit-Request": "dashboard"}
            self.assertEqual(client.put("/api/trial/mode", headers=headers, json={"mode": "enabled"}).status_code, 409)
            response = client.put("/api/trial/notifications", headers=headers, json={"desktop_events": ["session"]})
            self.assertEqual(response.json()["desktop_events"], ["session"])
