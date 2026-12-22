"""The supervised Maple Ridge flow, with controls observed on the live portal."""
from collections import Counter
from datetime import timedelta
import hmac
import json
import re
from urllib.parse import urljoin

from playwright.sync_api import Error as PlaywrightError

from .booking import HistoryMatch, HistoryStatus, Registration, Review
from .booking_store import BookingError
from .calendar import BASE, TZ, clean
from .maple_ridge_account import ScheduledActivity, read_current_activities, read_profile_memberships
from .maple_ridge_confirmation import verify_confirmation
from .maple_ridge_landing import verify_landing
from .maple_ridge_registration import verify_membership_fee_step, verify_participant_step
from .maple_ridge_review import checkout_frame, inspect_review_controls, verify_checkout_challenge, verify_store_item
from .membership import Membership, class_facility, select_membership
from .perfectmind_session import CHECKOUT_ORIGIN, same_origin


def profile_link(page):
    if not same_origin(page.url, BASE):
        raise BookingError("origin")
    if page.locator("h1.my-info-header").filter(visible=True).count() == 1:
        return page.url
    links = [link for link in page.locator("#ApplicationMenu a.k-menu-link").all()
             if clean(link.text_content() or "") == "My Info"]
    if len(links) != 1:
        raise BookingError("auth")
    href = links[0].get_attribute("href") or ""
    url = urljoin(page.url, href)
    if not href or href.startswith("#") or not same_origin(url, BASE):
        raise BookingError("origin")
    return url


class MapleRidgeBooking:
    def __init__(self, page, profile_url, clock, activity_key, *, baseline=None, manual_check=None):
        if not same_origin(profile_url, BASE):
            raise BookingError("origin")
        self.page = page
        self.profile_url = profile_url
        self.clock = clock
        self.activity_key = activity_key
        self.baseline = baseline
        self.after_submission = baseline is not None
        self.manual_check = manual_check
        self.membership = None
        self.checkout_started = False
        self.interrupted = False
        page.on("dialog", self._dismiss_dialog)
        page.on("popup", self._close_popup)

    def _dismiss_dialog(self, dialog):
        self.interrupted = True
        dialog.dismiss()

    def _close_popup(self, page):
        self.interrupted = True
        page.close()

    def _guard(self, surface, origin=BASE):
        if not same_origin(self.page.url, BASE) or not same_origin(surface.url, origin):
            raise BookingError("origin")
        if self.interrupted or surface.get_by_text(re.compile(
            r"^(?:Waiver|Accept Waiver|Consent|Terms and Conditions|Verify you are human)$", re.I,
        )).filter(visible=True).count():
            raise BookingError("challenge")
        if surface.locator('input[type="password"]').filter(visible=True).count():
            raise BookingError("auth")
        if origin == CHECKOUT_ORIGIN:
            verify_checkout_challenge(surface)

    def _fingerprint(self, activity):
        fields = (activity.title, activity.day.isoformat(), activity.start.isoformat(), activity.end.isoformat())
        return hmac.digest(self.activity_key, json.dumps(fields).encode(), "sha256").hex()

    def activity_baseline(self):
        if self.baseline is None or self.after_submission:
            raise BookingError("history_pending")
        return self.baseline

    def history(self, target, account):
        if account.account != account.participant:
            raise BookingError("participant")
        self._guard(self.page)
        tab = self.page.context.new_page()
        try:
            tab.goto(self.profile_url, wait_until="domcontentloaded")
            tab.locator("h1.my-info-header").filter(visible=True).wait_for()
            activities = read_current_activities(tab, expected_account=account.account)
            if not self.after_submission:
                today = self.clock().astimezone(TZ).date()
                self.membership = select_membership((
                    Membership(card.label, account.participant, True, today, card.ends - timedelta(days=1),
                               (target.name,), (class_facility(target),))
                    for card in read_profile_memberships(tab) if card.active and card.ends is not None
                ), target, account.participant, account.membership)
        finally:
            tab.close()
        expected = ScheduledActivity.for_occurrence(target)
        matches = [activity for activity in activities if activity.same_slot(expected)]
        fingerprints = tuple(sorted(self._fingerprint(activity) for activity in activities))
        if self.after_submission:
            if (matches == [expected] and self.baseline is not None
                    and Counter(fingerprints) == Counter(self.baseline) + Counter({self._fingerprint(expected): 1})):
                return HistoryMatch(HistoryStatus.REGISTERED)
            return HistoryMatch(HistoryStatus.UNKNOWN)
        if matches or (self.baseline is not None and fingerprints != self.baseline):
            return HistoryMatch(HistoryStatus.UNKNOWN)
        self.baseline = fingerprints
        return HistoryMatch(HistoryStatus.ABSENT)

    def prepare(self, target, account):
        if self.membership is None:
            raise BookingError("membership")
        if self.checkout_started:
            if (target, account) != (self.target, self.account):
                raise BookingError("occurrence")
            return
        self.target, self.account = target, account
        page = self.page
        page.goto(target.url, wait_until="load")
        self._guard(page)
        verify_landing(page, target).click()
        page.locator(".bm-select-participants").filter(visible=True).wait_for()
        page.wait_for_load_state("load")
        self._guard(page)
        verify_participant_step(page, target, account.participant).click()
        page.locator(".bm-extras-participant .fee-section").filter(visible=True).wait_for()
        page.wait_for_load_state("load")
        self._guard(page)
        verify_membership_fee_step(page, target, self.membership, account.participant).click()
        self.checkout_started = True
        payment = page.frame_locator("#content-wrapper iframe").get_by_role("button", name="Place My Order", exact=True)
        payment.wait_for(timeout=25000)
        checkout = checkout_frame(page)
        # PerfectMind can briefly show a checkout loading iframe.
        checkout.locator("ko-components.shared.object-holds iframe:visible").first.wait_for(state="hidden", timeout=20000)

    def _verify_checkout(self):
        try:
            frame = checkout_frame(self.page)
            self._guard(frame, CHECKOUT_ORIGIN)
            return frame, inspect_review_controls(self.page)
        except BookingError as error:
            if error.code != "recaptcha_manual" or self.manual_check is None or not self.manual_check():
                raise
            frame = checkout_frame(self.page)
            self._guard(frame, CHECKOUT_ORIGIN)
            return frame, inspect_review_controls(self.page)

    def review(self):
        _, controls = self._verify_checkout()
        target, account = self.target, self.account
        verify_store_item(self.page, target, account.participant, target.course)
        return Review(account.account, (account.participant,), self.membership.label, True,
                      (Registration.for_occurrence(target),), controls.amount, not controls.payment_clear,
                      True, self.membership)

    def final_control(self):
        review = self.review()
        frame = checkout_frame(self.page)
        button = frame.get_by_role("button", name="Place My Order", exact=True).filter(visible=True)

        def click_once():
            self._guard(frame, CHECKOUT_ORIGIN)
            self.after_submission = True
            button.click()

        return review, click_once

    def order_confirmation(self, target, account):
        page = self.page
        heading = page.locator(".bm-course-primary-inner > h1").filter(has_text=re.compile(r"^\s*Thank you!\s*$"), visible=True)
        for _ in range(48):
            try:
                self._guard(page)
                if heading.is_visible():
                    return verify_confirmation(page, target, account.participant)
                if page.locator("#content-wrapper iframe").filter(visible=True).count() == 1:
                    frame = checkout_frame(page)
                    self._guard(frame, CHECKOUT_ORIGIN)
                    if frame.locator("#checkout-errors.checkout-errors").filter(visible=True).count():
                        raise BookingError("checkout_error")
            except BookingError as error:
                if error.code != "recaptcha_manual" or self.manual_check is None or not self.manual_check():
                    raise
            except PlaywrightError:
                if page.is_closed():
                    raise
                # A read can race the iframe detaching when the city confirmation replaces checkout.
            page.wait_for_timeout(250)
        raise BookingError("checkout")
