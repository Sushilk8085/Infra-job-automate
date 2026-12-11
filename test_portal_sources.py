import io
import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from unittest.mock import patch

import portal_sources as p
import search_jobs_v3 as app


TEST_ATS_URL = "https://job-boards.greenhouse.io/acme/jobs/12345"


def india_job(**changes):
    return {"title": "Windows System Administrator L2", "company": "Acme",
            "location": "Mumbai, India", "url": TEST_ATS_URL,
            "posted": datetime.now(timezone.utc).date().isoformat(),
            "posted_kind": "first_published", **changes}


def india_feed(rows, **changes):
    return json.dumps({"list": "india-gcc", "licence": "CC-BY-4.0",
                       "built": datetime.now(timezone.utc).isoformat(),
                       "jobs": rows, **changes}).encode()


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
        with patch.object(p, "read_public", side_effect=[nomads, rss, india_feed([])]):
            rows = list(p.collect_feeds(logging.getLogger(__name__)))
        self.assertEqual([row[0] for row in rows], ["workingnomads", "weworkremotely"])
        self.assertEqual(rows[1][1]["title"], "Windows Server Administrator")
        self.assertGreater(p.l2_keyword_coverage("Wintel Engineer", "AD, VMware, PowerShell, ServiceNow"), 50)

    def test_jobalfred_india_filters_and_links(self):
        remote = india_job(title="Wintel Engineer", location="Remote - India",
                           url="https://jobs.lever.co/acme/a150ad69-9e8c-4e45-8a65-2767bbcd4500?utm_source=test")
        rows = list(p.jobalfred_rows(india_feed([
            india_job(url="https://boards.greenhouse.io/acme/jobs/12345?gh_src=email"),
            remote, india_job(title="Windows Software Engineer"),
            india_job(title="Windows Server L2/L3"),
            india_job(location="Bengaluru, India"), india_job(location="Remote - APAC"),
            india_job(location="Remote - India not eligible"),
            india_job(url="https://jobalfred.com/go/?job=12345"),
            india_job(url="https://job-boards.greenhouse.io.unknown.test/acme/jobs/12345"),
            india_job(posted="2026-01-01"), india_job(posted="invalid"), india_job(posted_kind="updated"),
        ])))
        self.assertEqual([r["title"] for r in rows], ["Windows System Administrator L2", "Wintel Engineer"])
        self.assertEqual(rows[0]["job_url"], TEST_ATS_URL)
        self.assertEqual(rows[1]["job_url"], remote["url"].split("?")[0])
        self.assertFalse(rows[0]["description"])
        with self.assertRaises(ValueError):
            list(p.jobalfred_rows(india_feed([], built=(datetime.now(timezone.utc) - timedelta(days=4)).isoformat())))
        with self.assertRaises(ValueError):
            list(p.jobalfred_rows(india_feed([], licence="unknown")))

    def test_naukri_card_is_manual_and_deduplicated(self):
        def card(title, company, where, opaque="fixture-only?uid=redacted"):
            return (f'<table><tr><td><a href="https://www.naukri.com/jd/{opaque}">'
                    f'{title}</a></td></tr><tr><td>{company}</td></tr>'
                    f'<tr><td class="cart_subheading">{where}</td></tr></table>')
        title = "Windows Management - System Administrator"
        good = card(title, "Example Systems", "Mumbai, Hyderabad")
        same = card(title, "Example Systems", "Mumbai, Hyderabad", "different-token?uid=redacted")
        html = (good + same + card("Wintel L3", "Excluded", "Mumbai")
                + card("Wintel L2", "Outside target", "Pune")
                + card("Wintel L2", "Unknown eligibility", "Remote")
                + card("Wintel L2", "Missing location", ""))
        message = EmailMessage()
        message["From"] = "Naukri <naukrialerts@naukri.com>"
        message["Subject"] = "Example, Urgently hiring for Windows System Administrator"
        message.set_content(html, subtype="html")
        jobs = list(p.alert_jobs(message))
        self.assertEqual(len(jobs), 1)
        source, row, location = jobs[0]
        self.assertEqual((source, row["title"], row["company"], row["job_url"]),
                         ("naukri", title, "Example Systems", ""))
        self.assertIn("Verify manually on Naukri", location)
        self.assertNotIn("date_posted", row)
        self.assertNotIn("redacted", repr(row))
        message.replace_header("Subject", "Check out jobs applied by other Windows Server Administrator")
        self.assertEqual(list(p.alert_jobs(message))[0][1]["id"], row["id"])
        for subject in ("Your verification code", "You applied to a role", "Interview invitation"):
            message.replace_header("Subject", subject)
            self.assertEqual(list(p.alert_jobs(message)), [])
        message.replace_header("Subject", "Urgently hiring for Windows Administrator")
        message.replace_header("From", "Recruiter <someone@naukri.com>")
        self.assertEqual(list(p.alert_jobs(message)), [])

    def test_naukri_manual_lead_in_digest_without_apply_url(self):
        message = EmailMessage()
        message["From"] = "naukrialerts@jobs.naukri.com"
        message["Subject"] = "Check out jobs applied by other Windows Server Administrator"
        message.set_content(
            '<a href="https://www.naukri.com/jd/fixture?token=private">Windows Server Administrator L2</a>'
            '<td>Example Systems</td><td class="cart_subheading">Navi Mumbai</td>', subtype="html")
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                with open("config.yaml", "w") as f:
                    f.write("portal_sources:\n  l2_wintel_only: true\n")
                with patch.object(app, "get_supabase_client", return_value=None), \
                     patch.object(app, "collect_feeds", return_value=[]), \
                     patch.object(app, "collect_alerts", side_effect=lambda *_: p.alert_jobs(message)), \
                     patch.object(app, "run_jobspy_parallel", side_effect=AssertionError("JobSpy called")), \
                     patch.object(app.sys, "argv", ["search_jobs_v3.py","--config","config.yaml","--portal-only",
                                                    "--no-email","--no-claude","--export-json","result.json"]):
                    for expected in (1, 0):
                        self.assertEqual(app.main(), 0)
                        with open("result.json") as f:
                            jobs = json.load(f)["new_jobs"]
                        self.assertEqual(len(jobs), expected)
                        if jobs:
                            self.assertEqual(jobs[0]["link"], "")
                            self.assertIn("Verify manually on Naukri", jobs[0]["location_query"])
                            self.assertNotIn("token=private", repr(jobs))
            finally:
                os.chdir(previous)

    def test_two_identical_cli_passes_no_mail(self):
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                with open("config.yaml", "w") as f:
                    f.write("portal_sources:\n  l2_wintel_only: true\n")
                with patch.object(app, "get_supabase_client", return_value=None), \
                     patch.object(p, "read_public", side_effect=lambda url: {p.WN_URL:b"[]", p.WWR_URL:b"<rss/>", p.JOBALFRED_URL:india_feed([india_job()])}[url]), \
                     patch.object(app, "collect_alerts", return_value=[]), \
                     patch.object(app, "run_jobspy_parallel", side_effect=AssertionError("JobSpy called")), \
                     patch.object(app.sys, "argv", ["search_jobs_v3.py","--config","config.yaml","--portal-only","--no-email","--no-claude","--export-json","result.json"]):
                    self.assertEqual(app.main(), 0)
                    with open("result.json") as f:
                        jobs = json.load(f)["new_jobs"]
                        self.assertEqual(len(jobs), 1)
                        self.assertEqual(jobs[0]["source"], f"Portal-{p.JOBALFRED_SOURCE}")
                    self.assertEqual(app.main(), 0)
                    with open("result.json") as f:
                        self.assertEqual(json.load(f)["new_jobs"], [])
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
