"""Durable booking attempts, independent of Phase 1 reminder/demo records."""
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import re
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from .calendar import BASE, LANDING_PATH, TZ, WIDGET, fitness_facility, opening, stamp


TRIAL_START_GRACE = timedelta(minutes=2)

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
    reference TEXT,
    room_required INTEGER NOT NULL DEFAULT 1 CHECK(room_required IN (0, 1)),
    course TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS booking_submission_once ON booking_attempts(class_id)
    WHERE status IN ('submitting', 'unknown', 'confirmed', 'duplicate');
CREATE INDEX IF NOT EXISTS booking_attempt_activity ON booking_attempts(at);
CREATE TABLE IF NOT EXISTS booking_account (
    id INTEGER PRIMARY KEY CHECK(id=1),
    binding TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS booking_checkout_amounts (
    attempt_id TEXT NOT NULL REFERENCES booking_attempts(id),
    stage TEXT NOT NULL CHECK(stage IN ('review', 'final')),
    displayed TEXT NOT NULL,
    currency_code_displayed INTEGER NOT NULL CHECK(currency_code_displayed IN (0, 1)),
    observed_at TEXT NOT NULL,
    PRIMARY KEY(attempt_id, stage)
);
CREATE TABLE IF NOT EXISTS booking_membership_checks (
    attempt_id TEXT NOT NULL REFERENCES booking_attempts(id),
    stage TEXT NOT NULL CHECK(stage IN ('review', 'final')),
    membership_type TEXT NOT NULL CHECK(membership_type IN ('monthly', 'annual')),
    observed_at TEXT NOT NULL,
    PRIMARY KEY(attempt_id, stage)
);
CREATE TABLE IF NOT EXISTS booking_order_confirmations (
    attempt_id TEXT PRIMARY KEY REFERENCES booking_attempts(id),
    reference TEXT,
    observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS booking_activity_baselines (
    attempt_id TEXT PRIMARY KEY REFERENCES booking_attempts(id),
    fingerprints TEXT NOT NULL
);
"""

TRIAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS booking_trial (
    id INTEGER PRIMARY KEY CHECK(id=1),
    rule_id INTEGER REFERENCES rules(id),
    mode TEXT NOT NULL DEFAULT 'disabled' CHECK(mode IN ('disabled','enabled','paused')),
    phase TEXT NOT NULL DEFAULT 'draft' CHECK(phase IN ('draft','scheduled','running','finished')),
    class_id TEXT REFERENCES classes(id),
    opens_at TEXT,
    starts_at TEXT,
    run_id TEXT,
    claimed_at TEXT,
    attempt_id TEXT UNIQUE REFERENCES booking_attempts(id),
    intervention TEXT CHECK(intervention IS NULL OR intervention IN ('waiting','ready')),
    last_tick TEXT,
    outcome TEXT,
    detail TEXT,
    desktop_events TEXT NOT NULL DEFAULT '[]'
)
"""

DETAILS = {
    "preparing": "Authenticated preflight started.",
    "review": "Authenticated review verified for one participant and an exact zero checkout total.",
    "submitting": "Supervised final action authorized. Any interruption requires history reconciliation.",
    "confirmed": "The exact registration was confirmed in account history with order evidence.",
    "duplicate": "An existing registration was found in account history.",
    "unknown": "Submission outcome uncertain. Check registration history before taking further action.",
    "dry_run": "Dry run reached verified checkout. The final control was left untouched.",
    "declined": "The owner did not approve this final action.",
    "interrupted": "The pre-submit lease expired before any final action.",
    "auth": "The configured account could not be verified. Check or renew the local session.",
    "participant": "The single configured participant could not be verified.",
    "membership": "An active eligible membership for this participant, class date, activity and facility could not be verified.",
    "availability": "Registration availability could not be verified.",
    "occurrence": "The exact class, location and start could not be verified.",
    "room": "The original occurrence landing page did not verify the intended room.",
    "checkout": "The expected checkout or registration history controls could not be verified.",
    "checkout_error": "PerfectMind shows a checkout error. Check registration history before any retry.",
    "cart": "Checkout did not contain exactly one verified registration item.",
    "price": "The final amount due could not be verified as an approved, unambiguous zero amount.",
    "payment": "Checkout payment requirements, instrument selection or financial commitments could not be cleared.",
    "challenge": "The portal displayed a challenge, consent prompt, or unexpected dialog.",
    "recaptcha_manual": "Manual reCAPTCHA verification is required in the browser. Checkout is paused.",
    "recaptcha_unavailable": "PerfectMind could not connect to reCAPTCHA. Checkout stopped. Check registration history before any retry.",
    "origin": "The browser left or attempted to leave the permitted portal.",
    "browser": "The browser operation failed before submission.",
    "policy": "The occurrence stopped satisfying the current schedule or registration rules.",
    "history_missing": "The registration is still unverified in account history. Do not resubmit.",
    "history_blocked": "The registration history could not be verified. Do not resubmit.",
    "history_pending": "Account history shows a pending, waitlisted or ambiguous entry. Do not submit.",
}
RECAPTCHA_BOOKING_ERRORS = frozenset({"recaptcha_manual", "recaptcha_unavailable"})


class LedgerConflict(RuntimeError):
    """A fixed diagnostic for attempts blocked by existing ledger state."""


class BookingError(RuntimeError):
    """Locally defined errors with details safe for terminal output and the ledger."""

    def __init__(self, code):
        self.code = code
        super().__init__(DETAILS[code])


@dataclass(frozen=True)
class TrialAuthorization:
    run_id: str
    rule_id: int


def supervised_confirmed(db):
    return db.execute(
        """SELECT 1 FROM booking_attempts a JOIN booking_order_confirmations c ON c.attempt_id=a.id
           WHERE a.mode='supervised' AND a.status='confirmed'
             AND NOT EXISTS (SELECT 1 FROM booking_trial t WHERE t.attempt_id=a.id) LIMIT 1""",
    ).fetchone() is not None


@dataclass(frozen=True)
class Occurrence:
    class_id: str
    name: str
    location: str
    start: str
    end: str
    url: str
    room_required: bool = True
    course: str = ""

    @classmethod
    def from_row(cls, row, id_column="class_id", *, room_required=None):
        if room_required is None:
            room_required = bool(row["room_required"]) if "room_required" in row.keys() else True
        course = row["course"] if "course" in row.keys() else ""
        return cls(row[id_column], row["name"], row["location"], row["start"], row["end"], row["url"], room_required, course)

    @property
    def verified_location(self):
        location = self.location if self.room_required else fitness_facility(self.location)
        if location is None:
            raise BookingError("occurrence")
        return location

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
    def __init__(self, store, clock, account_binding=None, *, trial=None):
        self.store = store
        self.clock = clock
        self.account_binding = account_binding
        self.trial = trial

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
        scopes = {rule["location_scope"] for rule in rules if self.store.matches(c, rule)}
        if (settings["paused"] or self.store.holiday(c, settings) or self.store.stale(c, settings, clock)
                or not opening(start) <= clock < start or not scopes):
            raise BookingError("policy")
        if db.execute("""SELECT 1 FROM classes WHERE id<>? AND source='perfectmind' AND seen=?
                         AND start=? AND name=? COLLATE NOCASE LIMIT 1""",
                      (class_id, c["seen"], c["start"], c["name"])).fetchone():
            raise BookingError("occurrence")
        target = Occurrence.from_row(c, "id", room_required="room" in scopes)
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

    def _check_trial(self, db, target, clock, attempt_id=None):
        trial = db.execute("SELECT * FROM booking_trial WHERE id=1").fetchone()
        grant = self.trial
        if (grant is None or trial["run_id"] != grant.run_id or trial["rule_id"] != grant.rule_id
                or trial["mode"] != "enabled" or trial["phase"] != "running"
                or trial["class_id"] != target.class_id or trial["starts_at"] != target.start
                or trial["opens_at"] != stamp(opening(datetime.fromisoformat(target.start)))
                or trial["attempt_id"] != attempt_id or not supervised_confirmed(db)):
            raise BookingError("policy")
        if attempt_id is None and clock > datetime.fromisoformat(trial["opens_at"]) + TRIAL_START_GRACE:
            raise BookingError("policy")
        rule = db.execute("SELECT * FROM rules WHERE id=?", (grant.rule_id,)).fetchone()
        candidate = db.execute("SELECT * FROM classes WHERE id=?", (target.class_id,)).fetchone()
        if rule is None or candidate is None or not self.store.matches(candidate, rule):
            raise BookingError("policy")
        self._check_account(db)

    def claim(self, class_id, mode):
        if mode not in {"dry_run", "supervised", "trial"} or (mode == "trial") != (self.trial is not None):
            raise BookingError("policy")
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
                """SELECT 1 FROM booking_attempts a WHERE a.mode='supervised' AND a.status='confirmed'
                   AND NOT EXISTS (SELECT 1 FROM booking_trial t WHERE t.attempt_id=a.id) LIMIT 1""",
            ).fetchone():
                raise LedgerConflict("The first supervised registration is already complete.")
            if mode != "trial" and db.execute("SELECT 1 FROM booking_trial WHERE phase='running'").fetchone():
                raise LedgerConflict("The controlled trial already holds the booking slot.")
            if db.execute(
                """SELECT 1 FROM booking_attempts WHERE at>? AND
                   (status='interrupted' OR (status='blocked' AND detail=?))""",
                (stamp(clock - timedelta(minutes=1)), DETAILS["browser"]),
            ).fetchone():
                raise LedgerConflict("Wait one minute before another preflight.")
            target = self._eligible(db, class_id, clock)
            if mode == "trial":
                self._check_trial(db, target, clock)
            else:
                self._check_account(db, allow_unbound=True)
            attempt_id = uuid4().hex
            db.execute(
                """INSERT INTO booking_attempts
                   (id,class_id,name,location,start,end,url,mode,status,detail,created_at,at,lease_until,room_required,course)
                   VALUES (?,?,?,?,?,?,?,?,'preparing',?,?,?,?,?,?)""",
                (attempt_id, class_id, target.name, target.location, target.start, target.end, target.url,
                 "supervised" if mode == "trial" else mode, DETAILS["preparing"], stamp(clock), stamp(clock), stamp(clock + timedelta(minutes=5)),
                 target.room_required, target.course),
            )
            if mode == "trial":
                db.execute("UPDATE booking_trial SET attempt_id=? WHERE id=1", (attempt_id,))
            self.store.event(db, "booking_preparing", f"{DETAILS['preparing']} Attempt {attempt_id}.", clock)
        return attempt_id, target

    def set_status(self, attempt_id, expected, status, code, *, reference=None):
        with self.store.connection(True) as db:
            attempt = db.execute("SELECT * FROM booking_attempts WHERE id=?", (attempt_id,)).fetchone()
            if attempt is None or attempt["status"] not in expected:
                raise LedgerConflict("The booking attempt no longer owns this action.")
            self._transition(db, attempt, status, code, reference=reference)

    def record_checkout_amount(self, attempt_id, stage, amount):
        displayed, code_displayed = amount.audit_fields()
        if displayed is None:
            return
        with self.store.connection(True) as db:
            db.execute(
                """INSERT INTO booking_checkout_amounts
                   (attempt_id, stage, displayed, currency_code_displayed, observed_at) VALUES (?,?,?,?,?)""",
                (attempt_id, stage, displayed, code_displayed, stamp(self.clock())),
            )

    def record_membership_check(self, attempt_id, stage, membership_type):
        with self.store.connection(True) as db:
            db.execute(
                """INSERT INTO booking_membership_checks
                   (attempt_id, stage, membership_type, observed_at) VALUES (?,?,?,?)""",
                (attempt_id, stage, membership_type, stamp(self.clock())),
            )

    def record_order_confirmation(self, attempt_id, reference, *, reconciliation=False):
        state = "unknown" if reconciliation else "submitting"
        with self.store.connection(True) as db:
            recorded = db.execute(
                """INSERT INTO booking_order_confirmations(attempt_id, reference, observed_at)
                   SELECT id, ?, ? FROM booking_attempts WHERE id=? AND status=?""",
                (reference, stamp(self.clock()), attempt_id, state),
            )
            if recorded.rowcount != 1:
                raise LedgerConflict("The booking attempt no longer owns this confirmation.")

    def order_confirmation(self, attempt_id):
        with self.store.connection() as db:
            return db.execute(
                "SELECT reference FROM booking_order_confirmations WHERE attempt_id=?", (attempt_id,),
            ).fetchone()

    def activity_baseline(self, attempt_id):
        with self.store.connection() as db:
            row = db.execute("SELECT fingerprints FROM booking_activity_baselines WHERE attempt_id=?", (attempt_id,)).fetchone()
        if row is not None:
            return tuple(json.loads(row["fingerprints"]))
        return None

    def begin_submission(self, attempt_id, target, *, activity_baseline=None):
        with self.store.connection(True) as db:
            attempt = db.execute("SELECT * FROM booking_attempts WHERE id=?", (attempt_id,)).fetchone()
            clock = self.clock()
            if (attempt is None or attempt["mode"] != "supervised" or attempt["status"] != "review"
                    or stamp(clock) >= attempt["lease_until"]):
                raise BookingError("policy")
            if target != self._eligible(db, attempt["class_id"], clock):
                raise BookingError("policy")
            self._check_account(db)
            trial_attempt = db.execute("SELECT 1 FROM booking_trial WHERE attempt_id=?", (attempt_id,)).fetchone()
            if self.trial is not None or trial_attempt:
                self._check_trial(db, target, clock, attempt_id)
                if activity_baseline is None:
                    raise BookingError("history_pending")
            if activity_baseline is not None:
                db.execute("INSERT INTO booking_activity_baselines VALUES(?,?)", (attempt_id, json.dumps(activity_baseline)))
            self._transition(db, attempt, "submitting", "submitting")

    def uncertain(self, attempt_id):
        self.recover()
        with self.store.connection() as db:
            self._check_account(db)
            attempt = db.execute("SELECT * FROM booking_attempts WHERE id=? AND status='unknown'", (attempt_id,)).fetchone()
        if attempt is None:
            raise LedgerConflict("There is no uncertain attempt with that ID.")
        return Occurrence.from_row(attempt)
