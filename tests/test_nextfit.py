from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
from pathlib import Path
import sqlite3
import unittest
from fastapi.testclient import TestClient
from nextfit.calendar import parse_row, opening, localize, TZ, stamp
from nextfit.store import Store
from nextfit.app import create_app

UTC=timezone.utc
CLOCK=datetime(2026,12,20,14,0,tzinfo=UTC)
ROW=dict(day="Sun, Dec 20th, 2026",name="Pilates",course="#100674",time="08:00 am - 09:00 am",location="Maple Ridge Leisure Centre - Fitness Studio (MU1) - Maple Ridge Leisure Centre",fee="$0.00 - $6.48",spots="5 spots left",action="Register",onclick="onBookButtonClick('/23724/Reports/BookMe4LandingPages/Class?widgetId=47fd20cf-24b1-4cbe-89a0-d25473cacb49&redirectedFromEmbededMode=False&classId=5234ef27-563a-1b69-64c3-35418679e723&occurrenceDate=20261220')")
class TimeTests(unittest.TestCase):
    def test_sunday(self):
        start=localize(datetime(2026,12,27,8))
        self.assertEqual(opening(start).astimezone(TZ).strftime("%A %H:%M"),"Friday 06:00")
    def test_spring_forward(self):
        start=localize(datetime(2026,3,8,8))
        self.assertEqual(opening(start).astimezone(TZ).strftime("%A %H:%M"),"Friday 05:00")
    def test_fall_back(self):
        start=localize(datetime(2025,11,2,8))
        self.assertEqual(opening(start).astimezone(TZ).strftime("%A %H:%M"),"Friday 07:00")
    def test_bc_permanent_pacific_time(self):
        self.assertEqual(localize(datetime(2026,12,27,8)).hour,15)
        self.assertEqual(localize(datetime(2027,7,1,8)).hour,15)
        self.assertEqual(opening(localize(datetime(2026,11,1,8))).astimezone(TZ).strftime("%A %H:%M"),"Friday 06:00")
    def test_ambiguous_time_rejected(self):
        with self.assertRaises(ValueError): localize(datetime(2025,11,2,1,30))
    def test_nonexistent_time_rejected(self):
        with self.assertRaises(ValueError): localize(datetime(2026,3,8,2,30))
    def test_occurrence(self):
        c=parse_row(ROW)
        self.assertEqual(c["start"],"2026-12-20T15:00:00+00:00")
        self.assertEqual(c["opens"],"2026-12-18T13:00:00+00:00")
        self.assertIsNone(c["demo_cents"])
        self.assertEqual(c["public_fee"],"$0.00 - $6.48")
    def test_guid_date_unique(self):
        a=parse_row(ROW)
        b=parse_row({**ROW,"day":"Sun, Dec 27th, 2026","onclick":ROW["onclick"].replace("20261220","20261227")})
        self.assertNotEqual(a["id"],b["id"])
    def test_bad_url(self):
        with self.assertRaises(ValueError): parse_row({**ROW,"onclick":ROW["onclick"].replace("('/","('https://evil.example/")})
    def test_bad_date(self):
        with self.assertRaises(ValueError): parse_row({**ROW,"day":"Mon, Dec 21st, 2026"})
    def test_unrecognized_action(self):
        with self.assertRaises(ValueError): parse_row({**ROW,"action":"Unknown"})

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.path=Path(self.tmp.name)/"test.db"
        self.s=Store(self.path)
        self.s.seed_demo(CLOCK)
    def tearDown(self): self.tmp.cleanup()
    def item(self,name):
        return next(c for c in self.s.dashboard(CLOCK)["classes"] if c["name"]==name)
    def unpause(self): self.s.set_settings(False,None,None)
    def test_defaults_paused(self):
        c=self.item("Pilates"); self.s.follow(c["id"])
        self.assertEqual(self.s.tick(CLOCK),0)
    def test_exact_window(self):
        c=self.item("Pilates");self.s.follow(c["id"]);self.unpause()
        opening=datetime.fromisoformat(c["opens"])
        self.assertEqual(self.s.tick(opening-timedelta(seconds=1)),0)
        self.assertEqual(self.s.tick(opening),1)
        self.assertEqual(self.s.dashboard(CLOCK)["history"][0]["status"],"demo_success")
    def test_restart_no_duplicate(self):
        c=self.item("Pilates"); self.s.follow(c["id"]);self.unpause()
        self.assertEqual(self.s.tick(CLOCK),1)
        self.assertEqual(Store(self.path).tick(CLOCK),0)
        self.assertEqual(len(self.s.dashboard(CLOCK)["history"]),1)
    def test_follow_multiple_weeks(self):
        c=self.item("Pilates");self.s.follow(c["id"])
        self.assertEqual(sum(c["following"] for c in self.s.dashboard(CLOCK)["classes"]),3)
    def test_explicit_facility_rule_follows_other_rooms_only_at_that_facility(self):
        original = parse_row(ROW)
        different_room = dict(original, id="room-two", location="Maple Ridge Leisure Centre - Spin Studio")
        other_facility = dict(original, id="other-facility", location="Albion Community Centre - Spin Studio")
        self.s.import_classes([original, different_room, other_facility], "perfectmind", CLOCK)
        self.s.follow(original["id"])
        self.s.follow(original["id"], location_scope="facility")
        scopes = {item["id"]: item["following_scopes"] for item in self.s.dashboard(CLOCK)["classes"]}
        self.assertEqual(scopes[original["id"]], ["facility", "room"])
        self.assertEqual(scopes[different_room["id"]], ["facility"])
        self.assertEqual(scopes[other_facility["id"]], [])
        with self.assertRaises(ValueError):
            self.s.follow(self.item("Group Spin")["id"], location_scope="facility")

    def test_legacy_rule_migration_preserves_exact_scope_and_disabled_state(self):
        path = Path(self.tmp.name) / "legacy.db"
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TABLE rules(id INTEGER PRIMARY KEY, name TEXT NOT NULL, location TEXT NOT NULL,
                       weekday INTEGER NOT NULL, local_time TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                       source TEXT NOT NULL, UNIQUE(name,location,weekday,local_time,source))""")
            db.execute("INSERT INTO rules VALUES(7,'Pilates',?,6,'08:00',0,'perfectmind')", (ROW["location"],))
        [rule] = Store(path).dashboard(CLOCK)["rules"]
        self.assertEqual((rule["id"], rule["location"], rule["enabled"], rule["location_scope"]),
                         (7, ROW["location"], 0, "room"))
    def test_wrong_fee(self):
        c=self.item("Yoga");self.s.follow(c["id"]);self.unpause()
        self.s.tick(datetime.fromisoformat(c["opens"]))
        self.assertEqual(self.s.dashboard(CLOCK)["history"][0]["status"],"demo_blocked")
    def test_full(self):
        c=self.item("Body Sculpt");self.s.follow(c["id"]);self.unpause()
        self.s.tick(datetime.fromisoformat(c["opens"]))
        self.assertEqual(self.s.dashboard(CLOCK)["history"][0]["status"],"demo_full")
    def test_membership(self):
        c=self.item("Core & Sculpt");self.s.follow(c["id"]);self.unpause()
        self.s.tick(datetime.fromisoformat(c["opens"]))
        self.assertEqual(self.s.dashboard(CLOCK)["history"][0]["status"],"demo_blocked")
    def test_holiday(self):
        c=self.item("Pilates");self.s.follow(c["id"])
        d=datetime.fromisoformat(c["start"]).astimezone(TZ).date().isoformat()
        self.s.set_settings(False,d,d)
        self.assertEqual(self.s.tick(CLOCK),0)
    def test_disabled_rule(self):
        c=self.item("Pilates");self.s.follow(c["id"]);self.unpause()
        self.s.toggle_rule(self.s.dashboard(CLOCK)["rules"][0]["id"],False)
        self.assertEqual(self.s.tick(CLOCK),0)
    def test_public_never_simulated_or_confirmed(self):
        c=parse_row(ROW);self.s.import_classes([c],"perfectmind",CLOCK);self.s.follow(c["id"]);self.unpause()
        self.assertEqual(self.s.tick(CLOCK),1)
        self.assertEqual(self.s.dashboard(CLOCK)["history"][0]["status"],"manual_ready")
    def test_stale_public(self):
        c=parse_row(ROW);self.s.import_classes([c],"perfectmind",CLOCK-timedelta(hours=25));self.s.follow(c["id"]);self.unpause()
        self.assertEqual(self.s.tick(CLOCK),0)
    def test_expired_class(self):
        c=self.item("Pilates");self.s.follow(c["id"]);self.unpause()
        self.assertEqual(self.s.tick(datetime.fromisoformat(c["start"])),0)

class APITests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.client=TestClient(create_app(Path(self.tmp.name)/"a.db",discovery=lambda:[parse_row(ROW)],background=False))
        self.h={"X-NextFit-Request":"dashboard"}
    def tearDown(self): self.client.close();self.tmp.cleanup()
    def test_index_and_static(self):
        self.assertEqual(self.client.get("/").status_code,200)
        self.assertEqual(self.client.get("/static/app.js").status_code,200)
    def test_untrusted_host(self): self.assertEqual(self.client.get("/",headers={"Host":"untrusted.example"}).status_code,400)
    def test_mutation_header(self): self.assertEqual(self.client.post("/api/demo").status_code,403)
    def test_demo_api(self):
        self.assertEqual(self.client.post("/api/demo",headers=self.h).json()["count"],15)
        d=self.client.get("/api/dashboard").json()
        self.assertFalse(d["live_booking"])
        self.assertEqual(len(d["classes"]),15)
        self.assertEqual(self.client.post("/api/follow/"+d["classes"][0]["id"],headers=self.h).status_code,200)
        self.assertEqual(len(self.client.get("/api/dashboard").json()["rules"]),1)
    def test_import_and_rate_limit(self):
        self.assertEqual(self.client.post("/api/discover",headers=self.h).status_code,200)
        self.assertIn("Imported 1",self.client.get("/api/dashboard").json()["settings"]["sync_status"])
        self.assertEqual(self.client.post("/api/discover",headers=self.h).status_code,429)
    def test_invalid_holidays(self):
        self.assertEqual(self.client.put("/api/settings",headers=self.h,json={"paused":False,"holiday_from":"2026-12-21"}).status_code,422)
if __name__=="__main__":unittest.main()
