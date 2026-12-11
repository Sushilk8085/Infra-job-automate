import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from email.message import EmailMessage
from unittest.mock import patch

import portal_sources as portals
import search_jobs_v3 as app
from github_digest_state import STATE_REF


def run_git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=True, text=True).stdout


def fixture_alert():
    msg = EmailMessage()
    msg["From"] = "naukrialerts@naukri.com"
    msg["Subject"] = "Urgently hiring for Wintel Administrator"
    msg.set_content(
        '<a href="https://www.naukri.com/jd/sample?uid=test-token">Wintel Administrator L2</a>'
        '<td>Example IT</td><td class="cart_subheading">Navi Mumbai</td>',
        subtype="html",
    )
    return list(portals.alert_jobs(msg))


class GitHubHistory(unittest.TestCase):
    def test_fresh_runners_preserve_naukri_history(self):
        original = Path.cwd()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            origin = root / "repo.git"
            run_git("init", "--bare", str(origin))
            for index, count in enumerate((1, 0)):
                # Both runs start without job_data and read from a real Git remote.
                work = root / f"runner-{index}"
                work.mkdir()
                run_git("init", cwd=work)
                run_git("remote", "add", "origin", str(origin), cwd=work)
                try:
                    os.chdir(work)
                    self.assertFalse(Path("job_data").exists())
                    Path("config.yaml").write_text("portal_sources:\n  l2_wintel_only: true\n")
                    with patch.object(app, "collect_feeds", return_value=[]), \
                         patch.object(app, "collect_alerts", return_value=fixture_alert()), \
                         patch.object(app, "get_supabase_client", side_effect=AssertionError("Supabase called")), \
                         patch.object(app, "validate_environment", side_effect=AssertionError("SMTP used")), \
                         patch.object(app.sys, "argv", ["search_jobs_v3.py", "--config", "config.yaml", "--portal-only",
                                                        "--github-state", "--no-email", "--no-claude", "--export-json", "out.json"]):
                        self.assertEqual(app.main(), 0)
                    result = json.loads(Path("out.json").read_text())
                    self.assertEqual(len(result["new_jobs"]), count)
                    self.assertEqual(len(result["recent_jobs"]), 1)
                    self.assertNotIn("test-token", repr(result))
                    self.assertTrue(all(not job["link"] for job in result["recent_jobs"]))
                finally:
                    os.chdir(original)
            self.assertEqual(run_git("ls-tree", "--name-only", STATE_REF, cwd=origin).strip(), "digest.sqlite3")

    def test_state_write_failure_stops_email(self):
        original = Path.cwd()
        with tempfile.TemporaryDirectory() as temp:
            try:
                os.chdir(temp)
                with patch.object(app, "collect_feeds", return_value=[]), \
                     patch.object(app, "collect_alerts", return_value=fixture_alert()), \
                     patch.object(app, "validate_environment", return_value=True), \
                     patch.object(app, "HAS_EMAIL_REPORT_V3", False), \
                     patch.object(app, "_fallback_send_email") as email, \
                     patch.object(app.GitHubDigestState, "restore", return_value=False), \
                     patch.object(app.GitHubDigestState, "publish", side_effect=RuntimeError("Git push rejected")), \
                     patch.object(app.sys, "argv", ["search_jobs_v3.py", "--portal-only", "--github-state", "--no-claude"]):
                    with self.assertRaisesRegex(RuntimeError, "Git push rejected"):
                        app.main()
                    email.assert_not_called()
            finally:
                os.chdir(original)

    def test_mailbox_check_does_not_claim_success_with_no_secrets(self):
        with patch.dict(os.environ, {"PORTAL_ALERTS_EMAIL": "", "PORTAL_ALERTS_APP_PASSWORD": ""}):
            with self.assertRaisesRegex(RuntimeError, "secrets are missing"):
                list(portals.collect_alerts(app.logging.getLogger(), strict=True))


if __name__ == "__main__":
    unittest.main()
