"""Local, explicitly invoked PerfectMind session and booking controls."""
import argparse
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys

from playwright.sync_api import Error as PlaywrightError

from .booking import Account, reconcile, run_booking
from .booking_store import BookingError, BookingLedger, LedgerConflict
from .calendar import TZ
from .perfectmind_booking import MAPLE_RIDGE_WORKFLOW, PlaywrightBooking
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
    commands.add_parser("forget-session", help="remove stored PerfectMind session state")
    inspect = commands.add_parser("inspect", help="walk through a headed checkout and stop before submission")
    inspect.add_argument("occurrence", nargs="?")
    inspect.add_argument("--fresh", action="store_true", help="start without saved authentication")
    inspect.add_argument("--diagnostics", action="store_true", help="report only hostnames and browser error categories")
    inspect.add_argument("--save-session", action="store_true", help="offer to save state at the end of the walkthrough")
    commands.add_parser("candidates", help="list eligible occurrences and their public identifiers")
    for name in ("dry-run", "supervise"):
        command = commands.add_parser(name)
        command.add_argument("occurrence")
        command.add_argument("--notify-desktop", action="store_true", help="send the outcome to this desktop")
    recover = commands.add_parser("reconcile", help="check history for an uncertain attempt without submitting")
    recover.add_argument("attempt")
    recover.add_argument("--notify-desktop", action="store_true", help="send the outcome to this desktop")
    args = parser.parse_args(argv)
    args.browser = args.browser or os.environ.get("NEXTFIT_BOOKING_BROWSER", DEFAULT_BROWSER)
    if args.browser not in BROWSER_ENGINES:
        parser.error("NEXTFIT_BOOKING_BROWSER must be chromium or firefox")
    return args


def approve(page, target):
    from datetime import datetime

    start = datetime.fromisoformat(target.start).astimezone(TZ).strftime("%a %b %d %Y, %H:%M")
    page.bring_to_front()
    answer = ask_in_terminal(
        page, f"Review {target.name} at {target.location}, {start} Vancouver time, in the browser. "
        "If the final amount due is CAD $0.00 and the class, participant and pass are correct, "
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


def run(args):
    if args.command in {"dry-run", "supervise", "reconcile"} and MAPLE_RIDGE_WORKFLOW is None:
        raise SessionError("The live checkout and history controls are awaiting a supervised walkthrough.")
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
    elif args.command == "login":
        walkthrough(session, engine=args.browser, fresh=True, save=True)
    elif args.command == "inspect":
        url = ledger.eligible(args.occurrence).url if args.occurrence else None
        diagnostics = BrowserDiagnostics() if args.diagnostics else None
        try:
            walkthrough(
                session, engine=args.browser, fresh=args.fresh, save=args.save_session,
                review_url=url, diagnostics=diagnostics,
            )
        finally:
            if diagnostics is not None:
                diagnostics.report(args.browser)
    else:
        with session.exclusive():
            state = session.load_state(args.browser)
            if state is None:
                raise SessionError("Open the local login command before running an authenticated booking check.")
            account = Account.from_config(session.load("account.json"))
            identity = json.dumps([account.account, account.participant], ensure_ascii=False).encode()
            binding = hmac.digest(session.account_key(), identity, "sha256").hex()
            ledger = BookingLedger(store, now, binding)
            with headed_page(state, engine=args.browser) as page:
                portal = PlaywrightBooking(page, MAPLE_RIDGE_WORKFLOW)
                if args.command == "reconcile":
                    result = reconcile(ledger, portal, account, args.attempt)
                else:
                    confirm = (lambda target: approve(page, target)) if args.command == "supervise" else None
                    result = run_booking(ledger, portal, account, args.occurrence, approve=confirm)
                print(f"{result.attempt_id} | {result.status} | {result.detail}")
                if args.notify_desktop:
                    notify_desktop(result)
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
