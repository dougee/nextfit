"""Regressions for the public Closed state observed 2026-12-20."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from fastapi.testclient import TestClient
from nextfit.calendar import parse_row, parse_rows, DiscoveryError
from nextfit.app import create_app
from nextfit.store import Store
from test_nextfit import ROW, CLOCK

CLOSED = {**ROW, "action": "Closed", "spots": ""}
SPIN_CLOSED = {**CLOSED, "name":"Group Spin", "course":"#102323",
              "location":"Albion Community Centre - Multi-Use Room #1 - Albion Community Centre",
              "time":"08:15 am - 09:00 am",
              "onclick":CLOSED["onclick"].replace("5234ef27-563a-1b69-64c3-35418679e723","e526f2f9-76af-6b76-aba9-e8b783832aa9")}
NEXT_WEEK = {**ROW, "day":"Sun, Dec 27th, 2026", "onclick":ROW["onclick"].replace("20261220","20261227")}

class DiscoveryTests(unittest.TestCase):
    def test_closed_card(self):
        item = parse_row(CLOSED)
        self.assertEqual(item["action"],"Closed")
        self.assertEqual(item["availability"],"Closed")
        self.assertIsNone(item["demo_cents"])
        self.assertIsNone(item["demo_member"])
    def test_mixed_observed_closed_and_open_states(self):
        result = parse_rows([CLOSED,SPIN_CLOSED,NEXT_WEEK])
        self.assertEqual(len(result.items),3)
        self.assertEqual(result.warning,"")
        self.assertEqual(result.rows_read,3)
    def test_bad_card_does_not_block_other_classes(self):
        result = parse_rows([CLOSED,{**NEXT_WEEK,"action":"NEW_STATE"}])
        self.assertEqual(len(result.items),1)
        self.assertIn("Skipped 1 of 2",result.warning)
        self.assertIn("Unrecognized registration state",result.warning)
    def test_bad_time_diagnostic_is_sanitized(self):
        secret="unexpected-raw-value"
        result=parse_rows([CLOSED,{**NEXT_WEEK,"time":secret}])
        self.assertIn("Unrecognized class time",result.warning)
        self.assertNotIn(secret,result.warning)
    def test_missing_field(self):
        result=parse_rows([CLOSED,{}])
        self.assertEqual(result.skipped,{"Missing class fields":1})
    def test_invalid_snapshot_rejected(self):
        with self.assertRaisesRegex(DiscoveryError,"No valid public classes.*Unrecognized registration state"):
            parse_rows([{**ROW,"action":"UNKNOWN"}])
    def test_duplicate_identical_cards_collapse(self):
        result=parse_rows([CLOSED,CLOSED])
        self.assertEqual(len(result.items),1)
        self.assertEqual(result.warning,"")
    def test_conflicting_cards_excluded(self):
        result=parse_rows([CLOSED,CLOSED,{**CLOSED,"action":"Register"},NEXT_WEEK])
        self.assertEqual(len(result.items),1)
        self.assertEqual(result.items[0]["id"],parse_row(NEXT_WEEK)["id"])
        self.assertEqual(result.skipped,{"Conflicting occurrence ID":3})
    def test_all_conflicting_snapshot_rejected(self):
        with self.assertRaisesRegex(DiscoveryError,"Conflicting occurrence ID"):
            parse_rows([CLOSED,ROW])
    def test_wrong_origin_excluded(self):
        result=parse_rows([CLOSED,{**NEXT_WEEK,"onclick":NEXT_WEEK["onclick"].replace("('/","('https://example.test/")}])
        self.assertEqual(result.skipped,{"Unexpected class URL":1})
    def test_closed_not_due(self):
        with TemporaryDirectory() as td:
            s=Store(Path(td)/"test.db")
            c=parse_row(CLOSED)
            s.import_classes([c],"perfectmind",CLOCK)
            s.follow(c["id"])
            s.set_settings(False,None,None)
            self.assertEqual(s.tick(CLOCK),0)
            self.assertEqual(s.dashboard(CLOCK)["history"],[])
    def test_import_warning_visible_and_good_card_stored(self):
        with TemporaryDirectory() as td:
            result=parse_rows([NEXT_WEEK,{}])
            app=create_app(Path(td)/"test.db",discovery=lambda:result,background=False)
            with TestClient(app) as client:
                r=client.post("/api/discover",headers={"X-NextFit-Request":"dashboard"})
                self.assertEqual(r.status_code,200)
                self.assertIn("Imported 1 public occurrences. Skipped 1 of 2",r.json()["settings"]["sync_status"])
                self.assertEqual(len(app.state.store.dashboard(CLOCK)["classes"]),1)
    def test_invalid_snapshot_preserves_previous_occurrences(self):
        with TemporaryDirectory() as td:
            def invalid():
                return parse_rows([{}])
            app=create_app(Path(td)/"test.db",discovery=invalid,background=False)
            before=app.state.store.import_classes([parse_row(NEXT_WEEK)],"perfectmind",CLOCK)
            self.assertEqual(before,1)
            with TestClient(app) as client:
                response=client.post("/api/discover",headers={"X-NextFit-Request":"dashboard"})
                self.assertIn("No valid public classes",response.json()["settings"]["sync_status"])
                self.assertIn("Missing class fields",response.json()["settings"]["sync_status"])
                self.assertEqual(len(app.state.store.dashboard(CLOCK)["classes"]),1)

if __name__=="__main__":
    unittest.main()
