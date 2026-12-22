"""Durable controls for one approved occurrence of one recurring booking rule."""
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import subprocess
from uuid import uuid4

from .booking_store import BookingError, BookingLedger, TRIAL_START_GRACE, TrialAuthorization, supervised_confirmed
from .calendar import opening, stamp
from .store import wall


POLL_SECONDS = 10
RUN_LEASE = timedelta(minutes=8)
NOTIFICATION_EVENTS = frozenset({"success", "failure", "session", "manual"})


class TrialError(RuntimeError):
    """A fixed, dashboard-safe message about a rejected control."""


@dataclass(frozen=True)
class TrialRun:
    authorization: TrialAuthorization
    class_id: str


def desktop_notice(category, detail):
    try:
        subprocess.run(["notify-send", "--", "NextFit controlled trial", detail], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        pass


class Trial:
    def __init__(self, store, clock, *, approved_rule=None, notify=desktop_notice):
        self.store = store
        self.clock = clock
        self.approved_rule = approved_rule
        self.notify = notify

    def _row(self, db):
        return db.execute("SELECT * FROM booking_trial WHERE id=1").fetchone()

    def _rule(self, db, rule_id):
        return db.execute("SELECT * FROM rules WHERE id=? AND source='perfectmind'", (rule_id,)).fetchone()

    def _candidate(self, db, rule, clock):
        if rule is None:
            return None
        settings = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
        # A disabled rule can preview its schedule. Arming always requires an enabled rule.
        definition = dict(rule, enabled=1)
        candidates = []
        for row in db.execute("""SELECT * FROM classes WHERE source='perfectmind' AND seen=? AND start>?
                              AND action IN ('Register','More Info') ORDER BY start,id""",
                              (settings["last_sync"], stamp(clock))):
            starts = datetime.fromisoformat(row["start"])
            opens = opening(starts)
            if (opens < clock or self.store.stale(row, settings, clock) or self.store.holiday(row, settings)
                    or not self.store.matches(row, definition)):
                continue
            if candidates and starts != candidates[0][1]:
                break
            candidates.append((row, starts, opens))
        return candidates[0] if len(candidates) == 1 else None

    def snapshot(self):
        clock = self.clock()
        with self.store.connection() as db:
            trial = self._row(db)
            rule = self._rule(db, trial["rule_id"])
            settings = db.execute("SELECT paused FROM settings WHERE id=1").fetchone()
            approved = self.approved_rule is not None and trial["rule_id"] == self.approved_rule
            supervised = supervised_confirmed(db)
            preview = self._candidate(db, rule, clock) if trial["phase"] == "draft" else None
            attempt = db.execute("SELECT status,detail FROM booking_attempts WHERE id=?", (trial["attempt_id"],)).fetchone()
        heartbeat = trial["last_tick"]
        healthy = heartbeat is not None and 0 <= (clock - datetime.fromisoformat(heartbeat)).total_seconds() <= 3 * POLL_SECONDS
        starts_at = trial["starts_at"] or (stamp(preview[1]) if preview else None)
        opens_at = trial["opens_at"] or (stamp(preview[2]) if preview else None)
        reconciled = (trial["phase"] == "finished" and attempt is not None
                      and attempt["status"] in {"confirmed", "duplicate", "unknown"})
        return {
            "rule_id": trial["rule_id"], "approved_rule_id": self.approved_rule,
            "mode": trial["mode"], "phase": trial["phase"], "approval_ready": approved and supervised,
            "can_enable": (approved and supervised and rule is not None and bool(rule["enabled"])
                           and not settings["paused"] and trial["mode"] != "enabled"
                           and trial["phase"] in {"draft", "scheduled"} and opens_at is not None
                           and clock <= datetime.fromisoformat(opens_at)),
            "opening_utc": opens_at, "opening_local": wall(opens_at), "class_start_local": wall(starts_at),
            "last_check_utc": heartbeat, "last_check_local": wall(heartbeat), "healthy": healthy,
            "outcome": attempt["status"] if reconciled else trial["outcome"],
            "detail": attempt["detail"] if reconciled else trial["detail"],
            "manual_verification": trial["intervention"] == "waiting",
            "attempt_id": trial["attempt_id"], "desktop_events": json.loads(trial["desktop_events"]),
        }

    def select_rule(self, rule_id):
        with self.store.connection(True) as db:
            trial = self._row(db)
            if trial["phase"] != "draft" or trial["mode"] != "disabled":
                raise TrialError("Disable the scheduled trial before changing its rule.")
            if rule_id is not None and self._rule(db, rule_id) is None:
                raise TrialError("Choose one real PerfectMind recurring rule.")
            db.execute("UPDATE booking_trial SET rule_id=? WHERE id=1", (rule_id,))

    def set_desktop_events(self, events):
        if not set(events) <= NOTIFICATION_EVENTS:
            raise TrialError("Unknown trial notification type.")
        with self.store.connection(True) as db:
            db.execute("UPDATE booking_trial SET desktop_events=? WHERE id=1", (json.dumps(sorted(set(events))),))

    def set_mode(self, mode):
        if mode not in {"enabled", "paused", "disabled"}:
            raise TrialError("Choose Enable, Pause or Disable.")
        clock = self.clock()
        with self.store.connection(True) as db:
            trial = self._row(db)
            if mode == "enabled":
                if self.approved_rule is None or self.approved_rule != trial["rule_id"] or not supervised_confirmed(db):
                    raise TrialError("This rule needs separate local approval and a verified supervised booking.")
                if trial["phase"] not in {"draft", "scheduled"}:
                    raise TrialError("The trial has already used its one attempt.")
                rule = self._rule(db, trial["rule_id"])
                settings = db.execute("SELECT paused FROM settings WHERE id=1").fetchone()
                if rule is None or not rule["enabled"] or settings["paused"]:
                    raise TrialError("Enable the selected rule and resume the main scheduler first.")
                if trial["phase"] == "draft":
                    candidate = self._candidate(db, rule, clock)
                    if candidate is None:
                        raise TrialError("Refresh the calendar and check for one future, unambiguous opening.")
                    row, starts, opens = candidate
                    db.execute("""UPDATE booking_trial SET phase='scheduled', class_id=?, opens_at=?, starts_at=?
                                  WHERE id=1""", (row["id"], stamp(opens), stamp(starts)))
                elif clock > datetime.fromisoformat(trial["opens_at"]):
                    raise TrialError("The scheduled opening has passed. The trial cannot be rearmed.")
            elif mode == "disabled" and trial["phase"] == "scheduled" and clock < datetime.fromisoformat(trial["opens_at"]):
                db.execute("""UPDATE booking_trial SET phase='draft', class_id=NULL, opens_at=NULL, starts_at=NULL
                              WHERE id=1""")
            db.execute("UPDATE booking_trial SET mode=? WHERE id=1", (mode,))
            self.store.event(db, "booking_trial", f"Controlled trial {mode}.", clock)

    def _finish(self, db, clock, outcome, detail):
        db.execute("""UPDATE booking_trial SET phase='finished', mode='disabled', outcome=?, detail=?, intervention=NULL
                      WHERE id=1""", (outcome, detail))
        category = "success" if outcome == "confirmed" else (outcome if outcome == "session" else "failure")
        self.store.event(db, "booking_trial_" + category, detail, clock)
        return category in json.loads(self._row(db)["desktop_events"]), category, detail

    def finish(self, run, outcome, detail):
        notice = None
        with self.store.connection(True) as db:
            trial = self._row(db)
            if trial["phase"] == "running" and trial["run_id"] == run.authorization.run_id:
                attempt = db.execute("SELECT status,detail FROM booking_attempts WHERE id=?", (trial["attempt_id"],)).fetchone()
                if attempt and attempt["status"] == "submitting":
                    db.execute("UPDATE booking_trial SET mode='disabled', intervention=NULL, detail=? WHERE id=1",
                               ("The order may have been sent. Reconciliation is required.",))
                else:
                    if attempt and attempt["status"] in {"confirmed", "unknown", "duplicate"}:
                        outcome, detail = attempt["status"], attempt["detail"]
                    notice = self._finish(db, self.clock(), outcome, detail)
        if notice and notice[0]:
            self.notify(*notice[1:])

    def poll(self, active_run_id=None):
        clock = self.clock()
        run, notice, delay = None, None, POLL_SECONDS
        with self.store.connection(True) as db:
            trial = self._row(db)
            db.execute("UPDATE booking_trial SET last_tick=? WHERE id=1", (stamp(clock),))
            if trial["phase"] == "running" and active_run_id != trial["run_id"]:
                attempt = db.execute("SELECT status,detail FROM booking_attempts WHERE id=?", (trial["attempt_id"],)).fetchone()
                if attempt and attempt["status"] not in {"preparing", "review", "submitting"}:
                    notice = self._finish(db, clock, attempt["status"], attempt["detail"])
                elif clock >= datetime.fromisoformat(trial["claimed_at"]) + RUN_LEASE:
                    BookingLedger(self.store, self.clock)._recover(db, clock)
                    attempt = db.execute("SELECT status,detail FROM booking_attempts WHERE id=?", (trial["attempt_id"],)).fetchone()
                    outcome = attempt["status"] if attempt else "interrupted"
                    detail = attempt["detail"] if attempt else "The trial stopped after claiming the opening. Check Activity before taking another action."
                    notice = self._finish(db, clock, outcome, detail)
            elif trial["phase"] == "scheduled":
                opens = datetime.fromisoformat(trial["opens_at"])
                if clock > opens + TRIAL_START_GRACE:
                    notice = self._finish(db, clock, "missed", "The scheduled opening was missed. The trial placed no order.")
                elif self.approved_rule is None or self.approved_rule != trial["rule_id"]:
                    if trial["mode"] == "enabled":
                        db.execute("UPDATE booking_trial SET mode='paused' WHERE id=1")
                elif trial["mode"] == "enabled" and clock < opens:
                    delay = min(delay, (opens - clock).total_seconds())
                elif trial["mode"] == "enabled":
                    settings = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
                    rule = self._rule(db, trial["rule_id"])
                    row = db.execute("SELECT * FROM classes WHERE id=?", (trial["class_id"],)).fetchone()
                    unknown = db.execute("SELECT 1 FROM booking_attempts WHERE status='unknown'").fetchone()
                    if (settings["paused"] or rule is None or row is None or self.store.holiday(row, settings)
                            or not self.store.matches(row, rule) or unknown or not supervised_confirmed(db)):
                        notice = self._finish(db, clock, "blocked", "A scheduler, rule or account-history safeguard blocked the trial.")
                    else:
                        grant = TrialAuthorization(uuid4().hex, trial["rule_id"])
                        run = TrialRun(grant, trial["class_id"])
                        db.execute("UPDATE booking_trial SET phase='running', run_id=?, claimed_at=? WHERE id=1",
                                   (grant.run_id, stamp(clock)))
                        self.store.event(db, "booking_trial", "The controlled trial claimed its one scheduled opening.", clock)
        if notice and notice[0]:
            self.notify(*notice[1:])
        return run, delay

    def running(self, run):
        with self.store.connection() as db:
            trial = self._row(db)
            return (trial["phase"], trial["mode"], trial["run_id"]) == ("running", "enabled", run.authorization.run_id)

    def stop_running(self, run):
        with self.store.connection(True) as db:
            db.execute("UPDATE booking_trial SET mode='paused' WHERE phase='running' AND run_id=?",
                       (run.authorization.run_id,))

    def request_manual(self, run):
        detail = "Complete reCAPTCHA in the local Firefox window, then choose Continue verification."
        with self.store.connection(True) as db:
            trial = self._row(db)
            if (trial["phase"], trial["mode"], trial["run_id"]) != ("running", "enabled", run.authorization.run_id):
                return False
            db.execute("UPDATE booking_trial SET intervention='waiting', detail=? WHERE id=1", (detail,))
            self.store.event(db, "booking_trial_manual", detail, self.clock())
            notify = "manual" in json.loads(trial["desktop_events"])
        if notify:
            self.notify("manual", detail)
        return True

    def continue_manual(self):
        with self.store.connection(True) as db:
            if db.execute("""UPDATE booking_trial SET intervention='ready'
                             WHERE id=1 AND phase='running' AND mode='enabled' AND intervention='waiting'""").rowcount != 1:
                raise TrialError("There is no enabled trial waiting for manual verification.")

    def take_manual_response(self, run):
        with self.store.connection(True) as db:
            return db.execute("""UPDATE booking_trial SET intervention=NULL, detail=NULL WHERE id=1 AND phase='running'
                                 AND mode='enabled' AND run_id=? AND intervention='ready'""",
                              (run.authorization.run_id,)).rowcount == 1
