"""Local, explicitly invoked PerfectMind session and booking controls."""
import argparse
from getpass import getpass
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys

from playwright.sync_api import Error as PlaywrightError

from .booking import Account, reconcile, run_booking
from .booking_store import DETAILS, RECAPTCHA_BOOKING_ERRORS, BookingError, BookingLedger, LedgerConflict
from .calendar import CALENDAR, TZ
from .maple_ridge_account import inspect_account_controls
from .maple_ridge_booking import MapleRidgeBooking, profile_link
from .maple_ridge_landing import verify_landing
from .maple_ridge_review import inspect_review_controls
from .perfectmind_session import (
    BROWSER_ENGINES, DEFAULT_BROWSER, BrowserDiagnostics, LocalSession, SessionError,
    ask_in_terminal, headed_page, walkthrough,
)
from .store import Store, now


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--browser", choices=BROWSER_ENGINES,
        help="booking browser (overrides NEXTFIT_BOOKING_BROWSER)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login", help="log in manually and explicitly save a private local session")
    commands.add_parser("configure-account", help="enter expected display labels privately on this machine")
    commands.add_parser("forget-session", help="remove stored PerfectMind session state")
    inspect = commands.add_parser("inspect", help="walk through a headed checkout and stop before submission")
    inspect.add_argument("occurrence", nargs="?")
    inspect.add_argument("--fresh", action="store_true", help="start without saved authentication")
    inspect.add_argument("--diagnostics", action="store_true", help="report only hostnames and browser error categories")
    inspect.add_argument("--save-session", action="store_true", help="offer to save state at the end of the walkthrough")
    checks = inspect.add_mutually_exclusive_group()
    checks.add_argument("--check-review", action="store_true", help="inspect the final review controls without clicking them")
    checks.add_argument("--check-account", action="store_true", help="inspect the My Info membership and Schedules list")
    commands.add_parser("candidates", help="list eligible occurrences and their public identifiers")
    for name in ("dry-run", "supervise"):
        command = commands.add_parser(name)
        command.add_argument("occurrence")
        command.add_argument("--notify-desktop", action="store_true", help="send the outcome to this desktop")
        command.add_argument("--manual-login", action="store_true", help="sign in manually in a fresh, unsaved browser")
    recover = commands.add_parser("reconcile", help="check history for an uncertain attempt without submitting")
    recover.add_argument("attempt")
    recover.add_argument("--notify-desktop", action="store_true", help="send the outcome to this desktop")
    recover.add_argument("--manual-login", action="store_true", help="sign in manually in a fresh, unsaved browser")
    args = parser.parse_args(argv)
    args.browser = args.browser or os.environ.get("NEXTFIT_BOOKING_BROWSER", DEFAULT_BROWSER)
    if args.browser not in BROWSER_ENGINES:
        parser.error("NEXTFIT_BOOKING_BROWSER must be chromium or firefox")
    return args


def approve(page, target, account):
    from datetime import datetime

    start = datetime.fromisoformat(target.start).astimezone(TZ).strftime("%a %b %d %Y, %H:%M")
    end = datetime.fromisoformat(target.end).astimezone(TZ).strftime("%H:%M")
    page.bring_to_front()
    review = inspect_review_controls(page)
    if not review.amount.approved_zero or not review.payment_clear:
        raise BookingError("payment" if review.amount.approved_zero else "price")
    answer = ask_in_terminal(
        page, f"Review {target.name} for {account.participant} at {target.verified_location}, "
        f"{start}–{end} Vancouver time. The exact final total is {review.amount.displayed}. "
        "If you approve submitting this one order, "
        "type BOOK here within two minutes. Press Enter to decline.",
        timeout=120,
    )
    return answer == "BOOK"


def notify_desktop(result):
    try:
        notification = subprocess.run(
            ["notify-send", "--", "NextFit booking", result.detail],
            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
        )
        if notification.returncode:
            print("The desktop notification could not be delivered.", file=sys.stderr)
    except (OSError, subprocess.TimeoutExpired):
        print("The desktop notification could not be delivered.", file=sys.stderr)


def check_manual_review(page, diagnostics):
    while True:
        try:
            inspect_review_controls(page).report()
            return
        except BookingError as error:
            if error.code not in RECAPTCHA_BOOKING_ERRORS:
                raise
            if diagnostics is not None:
                diagnostics.checkout_challenge(error.code)
            print(str(error), flush=True)
            if error.code == "recaptcha_unavailable":
                ask_in_terminal(page, "Firefox is open for inspection. Press Enter to close it.", timeout=None)
                raise
            answer = ask_in_terminal(
                page, "Handle the verification yourself in Firefox. Type CHECK to inspect the review again without submitting, "
                      "or press Enter to close Firefox.", timeout=None,
            )
            if answer != "CHECK":
                raise


def run(args):
    if args.command in {"candidates", "inspect", "dry-run", "supervise", "reconcile"}:
        if args.command != "inspect" or args.occurrence:
            store = Store(os.getenv("NEXTFIT_DB", "data/nextfit.db"))
            ledger = BookingLedger(store, now)
    if args.command == "candidates":
        for item in store.dashboard()["classes"]:
            try:
                target = ledger.eligible(item["id"])
            except BookingError:
                continue
            print(target.class_id, target.name, item["start_local"].removesuffix("Z"), target.location, sep=" | ")
        return 0

    state_root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    session = LocalSession(state_root / "nextfit" / "perfectmind")
    if args.command == "forget-session":
        with session.exclusive():
            session.forget(args.browser)
    elif args.command == "configure-account":
        if not sys.stdin.isatty():
            raise SessionError("Use a local interactive terminal to enter the expected account labels.")
        config = {
            "account": getpass("Expected signed-in account display name: "),
            "participant": getpass("Expected participant display name: "),
            "membership": getpass("Preferred eligible membership label (optional): "),
        }
        Account.from_config(config)
        with session.exclusive():
            session.save_account(config)
    elif args.command == "login":
        walkthrough(session, engine=args.browser, fresh=True, save=True)
    elif args.command == "inspect":
        target = ledger.eligible(args.occurrence) if args.occurrence else None
        diagnostics = BrowserDiagnostics() if args.diagnostics else None
        check = prompt = None
        if args.check_account:
            if target is None:
                raise SessionError("Specify the intended occurrence for account and Schedules inspection.")
            config = session.load("account.json")
            expected = Account.from_config(config).account if config is not None else None
            check = lambda page: inspect_account_controls(page, target, expected_account=expected).report()
            prompt = "Open My Info, then type CHECK to inspect the account and Schedules, or press Enter to close."
        elif args.check_review:
            check = lambda page: check_manual_review(page, diagnostics)
            prompt = "Stop before Place My Order and type CHECK to inspect the review, or press Enter to close."
        try:
            walkthrough(
                session, engine=args.browser, fresh=args.fresh, save=args.save_session,
                review_url=target.url if target else None,
                review_check=(lambda page: verify_landing(page, target, require_room=False)) if target else None,
                final_check=check, check_prompt=prompt,
                diagnostics=diagnostics,
            )
        finally:
            if diagnostics is not None:
                diagnostics.report(args.browser)
    else:
        with session.exclusive():
            manual = args.manual_login
            state = None if manual else session.load_state(args.browser)
            if state is None and not manual:
                raise SessionError("Open the local login command before running an authenticated booking check.")
            config = session.load("account.json")
            if config is None:
                raise SessionError("Run configure-account locally to enter the expected account labels.")
            account = Account.from_config(config)
            identity = json.dumps([account.account, account.participant], ensure_ascii=False).encode()
            key = session.account_key()
            binding = hmac.digest(key, identity, "sha256").hex()
            activity_key = hmac.digest(key, b"nextfit-activity-baseline", "sha256")
            ledger = BookingLedger(store, now, binding)
            with headed_page(state, engine=args.browser) as page:
                page.goto(CALENDAR)
                if manual:
                    if ask_in_terminal(page, "Sign in manually. Type CONTINUE here once the correct account is visible.") != "CONTINUE":
                        raise SessionError("The session ended before manual sign-in was confirmed.")
                baseline = ledger.activity_baseline(args.attempt) if args.command == "reconcile" else None
                portal = MapleRidgeBooking(page, profile_link(page), now, activity_key, baseline=baseline,
                    manual_check=lambda: ask_in_terminal(page, "Complete reCAPTCHA yourself, then type CHECK to verify the screen. No order will be retried.", timeout=None) == "CHECK")
                if args.command == "reconcile":
                    result = reconcile(ledger, portal, account, args.attempt)
                else:
                    confirm = (lambda target: approve(page, target, account)) if args.command == "supervise" else None
                    result = run_booking(ledger, portal, account, args.occurrence, approve=confirm,
                                         activity_baseline=portal.activity_baseline)
                while args.command == "supervise" and result.status == "unknown":
                    print(f"{result.attempt_id} | {result.status} | {result.detail}", flush=True)
                    if ask_in_terminal(page, "Type CHECK to read the open confirmation and account schedule, or press Enter to end this review.", timeout=None) != "CHECK":
                        return 1
                    result = reconcile(ledger, portal, account, result.attempt_id, inspect_confirmation=True)
                print(f"{result.attempt_id} | {result.status} | {result.detail}")
                if args.notify_desktop:
                    notify_desktop(result)
                if args.command == "supervise" or any(result.detail == DETAILS[code] for code in RECAPTCHA_BOOKING_ERRORS):
                    ask_in_terminal(page, "The browser is open for review. Press Enter when you want to close it.", timeout=None)
                return 0 if result.status in {"confirmed", "duplicate", "dry_run"} else 1
    return 0


def main(argv=None):
    try:
        return run(arguments(argv))
    except (BookingError, LedgerConflict, SessionError) as error:
        print(str(error), file=sys.stderr)
    except PlaywrightError:
        print("The selected browser or portal interaction failed. Check the browser installation and local session.", file=sys.stderr)
    except (OSError, ValueError):
        print("NextFit could not open its local database or private session files.", file=sys.stderr)
    except KeyboardInterrupt:
        print("The local session closed. Review the booking activity before taking another action.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
