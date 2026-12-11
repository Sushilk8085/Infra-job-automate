import io
import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timezone
from email.message import EmailMessage
from unittest.mock import patch

import portal_sources as p
import search_jobs_v3 as app


class Sources(unittest.TestCase):
    def test_remote_and_level_gates(self):
        for title in ("Windows Server L1+", "Wintel Lead", "Windows Server L2/L3",
                      "Infrastructure Manager", "DevOps Engineer"):
            self.assertFalse(p.suitable(title, "Windows Server Active Directory", "Mumbai"))
        self.assertTrue(p.suitable("Active Directory L2", "", "Mumbai"))
        self.assertTrue(p.suitable("Wintel Administrator", "", "Worldwide", public_remote=True))
        self.assertFalse(p.suitable("Wintel Engineer", "", "APAC", public_remote=True))
        self.assertFalse(p.suitable("Wintel Engineer", "India not eligible", "Worldwide", public_remote=True))
        self.assertFalse(p.suitable("Wintel Engineer", "night shift", "Mumbai"))
        self.assertFalse(p.suitable("Wintel L2", "Provide L2/L3 support", "Mumbai"))
        self.assertTrue(p.suitable("Wintel L2", "Escalate to L3", "Mumbai"))
        self.assertFalse(p.suitable("Wintel Engineer", "must join within 30 days", "Mumbai"))

    def test_portal_url_and_email(self):
        url = "https://www.hirist.com/j/example-123?token=remove#section"
        self.assertEqual(p.clean_link(url, "hirist"), "https://www.hirist.com/j/example-123")
        self.assertFalse(p.clean_link("https://www.hirist.com.evil.test/j/example"))
        self.assertFalse(p.clean_link("https://www.hirist.com/login?next=/j/example"))
        for source, sender, link in (
            ("hirist", "info@hirist.com", url),
            ("foundit", "alert@foundit.in", "https://www.foundit.in/job/windows-server-123"),
            ("naukri", "alert@naukri.com", "https://www.naukri.com/job-listings-windows-server-123"),
            ("wellfound", "alerts@wellfound.com", "https://wellfound.com/jobs/123-wintel"),
            ("indeed", "alerts@indeed.com", "https://in.indeed.com/viewjob?jk=abc123&token=sensitive"),
            ("linkedin", "alerts@linkedin.com", "https://www.linkedin.com/jobs/view/1234567890/"),
        ):
            msg = EmailMessage()
            msg["From"], msg["Subject"] = sender, "New jobs for you"
            msg.set_content(f'<a href="{link}">Windows Server Administrator L2</a>', subtype="html")
            jobs = list(p.alert_jobs(msg))
            self.assertEqual([j[0] for j in jobs], [source])
            self.assertNotIn("token", jobs[0][1]["job_url"])
            self.assertNotIn("date_posted", jobs[0][1])
            msg.replace_header("Subject", "Job alert with verification code")
            self.assertEqual(list(p.alert_jobs(msg)), [])

    def test_feeds(self):
        nomads = json.dumps([{"url":"https://www.workingnomads.com/job/go/123/", "title":"Wintel Engineer",
                              "location":"India", "company_name":"Example", "description":"<p>AD and Windows Server</p>"}]).encode()
        rss = b"""<rss xmlns:wwr="https://weworkremotely.com"><channel><item>
          <title>Example: Windows Server Administrator</title><wwr:company>Example</wwr:company><region>Worldwide</region>
          <link>https://weworkremotely.com/remote-jobs/example-windows</link><pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate>
          <description><![CDATA[Windows Server and VMware]]></description>
        </item></channel></rss>"""
        with patch.object(p, "read_public", side_effect=[nomads, rss]):
            rows = list(p.collect_feeds(logging.getLogger(__name__)))
        self.assertEqual([row[0] for row in rows], ["workingnomads", "weworkremotely"])
        self.assertEqual(rows[1][1]["title"], "Windows Server Administrator")
        self.assertGreater(p.l2_keyword_coverage("Wintel Engineer", "AD, VMware, PowerShell, ServiceNow"), 50)

    def test_two_identical_cli_passes_no_mail(self):
        row = {"title":"Windows Server Administrator L2", "company":"Example",
               "job_url":"https://weworkremotely.com/remote-jobs/example-windows",
               "description":"Windows Server, Active Directory, VMware and PowerShell", "location":"India",
               "date_posted": datetime.now(timezone.utc).isoformat()}
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                with patch.object(app, "get_supabase_client", return_value=None), \
                     patch.object(app, "collect_feeds", return_value=[("weworkremotely",row,"Remote — India")]), \
                     patch.object(app, "collect_alerts", return_value=[]), \
                     patch.object(app, "run_jobspy_parallel", side_effect=AssertionError("JobSpy called")), \
                     patch.object(app.sys, "argv", ["search_jobs_v3.py","--portal-only","--no-email","--no-claude","--export-json","result.json"]):
                    self.assertEqual(app.main(), 0)
                    with open("result.json") as f:
                        self.assertEqual(len(json.load(f)["new_jobs"]), 1)
                    self.assertEqual(app.main(), 0)
                    with open("result.json") as f:
                        self.assertEqual(json.load(f)["new_jobs"], [])
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
