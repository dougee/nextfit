from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, date
import sqlite3
import os
from pathlib import Path
from uuid import uuid4
from .calendar import TZ, UTC, opening, stamp, clean, fitness_facility
from .booking_store import BOOKING_SCHEMA, TRIAL_SCHEMA

RULES_SCHEMA = """CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, location TEXT NOT NULL,
    weekday INTEGER NOT NULL, local_time TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL, location_scope TEXT NOT NULL DEFAULT 'room' CHECK(location_scope IN ('room', 'facility')),
    UNIQUE(name, location, weekday, local_time, source, location_scope)
)"""

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL DEFAULT 1, holiday_from TEXT, holiday_to TEXT, last_sync TEXT, sync_status TEXT NOT NULL DEFAULT 'Not run', last_tick TEXT);
INSERT OR IGNORE INTO settings(id) VALUES(1);
CREATE TABLE IF NOT EXISTS classes (id TEXT PRIMARY KEY, name TEXT NOT NULL, location TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, opens TEXT NOT NULL, source TEXT NOT NULL, url TEXT NOT NULL DEFAULT '', course TEXT NOT NULL DEFAULT '', availability TEXT NOT NULL, public_fee TEXT NOT NULL, action TEXT NOT NULL, demo_cents INTEGER, demo_member INTEGER, seen TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS class_start_idx ON classes(start);
{RULES_SCHEMA};
CREATE TABLE IF NOT EXISTS attempts(class_id TEXT PRIMARY KEY REFERENCES classes(id), status TEXT NOT NULL, detail TEXT NOT NULL, at TEXT NOT NULL, reference TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL);
"""
def now():
    return datetime.now(UTC)

def wall(value):
    # ISO wall time encoded with Z solely for browser UTC formatting.
    return datetime.fromisoformat(value).astimezone(TZ).replace(tzinfo=None).isoformat(timespec="seconds")+"Z" if value else None

class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.executescript(BOOKING_SCHEMA)
        with self.connection(True) as db:
            if "location_scope" not in {column["name"] for column in db.execute("PRAGMA table_info(rules)")}:
                db.execute("ALTER TABLE rules RENAME TO rules_previous")
                db.execute(RULES_SCHEMA)
                db.execute("""INSERT INTO rules(id,name,location,weekday,local_time,enabled,source)
                              SELECT id,name,location,weekday,local_time,enabled,source FROM rules_previous""")
                db.execute("DROP TABLE rules_previous")
            attempt_columns = {column["name"] for column in db.execute("PRAGMA table_info(booking_attempts)")}
            if "room_required" not in attempt_columns:
                db.execute("ALTER TABLE booking_attempts ADD COLUMN room_required INTEGER NOT NULL DEFAULT 1 CHECK(room_required IN (0, 1))")
            if "course" not in attempt_columns:
                db.execute("ALTER TABLE booking_attempts ADD COLUMN course TEXT NOT NULL DEFAULT ''")
                db.execute("""UPDATE booking_attempts SET course=COALESCE(
                              (SELECT course FROM classes WHERE classes.id=booking_attempts.class_id), '')""")
            db.execute(TRIAL_SCHEMA)
            db.execute("INSERT OR IGNORE INTO booking_trial(id) VALUES (1)")

    @contextmanager
    def connection(self, write=False):
        con=sqlite3.connect(self.path, timeout=15)
        con.row_factory=sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    @staticmethod
    def event(db, kind, detail, clock=None):
        db.execute("INSERT INTO events(at,kind,detail) VALUES(?,?,?)", (stamp(clock or now()),kind,detail))

    def import_classes(self, items, source, clock=None, *, warning=""):
        clock = clock or now()
        if source not in {"perfectmind","demo"} or any(i["source"] != source for i in items):
            raise ValueError("Mixed or unsupported source")
        fields = "id name location start end opens source url course availability public_fee action demo_cents demo_member".split()
        keys = ",".join(fields+["seen"])
        updates = ",".join(f"{f}=excluded.{f}" for f in fields[1:]+["seen"])
        with self.connection(True) as db:
            for i in items:
                db.execute(f"INSERT INTO classes({keys}) VALUES({','.join('?' for _ in range(len(fields)+1))}) ON CONFLICT(id) DO UPDATE SET {updates}", [i[f] for f in fields]+[stamp(clock)])
            if source=="perfectmind":
                status = f"Imported {len(items)} public occurrences"
                if warning:
                    status += ". " + warning
                db.execute("UPDATE settings SET last_sync=?, sync_status=? WHERE id=1",(stamp(clock),status))
                self.event(db, "discovery_warning" if warning else "discovery", status, clock)
            else:
                self.event(db, "demo", f"Imported {len(items)} {source} occurrences", clock)
        return len(items)

    def sync_failed(self, detail):
        with self.connection(True) as db:
            db.execute("UPDATE settings SET sync_status=? WHERE id=1",(detail,))
            self.event(db,"discovery_error",detail)

    def follow(self, class_id, *, location_scope="room", enabled=True):
        if location_scope not in {"room", "facility"}:
            raise ValueError("Choose an exact location or a facility")
        with self.connection(True) as db:
            c=db.execute("SELECT * FROM classes WHERE id=?",(class_id,)).fetchone()
            if not c: raise KeyError(class_id)
            local=datetime.fromisoformat(c["start"]).astimezone(TZ)
            location = c["location"]
            if location_scope == "facility":
                location = fitness_facility(location) if c["source"] == "perfectmind" else None
                if location is None:
                    raise ValueError("A recognized PerfectMind facility is required")
            rule = db.execute("""INSERT INTO rules(name, location, weekday, local_time, source, location_scope, enabled)
                          VALUES (?, ?, ?, ?, ?, ?, ?)
                          ON CONFLICT(name, location, weekday, local_time, source, location_scope)
                          DO UPDATE SET enabled=MAX(rules.enabled, excluded.enabled) RETURNING id,enabled""",
                       (c["name"], location, local.weekday(), local.strftime("%H:%M"), c["source"], location_scope, int(enabled))).fetchone()
            action = "Following" if rule["enabled"] else "Prepared disabled rule for"
            self.event(db,"rule",f"{action} {c['name']} on {local.strftime('%A %H:%M')}")
            return rule["id"]
    
    def toggle_rule(self, rid, enabled):
        with self.connection(True) as db:
            r=db.execute("SELECT * FROM rules WHERE id=?",(rid,)).fetchone()
            if not r: raise KeyError(rid)
            db.execute("UPDATE rules SET enabled=? WHERE id=?",(int(enabled),rid))
            self.event(db,"rule",f"{'Enabled' if enabled else 'Disabled'} {r['name']}")

    def set_settings(self, paused, holiday_from, holiday_to):
        if bool(holiday_from)!=bool(holiday_to):
            raise ValueError("Provide both holiday dates")
        if holiday_from and date.fromisoformat(holiday_from)>date.fromisoformat(holiday_to):
            raise ValueError("Holiday end precedes start")
        with self.connection(True) as db:
            db.execute("UPDATE settings SET paused=?,holiday_from=?,holiday_to=? WHERE id=1",(int(paused),holiday_from,holiday_to))
            self.event(db,"settings","Scheduler paused" if paused else "Scheduler resumed")

    @staticmethod
    def matches(c,r):
        local=datetime.fromisoformat(c["start"]).astimezone(TZ)
        location = fitness_facility(c["location"]) if r["location_scope"] == "facility" else c["location"]
        return (r["enabled"] and c["source"] == r["source"] and location is not None
                and clean(c["name"]).casefold() == clean(r["name"]).casefold()
                and clean(location).casefold() == clean(r["location"]).casefold()
                and local.weekday() == r["weekday"] and local.strftime("%H:%M") == r["local_time"])

    @staticmethod
    def holiday(c,settings):
        local=datetime.fromisoformat(c["start"]).astimezone(TZ).date().isoformat()
        return bool(settings["holiday_from"] and settings["holiday_from"]<=local<=settings["holiday_to"])

    @staticmethod
    def stale(c,settings,clock):
        # Only classes from the most recent successful public snapshot are current.
        return c["source"]=="perfectmind" and (c["seen"]!=settings["last_sync"] or datetime.fromisoformat(c["seen"]) < clock-timedelta(hours=24))

    def tick(self,clock=None):
        clock=clock or now()
        with self.connection(True) as db:
            settings=db.execute("SELECT * FROM settings WHERE id=1").fetchone()
            db.execute("UPDATE settings SET last_tick=? WHERE id=1",(stamp(clock),))
            if settings["paused"]: return 0
            rules=db.execute("SELECT * FROM rules WHERE enabled=1").fetchall()
            # Unique attempt key plus transaction lock ensures no duplicate run.
            classes=db.execute("SELECT * FROM classes WHERE opens<=? AND start>? AND id NOT IN (SELECT class_id FROM attempts)",(stamp(clock),stamp(clock))).fetchall()
            count=0
            for c in classes:
                if not any(self.matches(c,r) for r in rules) or self.holiday(c,settings) or self.stale(c,settings,clock): continue
                if c["source"]=="perfectmind" and c["action"]=="Closed":
                    # A closed card is valid for discovery, not a ready booking.
                    continue
                if c["source"]=="perfectmind":
                    status,detail,ref="manual_ready","Booking window open. Verify availability and the final $0.00 amount in PerfectMind.",None
                elif c["demo_member"] != 1:
                    status,detail,ref="demo_blocked","Simulation: membership not verified.",None
                elif c["demo_cents"] != 0:
                    status,detail,ref="demo_blocked","Simulation: final checkout total is not exactly $0.",None
                elif c["action"]!="Register":
                    status,detail,ref="demo_full","Simulation: class unavailable; no waitlist joined.",None
                else:
                    status,detail,ref="demo_success","Simulation: verified $0 and simulated confirmation.","SIM-"+uuid4().hex[:8].upper()
                db.execute("INSERT INTO attempts VALUES(?,?,?,?,?)",(c["id"],status,detail,stamp(clock),ref))
                self.event(db,status,c["name"]+": "+detail,clock)
                count+=1
            return count

    def dashboard(self,clock=None):
        clock=clock or now()
        with self.connection() as db:
            settings=dict(db.execute("SELECT * FROM settings WHERE id=1").fetchone())
            for key in ("last_tick","last_sync"): settings[key+"_local"]=wall(settings[key])
            rules=[dict(r) for r in db.execute("SELECT * FROM rules ORDER BY weekday,local_time")]
            classes=[]
            for c in db.execute("SELECT c.*,a.status,a.detail,a.at,a.reference FROM classes c LEFT JOIN attempts a ON a.class_id=c.id WHERE c.start>? ORDER BY start",(stamp(clock),)):
                c=dict(c)
                c["following_scopes"] = sorted({r["location_scope"] for r in rules if self.matches(c, r)})
                c["following"] = bool(c["following_scopes"])
                c["facility"] = fitness_facility(c["location"]) if c["source"] == "perfectmind" else None
                c["stale"]=self.stale(c,settings,clock)
                c["holiday"]=self.holiday(c,settings)
                for key in ("start","end","opens","at"): c[key+"_local"]=wall(c[key])
                classes.append(c)
            log=[dict(r) for r in db.execute("SELECT a.*,c.name,c.location,c.start,c.source FROM attempts a JOIN classes c ON c.id=a.class_id ORDER BY a.at DESC LIMIT 100")]
            events=[dict(r) for r in db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 30")]
            booking_history = [dict(row) for row in db.execute(
                """SELECT a.id AS attempt_id, a.class_id, a.name, a.location, a.start, a.status, a.detail, a.at,
                          a.reference, a.lease_until, CASE WHEN t.attempt_id IS NULL THEN a.mode ELSE 'trial' END AS mode,
                          'perfectmind' AS source,
                          COALESCE(f.displayed, r.displayed) AS checkout_amount,
                          COALESCE(f.currency_code_displayed, r.currency_code_displayed) AS currency_code_displayed,
                          COALESCE(f.stage, r.stage) AS checkout_amount_stage,
                          COALESCE(fm.membership_type, rm.membership_type) AS membership_type,
                          COALESCE(fm.stage, rm.stage) AS membership_check_stage
                   FROM booking_attempts a
                   LEFT JOIN booking_trial t ON t.attempt_id=a.id
                   LEFT JOIN booking_checkout_amounts f ON f.attempt_id=a.id AND f.stage='final'
                   LEFT JOIN booking_checkout_amounts r ON r.attempt_id=a.id AND r.stage='review'
                   LEFT JOIN booking_membership_checks fm ON fm.attempt_id=a.id AND fm.stage='final'
                   LEFT JOIN booking_membership_checks rm ON rm.attempt_id=a.id AND rm.stage='review'
                   ORDER BY a.at DESC, a.rowid DESC LIMIT 100"""
            )]
            for c in log + booking_history:
                for key in ("start","at"): c[key+"_local"]=wall(c[key])
                lease = c.pop("lease_until", None)
                if c["status"] == "submitting" and lease <= stamp(clock):
                    c["status"] = "unknown"
                    c["detail"] = "Submission may have been interrupted. Reconcile this attempt before any new action."
            for e in events: e["at_local"]=wall(e["at"])
            return dict(settings=settings,rules=rules,classes=classes,history=log,
                        booking_history=booking_history,events=events,now=stamp(clock))

    def confirmed_classes(self):
        with self.connection() as db:
            return db.execute(
                """SELECT class_id, name, location, start, end, at FROM booking_attempts
                   WHERE status='confirmed' ORDER BY start"""
            ).fetchall()

    def seed_demo(self,clock=None):
        clock=clock or now()
        local=clock.astimezone(TZ)
        # Explicitly fake facilities distinguish simulations from real selections.
        plans=[("Pilates","Demo Fitness Studio",0,0,"Register",1),("Group Spin","Demo Spin Studio",1,0,"Register",1),("Yoga","Demo Fitness Studio",2,648,"Register",1),("Body Sculpt","Demo Fitness Studio",3,0,"Waitlist",1),("Core & Sculpt","Demo Fitness Studio",4,0,"Register",0)]
        tomorrow=local.date()+timedelta(days=1)
        items=[]
        for name,loc,offset,cents,action,member in plans:
            for week in range(3):
                dt=datetime.combine(tomorrow+timedelta(days=offset+7*week),datetime.strptime("08:00","%H:%M").time(),TZ)
                start=dt.astimezone(UTC)
                items.append(dict(id=f"demo:{name}:{dt.date()}",name=name,location=loc,start=stamp(start),end=stamp(start+timedelta(hours=1)),opens=stamp(opening(start)),source="demo",url="",course="DEMO",availability="5 spots left" if action=="Register" else "FULL",public_fee="$0.00–$6.48 (demo)",action=action,demo_cents=cents,demo_member=member))
        return self.import_classes(items,"demo",clock)
