"""Run one approved trial through the Phase 2 adapter and local session lock."""
from pathlib import Path
from time import monotonic
import hmac
import json
import os

from playwright.sync_api import Error as PlaywrightError

from .booking import Account, reconcile, run_booking
from .booking_store import BookingError, BookingLedger, DETAILS, LedgerConflict
from .calendar import CALENDAR
from .maple_ridge_booking import MapleRidgeBooking, profile_link
from .perfectmind_session import DEFAULT_BROWSER, LocalSession, SessionError, headed_page


def verify_manually(trial, run, page):
    page.bring_to_front()
    if not trial.request_manual(run):
        return False
    deadline = monotonic() + 120
    while monotonic() < deadline and not page.is_closed() and trial.running(run):
        if trial.take_manual_response(run):
            return True
        page.wait_for_timeout(500)
    return False


def run_trial(trial, run):
    result, detail = "failure", "The trial could not complete its booking checks. Review Activity before any further action."
    try:
        if not trial.running(run):
            raise BookingError("policy")
        state_root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        session = LocalSession(state_root / "nextfit" / "perfectmind")
        with session.exclusive():
            state = session.load_state(DEFAULT_BROWSER)
            config = session.load("account.json")
            if state is None or config is None:
                raise BookingError("auth")
            account = Account.from_config(config)
            key = session.account_key()
            labels = json.dumps([account.account, account.participant], ensure_ascii=False).encode()
            binding = hmac.digest(key, labels, "sha256").hex()
            activity_key = hmac.digest(key, b"nextfit-activity-baseline", "sha256")
            ledger = BookingLedger(trial.store, trial.clock, binding, trial=run.authorization)
            # Full eligibility and the approved account are checked again in the atomic claim.
            ledger.eligible(run.class_id)
            with headed_page(state, engine=DEFAULT_BROWSER) as page:
                page.goto(CALENDAR, wait_until="load", timeout=20000)
                portal = MapleRidgeBooking(page, profile_link(page), trial.clock, activity_key,
                                           manual_check=lambda: verify_manually(trial, run, page))
                outcome = run_booking(ledger, portal, account, run.class_id, activity_baseline=portal.activity_baseline)
                if outcome.status == "unknown":
                    # The browser may still contain the post-submit confirmation. This path never clicks Place My Order.
                    portal.manual_check = None
                    outcome = reconcile(ledger, portal, account, outcome.attempt_id, inspect_confirmation=True)
                result, detail = outcome.status, outcome.detail
                if detail == DETAILS["auth"] and result == "blocked":
                    result = "session"
    except BookingError as error:
        result, detail = ("session" if error.code == "auth" else "blocked"), str(error)
    except (LedgerConflict, SessionError) as error:
        detail = str(error)
    except (PlaywrightError, OSError, ValueError):
        pass
    finally:
        trial.finish(run, result, detail)
