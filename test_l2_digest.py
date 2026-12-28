import json
import os
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock
from collections import Counter
import search_jobs_v3 as app
from l2_digest import qualify, canonical_identity, prepare, deliver, format_digest
from job_seen_ledger import persist_state, read_state

NOW=datetime(2026,12,28,5,tzinfo=timezone.utc)
def row(**kw):
    return dict({"id":"in-fixture1","title":"L2 Wintel Windows Server Administrator","company":"Example Ltd",
        "job_url":"https://in.indeed.com/viewjob?jk=fixture1&utm_source=search",
        "date_posted":"2026-12-27","description":"Windows Server, Active Directory, PowerShell, DNS, day shift.",
        "location":"Navi Mumbai, Maharashtra, India","currency":"INR","max_amount":1200000,"interval":"yearly"},**kw)
# dict(**kw) duplicate keys handled by dict(mapping,**kw)
class FilterTests(unittest.TestCase):
    def ok(self, **kw):
        x,reason=qualify(row(**kw),"indeed",NOW)
        self.assertIsNotNone(x,reason)
        return x
    def no(self, **kw):
        x,reason=qualify(row(**kw),"indeed",NOW)
        self.assertIsNone(x,reason)
        self.assertTrue(reason)
    def test_day_shift_local(self):
        self.assertEqual(self.ok()["shift"],"day shift")
    def test_unknown_shift_flag(self):
        self.assertIn("not stated",self.ok(description="Windows Server and DNS")["shift"])
    def test_remote_india(self):
        self.assertIn("remote",self.ok(location="India",is_remote=True)["work_mode"])
    def test_us_remote(self):
        self.no(location="United States",is_remote=True)
    def test_wrong_actual_location(self):
        self.no(location="Jamnagar, Gujarat")
        self.no(description="Windows Server and VMware. Work location: Jamnagar.")
    def test_l3(self):
        self.no(title="Windows Server L3 Engineer")
        self.no(description="Windows Server. L2/L3 support.")
    def test_lead_architect(self):
        self.no(title="Wintel Team Lead")
        self.no(title="Windows Infrastructure Architect")
    def test_gpu_vcf(self):
        self.no(title="VMware VCF Engineer")
        self.no(description="Windows Server and GPU cluster support")
    def test_night(self):
        self.no(description="Windows Server, 24x7 rotational shifts")
    def test_expired(self):
        self.no(date_posted="2026-12-15")
        self.no(date_posted="")
        self.no(description="Windows Server. No longer accepting applications.")
    def test_low_salary(self):
        self.no(max_amount=35000,interval="monthly")
        self.no(description="Windows Server. ₹20,000 to ₹35,000 per month")
    def test_canonical(self):
        a=self.ok()
        b=self.ok(job_url="https://www.indeed.com/viewjob?jk=fixture1&from=serp")
        self.assertEqual((a["source"],a["job_id"]),(b["source"],b["job_id"]))
    def test_applied(self):
        self.assertIsNone(canonical_identity({"job_url":"https://www.linkedin.com/jobs/view/4503882736/"},"linkedin"))
        self.assertIsNone(canonical_identity({"job_url":"https://www.naukri.com/job-listings-wintel-231226021372"},"google"))
    def test_unsafe_url(self):
        self.no(job_url="javascript:alert(1)")
    def test_search_query_is_not_location(self):
        config=app.Config(); config.config["filtering"]["strict_l2"]=True
        # Unlike a mocked classifier, exercise real production extraction entry point.
        r=row(location="",date_posted=datetime.now(timezone.utc).date().isoformat())
        self.assertEqual(app.process_jobspy_results([r],"indeed","Mumbai",config),[])

class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.cwd=Path.cwd()
        self.root=Path(self.tmp.name)
        os.chdir(self.root)
        Path("digest_state").mkdir()
        self.state=Path("digest_state/seen.json")
        persist_state(self.state,{"version":1,"initialized":False,"jobs":{}})
        self.fake=MagicMock()
        self.smtp=self.fake.return_value.__enter__.return_value
        self.smtp.send_message.return_value={}
        self.env=patch.dict(os.environ,{"EMAIL_USER":"sender@example.com","EMAIL_PASS":"fixture","EMAIL_TO":"owner@example.com"},clear=True)
        self.env.start()
    def tearDown(self):
        self.env.stop();os.chdir(self.cwd);self.tmp.cleanup()
    def test_two_clean_runners_and_real_cli_entry(self):
        # Simulate only the external search transport and SMTP.
        day=datetime.now(timezone.utc).date().isoformat()
        first=app.process_jobspy_results([row(date_posted=day)],"indeed","Mumbai",self.strict_config())
        second=app.process_jobspy_results([row(date_posted=day),row(date_posted=day,job_url="https://in.indeed.com/viewjob?jk=fixture2")],"indeed","Mumbai",self.strict_config())
        with patch.object(app,"run_jobspy_parallel",return_value=first),patch.object(app,"get_supabase_client",return_value=None),patch("sys.argv",["search_jobs_v3.py","--durable-prepare"]):
            self.assertEqual(app.main(),0)
        report=json.loads(Path("job_data/digest_report.json").read_text())
        self.assertTrue(report["baseline"]);self.assertEqual(report["new_count"],0)
        # send via same module entry but replace only SMTP adapter.
        with patch("l2_digest.deliver",side_effect=lambda:deliver(smtp_factory=self.fake)),patch("sys.argv",["search_jobs_v3.py","--durable-send"]):
            self.assertEqual(app.main(),0)
        self.assertIn("Baseline",self.smtp.send_message.call_args[0][0]["Subject"])
        self.assertNotIn("pending",read_state(self.state))
        # Only committed history crosses runner boundary.
        import shutil
        shutil.rmtree("job_data")
        with patch.object(app,"run_jobspy_parallel",return_value=second),patch.object(app,"get_supabase_client",return_value=None),patch("sys.argv",["search_jobs_v3.py","--durable-prepare"]):
            self.assertEqual(app.main(),0)
        report=json.loads(Path("job_data/digest_report.json").read_text())
        self.assertFalse(report["baseline"]);self.assertEqual(report["new_count"],1)
        self.assertEqual([r["job_id"] for r in report["items"]],["fixture2"])
        self.assertNotIn("Example Ltd", self.state.read_text())
        self.assertIn("IST",format_digest(report))
    def strict_config(self):
        c=app.Config();c.config["filtering"]["strict_l2"]=True
        return c
    def test_failed_delivery_blocks_duplicate(self):
        item=qualify(row(),"indeed",NOW)[0]
        prepare([item],NOW)
        self.smtp.send_message.side_effect=OSError("network error")
        with self.assertRaises(OSError): deliver(smtp_factory=self.fake)
        self.assertIn("pending",read_state(self.state))
        with self.assertRaises(RuntimeError): prepare([item],NOW)
    def test_tampered_report_blocks(self):
        item=qualify(row(),"indeed",NOW)[0]
        prepare([item],NOW)
        Path("job_data/digest_report.json").write_text("{}")
        with self.assertRaises(RuntimeError): deliver(smtp_factory=self.fake)
        self.fake.assert_not_called()
    def test_empty_baseline(self):
        prepare([],NOW)
        deliver(smtp_factory=self.fake)
        self.assertFalse(read_state(self.state)["initialized"])

if __name__=="__main__": unittest.main()
