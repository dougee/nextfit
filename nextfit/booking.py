"""Fail-closed orchestration for one explicitly selected booking occurrence."""
from dataclasses import dataclass
from enum import Enum
import re

from playwright.sync_api import Error as PlaywrightError

from .booking_store import BookingError, DETAILS, RECAPTCHA_BOOKING_ERRORS
from .calendar import clean
from .checkout_amount import CheckoutAmount
from .membership import Membership


@dataclass(frozen=True, repr=False)
class Account:
    account: str
    participant: str
    membership: str | None = None

    @classmethod
    def from_config(cls, config):
        required = ("account", "participant")
        if (not isinstance(config, dict) or not set(required) <= config.keys() <= {*required, "membership"}
                or any(not isinstance(config[key], str) or not config[key].strip() for key in required)):
            raise BookingError("auth")
        preference = config.get("membership")
        if preference is not None and not isinstance(preference, str):
            raise BookingError("auth")
        return cls(*(clean(config[key]) for key in required), clean(preference or "") or None)


@dataclass(frozen=True)
class Registration:
    class_id: str
    name: str
    start: str
    location: str

    @classmethod
    def for_occurrence(cls, target):
        return cls(target.class_id, target.name, target.start, target.verified_location)


@dataclass(frozen=True, repr=False)
class Review:
    account: str
    participants: tuple[str, ...]
    membership: str
    membership_valid: bool
    items: tuple[Registration, ...]
    amount_due: CheckoutAmount | str
    payment_required: bool
    available: bool
    membership_evidence: Membership | None = None


@dataclass(frozen=True)
class Outcome:
    attempt_id: str
    status: str
    detail: str


class HistoryStatus(Enum):
    ABSENT = "absent"
    REGISTERED = "registered"
    CANCELLED = "cancelled"
    WAITLISTED = "waitlisted"
    PENDING = "pending"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class HistoryMatch:
    status: HistoryStatus
    reference: str | None = None


@dataclass(frozen=True)
class OrderConfirmation:
    reference: str | None = None


def history_allows_checkout(history):
    return history.status in {HistoryStatus.ABSENT, HistoryStatus.CANCELLED}


def confirmed_in_history(history, receipt_reference=None):
    observed_reference = safe_reference(history.reference)
    if history.status is not HistoryStatus.REGISTERED:
        return False
    return observed_reference is None or receipt_reference is None or observed_reference == receipt_reference


def checkout_amount(review):
    value = review.amount_due
    return value if isinstance(value, CheckoutAmount) else CheckoutAmount(value)


def validate_review(review, target, account):
    if review.account != account.account:
        raise BookingError("auth")
    if review.participants != (account.participant,):
        raise BookingError("participant")
    evidence = review.membership_evidence
    if (evidence is None or review.membership_valid is not True
            or clean(review.membership) != clean(evidence.label)
            or not evidence.covers(target, account.participant)):
        raise BookingError("membership")
    if len(review.items) != 1:
        raise BookingError("cart")
    if review.items[0] != Registration.for_occurrence(target):
        raise BookingError("occurrence")
    if review.available is not True:
        raise BookingError("availability")
    if review.payment_required is not False:
        raise BookingError("payment")
    if not checkout_amount(review).approved_zero:
        raise BookingError("price")
    return evidence.kind


def safe_reference(value):
    # This field must come from the matched history row's dedicated receipt control.
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9-]{1,32}", value) else None


def run_booking(ledger, portal, account, class_id, *, approve=None, activity_baseline=None):
    if ledger.trial is not None and approve is not None:
        raise BookingError("policy")
    mode = "trial" if ledger.trial is not None else ("dry_run" if approve is None else "supervised")
    attempt, target = ledger.claim(class_id, mode)

    def outcome(status, code=None, reference=None):
        code = code or status
        ledger.set_status(attempt, {"preparing", "review"}, status, code, reference=reference)
        return Outcome(attempt, status, DETAILS[code])

    try:
        history = portal.history(target, account)
        if history.status is HistoryStatus.REGISTERED:
            ledger.bind_account()
            return outcome("duplicate", reference=safe_reference(history.reference))
        if not history_allows_checkout(history):
            return outcome("blocked", "history_pending")
        portal.prepare(target, account)
        review = portal.review()
        ledger.record_checkout_amount(attempt, "review", checkout_amount(review))
        membership_kind = validate_review(review, target, account)
        ledger.record_membership_check(attempt, "review", membership_kind)
        ledger.bind_account()
        ledger.set_status(attempt, {"preparing"}, "review", "review")
        if approve is not None and not approve(target):
            return outcome("declined")
        history = portal.history(target, account)
        if history.status is HistoryStatus.REGISTERED:
            return outcome("duplicate", reference=safe_reference(history.reference))
        if not history_allows_checkout(history):
            return outcome("blocked", "history_pending")
        final_review, click = portal.final_control()
        ledger.record_checkout_amount(attempt, "final", checkout_amount(final_review))
        final_kind = validate_review(final_review, target, account)
        if final_kind != membership_kind or final_review.membership_evidence != review.membership_evidence:
            raise BookingError("membership")
        ledger.record_membership_check(attempt, "final", final_kind)
        if mode == "dry_run":
            if ledger.eligible(class_id) != target:
                raise BookingError("policy")
            return outcome("dry_run")
        ledger.begin_submission(attempt, target, activity_baseline=activity_baseline() if activity_baseline else None)
    except BookingError as error:
        return outcome("blocked", error.code)
    except PlaywrightError:
        return outcome("blocked", "browser")
    except KeyboardInterrupt:
        return outcome("declined")

    failure_code = "unknown"
    try:
        click()
        receipt = portal.order_confirmation(target, account)
        if receipt is not None:
            ledger.record_order_confirmation(attempt, safe_reference(receipt.reference))
        history = portal.history(target, account)
    except (BookingError, PlaywrightError, KeyboardInterrupt) as error:
        if isinstance(error, BookingError) and error.code in RECAPTCHA_BOOKING_ERRORS:
            failure_code = error.code
        history, receipt = HistoryMatch(HistoryStatus.UNKNOWN), None
    status = "confirmed" if receipt is not None and confirmed_in_history(history, safe_reference(receipt.reference)) else "unknown"
    code = "confirmed" if status == "confirmed" else failure_code
    reference = safe_reference(history.reference) or safe_reference(receipt.reference if receipt else None)
    ledger.set_status(attempt, {"submitting"}, status, code, reference=reference if status == "confirmed" else None)
    return Outcome(attempt, status, DETAILS[code])


def reconcile(ledger, portal, account, attempt, *, inspect_confirmation=False):
    target = ledger.uncertain(attempt)
    target.check_url()
    receipt = ledger.order_confirmation(attempt)
    try:
        if receipt is None and inspect_confirmation:
            observed = portal.order_confirmation(target, account)
            if observed is not None:
                ledger.record_order_confirmation(attempt, safe_reference(observed.reference), reconciliation=True)
                receipt = ledger.order_confirmation(attempt)
        history = portal.history(target, account)
    except (BookingError, PlaywrightError):
        ledger.set_status(attempt, {"unknown"}, "unknown", "history_blocked")
        return Outcome(attempt, "unknown", DETAILS["history_blocked"])
    reference = safe_reference(history.reference)
    verified = (receipt is not None or reference is not None) and confirmed_in_history(
        history, receipt["reference"] if receipt is not None else None,
    )
    code = "confirmed" if verified else "history_missing"
    status = "confirmed" if verified else "unknown"
    ledger.set_status(
        attempt, {"unknown"}, status, code,
        reference=(reference or (receipt["reference"] if receipt is not None else None)) if verified else None,
    )
    return Outcome(attempt, status, DETAILS[code])
