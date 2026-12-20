"""Durable booking attempts, independent of Phase 1 reminder/demo records."""
from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from .calendar import BASE, LANDING_PATH, TZ, WIDGET, opening, stamp


BOOKING_SCHEMA = """
CREATE TABLE IF NOT EXISTS booking_attempts (
    id TEXT PRIMARY KEY,
    class_id TEXT NOT NULL REFERENCES classes(id),
    name TEXT NOT NULL, location TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
    url TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('dry_run', 'supervised')),
    status TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL,
    at TEXT NOT NULL,
    lease_until TEXT NOT NULL,
    reference TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS booking_submission_once ON booking_attempts(class_id)
    WHERE status IN ('submitting', 'unknown', 'confirmed', 'duplicate');
CREATE INDEX IF NOT EXISTS booking_attempt_activity ON booking_attempts(at);
CREATE TABLE IF NOT EXISTS booking_account (
    id INTEGER PRIMARY KEY CHECK(id=1),
    binding TEXT NOT NULL
);
"""

DETAILS = {
    "preparing": "Authenticated preflight started.",
    "review": "Authenticated review verified for one participant and an exact CAD $0.00 total.",
    "submitting": "Supervised final action authorized. Any interruption requires history reconciliation.",
    "confirmed": "Registration verified in the account registration history.",
    "duplicate": "An existing registration was found in account history.",
    "unknown": "Submission outcome uncertain. Check registration history before taking further action.",
    "dry_run": "Dry run reached verified checkout. The final control was left untouched.",
    "declined": "The owner did not approve this final action.",
    "interrupted": "The pre-submit lease expired before any final action.",
    "auth": "The configured account could not be verified. Check or renew the local session.",
    "participant": "The single configured participant could not be verified.",
    "membership": "The configured monthly membership and its validity could not be verified.",
    "availability": "Registration availability could not be verified.",
    "occurrence": "The exact class, location and start could not be verified.",
    "checkout": "The expected checkout or registration history controls could not be verified.",
    "cart": "Checkout did not contain exactly one verified registration item.",
    "price": "The final amount due was not exactly CAD $0.00 or the currency was unclear.",
    "payment": "Checkout requires payment or contains payment controls.",
    "challenge": "The portal displayed a challenge, consent prompt, or unexpected dialog.",
    "origin": "The browser left or attempted to leave the permitted portal.",
    "browser": "The browser operation failed before submission.",
    "policy": "The occurrence stopped satisfying the current schedule or registration rules.",
    "history_missing": "The registration is still unverified in account history. Do not resubmit.",
    "history_blocked": "The registration history could not be verified. Do not resubmit.",
}


class LedgerConflict(RuntimeError):
    """A fixed diagnostic for attempts blocked by existing ledger state."""


class BookingError(RuntimeError):
    """Locally defined errors with details safe for terminal output and the ledger."""

    def __init__(self, code):
        self.code = code
        super().__init__(DETAILS[code])


@dataclass(frozen=True)
class Occurrence:
    class_id: str
    name: str
    location: str
    start: str
    end: str
    url: str

    @classmethod
    def from_row(cls, row, id_column="class_id"):
        return cls(row[id_column], row["name"], row["location"], row["start"], row["end"], row["url"])

    def check_url(self):
        try:
            url = urlsplit(self.url)
            query = parse_qs(url.query, keep_blank_values=True)
            key = re.fullmatch(r"pm:([\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}):(\d{8})", self.class_id)
            local_day = datetime.fromisoformat(self.start).astimezone(TZ).strftime("%Y%m%d")
            valid = (
                key and self.url.startswith(BASE + "/") and url.path == LANDING_PATH
                and not url.fragment and query.get("widgetId") == [WIDGET]
                and len(query.get("classId", [])) == 1 and query["classId"][0].lower() == key[1]
                and query.get("occurrenceDate") == [key[2]] and key[2] == local_day
            )
        except ValueError:
            valid = False
        if not valid:
            raise BookingError("occurrence")


class BookingLedger:
    def __init__(self, store, clock, account_binding=None):
        self.store = store
        self.clock = clock
        self.account_binding = account_binding

    def _check_account(self, db, *, initialize=False, allow_unbound=False):
        account = db.execute("SELECT binding FROM booking_account WHERE id=1").fetchone()
        if not self.account_binding or (account is not None and account["binding"] != self.account_binding):
            raise BookingError("auth")
        if account is None:
            if allow_unbound:
                return
            if not initialize:
                raise BookingError("auth")
            db.execute("INSERT INTO booking_account VALUES (1,?)", (self.account_binding,))

    def bind_account(self):
        with self.store.connection(True) as db:
            self._check_account(db, initialize=True)

    def _eligible(self, db, class_id, clock):
        c = db.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        settings = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
        if c is None or c["source"] != "perfectmind" or c["action"] != "Register":
            raise BookingError("policy")
        start = datetime.fromisoformat(c["start"])
        rules = db.execute("SELECT * FROM rules WHERE enabled=1 AND source='perfectmind'")
        if (settings["paused"] or self.store.holiday(c, settings) or self.store.stale(c, settings, clock)
                or not opening(start) <= clock < start or not any(self.store.matches(c, rule) for rule in rules)):
            raise BookingError("policy")
        target = Occurrence.from_row(c, "id")
        target.check_url()
        return target

    def eligible(self, class_id):
        with self.store.connection() as db:
            return self._eligible(db, class_id, self.clock())

    def _transition(self, db, attempt, status, code, *, reference=None):
        clock = self.clock()
        db.execute(
            "UPDATE booking_attempts SET status=?, detail=?, at=?, reference=? WHERE id=?",
            (status, DETAILS[code], stamp(clock), reference, attempt["id"]),
        )
        self.store.event(db, "booking_" + status, f"{DETAILS[code]} Attempt {attempt['id']}.", clock)

    def _recover(self, db, clock):
        expired = db.execute(
            """SELECT * FROM booking_attempts
               WHERE status IN ('preparing', 'review', 'submitting') AND lease_until<=?""", (stamp(clock),),
        ).fetchall()
        for attempt in expired:
            status = "unknown" if attempt["status"] == "submitting" else "interrupted"
            self._transition(db, attempt, status, status)

    def recover(self):
        with self.store.connection(True) as db:
            self._recover(db, self.clock())

    def claim(self, class_id, mode):
        self.recover()
        with self.store.connection(True) as db:
            clock = self.clock()
            if db.execute(
                "SELECT 1 FROM booking_attempts WHERE status IN ('preparing', 'review', 'submitting', 'unknown')"
            ).fetchone():
                raise LedgerConflict("Another attempt is active or requires history reconciliation.")
            if db.execute(
                "SELECT 1 FROM booking_attempts WHERE class_id=? AND status IN ('confirmed', 'duplicate')",
                (class_id,),
            ).fetchone():
                raise LedgerConflict("This occurrence already has a verified registration.")
            if mode == "supervised" and db.execute(
                "SELECT 1 FROM booking_attempts WHERE mode='supervised' AND status='confirmed'"
            ).fetchone():
                raise LedgerConflict("The first supervised registration is already complete.")
            if db.execute(
                """SELECT 1 FROM booking_attempts WHERE at>? AND
                   (status='interrupted' OR (status='blocked' AND detail=?))""",
                (stamp(clock - timedelta(minutes=1)), DETAILS["browser"]),
            ).fetchone():
                raise LedgerConflict("Wait one minute before another preflight.")
            target = self._eligible(db, class_id, clock)
            self._check_account(db, allow_unbound=True)
            attempt_id = uuid4().hex
            db.execute(
                """INSERT INTO booking_attempts
                   (id,class_id,name,location,start,end,url,mode,status,detail,created_at,at,lease_until)
                   VALUES (?,?,?,?,?,?,?,?,'preparing',?,?,?,?)""",
                (attempt_id, class_id, target.name, target.location, target.start, target.end, target.url,
                 mode, DETAILS["preparing"], stamp(clock), stamp(clock), stamp(clock + timedelta(minutes=5))),
            )
            self.store.event(db, "booking_preparing", f"{DETAILS['preparing']} Attempt {attempt_id}.", clock)
        return attempt_id, target

    def set_status(self, attempt_id, expected, status, code, *, reference=None):
        with self.store.connection(True) as db:
            attempt = db.execute("SELECT * FROM booking_attempts WHERE id=?", (attempt_id,)).fetchone()
            if attempt is None or attempt["status"] not in expected:
                raise LedgerConflict("The booking attempt no longer owns this action.")
            self._transition(db, attempt, status, code, reference=reference)

    def begin_submission(self, attempt_id, target):
        with self.store.connection(True) as db:
            attempt = db.execute("SELECT * FROM booking_attempts WHERE id=?", (attempt_id,)).fetchone()
            clock = self.clock()
            if (attempt is None or attempt["mode"] != "supervised" or attempt["status"] != "review"
                    or stamp(clock) >= attempt["lease_until"]):
                raise BookingError("policy")
            if target != self._eligible(db, attempt["class_id"], clock):
                raise BookingError("policy")
            self._check_account(db)
            self._transition(db, attempt, "submitting", "submitting")

    def uncertain(self, attempt_id):
        self.recover()
        with self.store.connection() as db:
            self._check_account(db)
            attempt = db.execute("SELECT * FROM booking_attempts WHERE id=? AND status='unknown'", (attempt_id,)).fetchone()
        if attempt is None:
            raise LedgerConflict("There is no uncertain attempt with that ID.")
        return Occurrence.from_row(attempt)
