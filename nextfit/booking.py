"""Fail-closed orchestration for one explicitly selected booking occurrence."""
from dataclasses import dataclass
import re

from playwright.sync_api import Error as PlaywrightError

from .booking_store import BookingError, DETAILS


@dataclass(frozen=True, repr=False)
class Account:
    account: str
    participant: str
    membership: str

    @classmethod
    def from_config(cls, config):
        fields = ("account", "participant", "membership")
        if (not isinstance(config, dict) or set(config) != set(fields)
                or any(not isinstance(config[key], str) or not config[key].strip() for key in fields)):
            raise BookingError("auth")
        return cls(*(config[key].strip() for key in fields))


@dataclass(frozen=True)
class Registration:
    class_id: str
    name: str
    start: str
    location: str

    @classmethod
    def for_occurrence(cls, target):
        return cls(target.class_id, target.name, target.start, target.location)


@dataclass(frozen=True, repr=False)
class Review:
    account: str
    participants: tuple[str, ...]
    membership: str
    membership_valid: bool
    items: tuple[Registration, ...]
    amount_due: str
    payment_required: bool
    available: bool


@dataclass(frozen=True)
class Outcome:
    attempt_id: str
    status: str
    detail: str


def validate_review(review, target, account):
    if review.account != account.account:
        raise BookingError("auth")
    if review.participants != (account.participant,):
        raise BookingError("participant")
    if review.membership != account.membership or review.membership_valid is not True:
        raise BookingError("membership")
    if len(review.items) != 1:
        raise BookingError("cart")
    if review.items[0] != Registration.for_occurrence(target):
        raise BookingError("occurrence")
    if review.available is not True:
        raise BookingError("availability")
    if review.payment_required is not False:
        raise BookingError("payment")
    if review.amount_due != "CAD $0.00":
        raise BookingError("price")


def safe_reference(value):
    # This field must come from the matched history row's dedicated receipt control.
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9-]{1,32}", value) else None


def run_booking(ledger, portal, account, class_id, *, approve=None):
    mode = "dry_run" if approve is None else "supervised"
    attempt, target = ledger.claim(class_id, mode)

    def outcome(status, code=None, reference=None):
        code = code or status
        ledger.set_status(attempt, {"preparing", "review"}, status, code, reference=reference)
        return Outcome(attempt, status, DETAILS[code])

    try:
        registered = portal.history(target, account)
        if registered is not None:
            ledger.bind_account()
            return outcome("duplicate", reference=safe_reference(registered))
        portal.prepare(target, account)
        validate_review(portal.review(), target, account)
        ledger.bind_account()
        ledger.set_status(attempt, {"preparing"}, "review", "review")
        if approve is None:
            return outcome("dry_run")
        if not approve(target):
            return outcome("declined")
        registered = portal.history(target, account)
        if registered is not None:
            return outcome("duplicate", reference=safe_reference(registered))
        click = portal.final_control(target, account)
        ledger.begin_submission(attempt, target)
    except BookingError as error:
        return outcome("blocked", error.code)
    except PlaywrightError:
        return outcome("blocked", "browser")
    except KeyboardInterrupt:
        return outcome("declined")

    try:
        click()
        reference = portal.history(target, account)
    except (BookingError, PlaywrightError, KeyboardInterrupt):
        reference = None
    status = "confirmed" if reference is not None else "unknown"
    ledger.set_status(attempt, {"submitting"}, status, status, reference=safe_reference(reference))
    return Outcome(attempt, status, DETAILS[status])


def reconcile(ledger, portal, account, attempt):
    target = ledger.uncertain(attempt)
    target.check_url()
    try:
        reference = portal.history(target, account)
    except (BookingError, PlaywrightError):
        reference, code = None, "history_blocked"
    else:
        code = "history_missing" if reference is None else "confirmed"
    status = "confirmed" if reference is not None else "unknown"
    ledger.set_status(attempt, {"unknown"}, status, code, reference=safe_reference(reference))
    return Outcome(attempt, status, DETAILS[code])
