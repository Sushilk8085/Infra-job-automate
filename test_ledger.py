from __future__ import annotations
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from job_seen_ledger import update_history, persist_state, read_state, job_key

A = {"source":"indeed","job_id":"66ee3bf8745bfdd7","title":"SVN fixture"}
B = {"source":"indeed","job_id":"b4cd311d0c1b2bf8","title":"Lenovo fixture"}
C = {"source":"indeed","job_id":"new-third-fixture","title":"L2 fixture"}
DAY1 = datetime(2026,12,26,10,30,tzinfo=timezone.utc)
DAY2 = datetime(2026,12,27,10,40,tzinfo=timezone.utc)

class TestLedger(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        p = Path(self.directory.name)
        self.runner1 = p / "runner1"; self.runner1.mkdir()
        self.runner2 = p / "runner2"; self.runner2.mkdir()
        self.state1 = self.runner1 / "seen.json"
        self.state2 = self.runner2 / "seen.json"
        persist_state(self.state1, {"version":1,"initialized":False,"jobs":{}})
    def tearDown(self):
        self.directory.cleanup()
    def test_clean_runner_restart(self):
        new, current, state, initial = update_history(self.state1,[A,B],DAY1)
        self.assertTrue(initial)
        self.assertEqual([],new)
        self.assertEqual(2,len(current))
        persist_state(self.state1,state)
        # Only the narrow persisted state crosses clean runner boundary.
        shutil.copy2(self.state1,self.state2)
        new, current, state, initial = update_history(self.state2,[A,B,C,C],DAY2)
        self.assertFalse(initial)
        self.assertEqual([C["job_id"]],[r["job_id"] for r in new])
        self.assertEqual(3,len(current))
        self.assertEqual(DAY1.isoformat(),current[0]["first_seen"])
        self.assertEqual(DAY2.isoformat(),current[0]["last_seen"])
        persist_state(self.state2,state)
        self.assertNotIn("SVN fixture", self.state2.read_text())
    def test_missing_blocks(self):
        with self.assertRaises(FileNotFoundError):
            update_history(self.state2,[A],DAY2)
    def test_corrupt_blocks(self):
        self.state1.write_text("not json")
        with self.assertRaises(ValueError):
            update_history(self.state1,[A],DAY1)
    def test_empty_baseline_not_activated(self):
        new, current, state, initial = update_history(self.state1,[],DAY1)
        self.assertFalse(state["initialized"])
        self.assertTrue(initial)
    def test_invalid_stable_id_blocks(self):
        with self.assertRaises(ValueError):
            update_history(self.state1,[{"source":"indeed","title":"unknown"}],DAY1)
    def test_source_is_part_of_identity(self):
        self.assertNotEqual(job_key(A),job_key({**A,"source":"linkedin"}))
    def test_empty_initialized_state_blocks(self):
        self.state1.write_text(json.dumps({"version":1,"initialized":True,"jobs":{}}))
        with self.assertRaises(ValueError):
            update_history(self.state1,[A],DAY1)
    def test_unknown_version_blocks(self):
        self.state1.write_text(json.dumps({"version":2,"initialized":True,"jobs":{}}))
        with self.assertRaises(ValueError):
            update_history(self.state1,[A],DAY1)

if __name__ == "__main__":
    unittest.main()
