# L2 Windows / Wintel job sources

The daily GitHub workflow targets Windows Server Administrator L2, Wintel Engineer L2, Active Directory L2 and Windows Infrastructure Support. It looks for Mumbai/Navi Mumbai and India-eligible remote roles; it does not apply, message recruiters or log in to a job portal.

| Portal | How this draft gets jobs |
| --- | --- |
| Indeed and LinkedIn | The existing JobSpy search route, plus supported alert emails if optionally configured. Access and results can vary. |
| Google Jobs | Existing discovery route; verify employers and do not treat aggregator links as original postings. |
| Working Nomads | Public [JSON feed](https://www.workingnomads.com/api/exposed_jobs/). |
| We Work Remotely | Official [DevOps/Sysadmin RSS feed](https://weworkremotely.com/remote-job-rss-feed). |
| Naukri, foundit and hirist | Optional alert inbox, only messages from recognised portal domains with a direct public job URL. |
| Wellfound | Same optional alert intake once sign-in is verified and a [saved search alert](https://help.wellfound.com/article/782-saved-searches) is turned on; this draft does not finish account verification. |

Public remote feeds require explicit India or worldwide eligibility on the feed/posting. APAC alone is not sufficient. Jobs with unverified locations coming from email are marked for review, not presented as eligible. The filter screens out explicit L1/L3, lead and unrelated role titles, plus clear night/rotation and short-notice conflicts. Missing shift, exact site, salary or notice terms still require checking. Keyword coverage is not an ATS or hiring score. Storage continues to deduplicate by source and job ID, with canonical-posting-link deduplication for imports within the same run; cross-board duplicates with distinct links can still occur.

## Optional email intake

1. Set job alerts on the relevant boards. Use a **separate Gmail mailbox used only for job alerts**, with alerts delivered directly there or using a forwarding setup that preserves the board's From address. Do not reuse a primary Gmail inbox or the SMTP report credentials.
2. Add the dedicated mailbox address and its Gmail app password as **GitHub Actions secrets** named `PORTAL_ALERTS_EMAIL` and `PORTAL_ALERTS_APP_PASSWORD`. Do not paste either credential into a file or PR.
3. Alert reading uses IMAP read-only and only parses recently delivered job-alert messages. It does not read attachments or follow personalized/tracking links, and it does not store messages, account tokens or email bodies. A board that only sends redirect links or non-matching alerts may return no jobs. Alerts missing a usable public posting title/link are skipped.
4. Without both secrets, public feeds and the existing JobSpy routes still work; alert-only sources are not live. Do not infer delivery from account/profile completion alone.

Scheduled reporting still requires existing Supabase secrets, the current `jobs` schema, and the existing email-delivery configuration. Storage failure aborts before mail. Review these prerequisites before merging or dispatching a production run.

## No-email local check

Run in scratch with the production database and mailbox variables unset; this mode can still write to a **local** SQLite database.

```bash
python -m unittest -v test_portal_sources.py
python search_jobs_v3.py --portal-only --no-email --no-claude --export-json portal-results.json
```

Integration tests use fixture feeds and mail plus an isolated local database: a repeated run must not report the same imported job as new. This does not validate live Supabase, mailbox provisioning or platform-specific alert templates.
