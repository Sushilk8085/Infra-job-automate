# L2 Windows / Wintel job sources

The daily GitHub workflow targets Windows Server Administrator L2, Wintel Engineer L2, Active Directory L2 and Windows Infrastructure Support. It looks for Mumbai/Navi Mumbai and India-eligible remote roles; it does not apply, message recruiters or log in to a job portal.

| Portal | How this draft gets jobs |
| --- | --- |
| Indeed and LinkedIn | The existing JobSpy search route, plus supported alert emails if optionally configured. Access and results can vary. |
| Google Jobs | Existing discovery route; verify employers and do not treat aggregator links as original postings. |
| Working Nomads | Public [JSON feed](https://www.workingnomads.com/api/exposed_jobs/). |
| We Work Remotely | Official [DevOps/Sysadmin RSS feed](https://weworkremotely.com/remote-job-rss-feed). |
| Naukri | Dedicated alert inbox; direct postings or a clearly marked manual-review lead when the email has only an opaque link. |
| foundit and hirist | Optional alert inbox, with recognised direct public job URLs. |
| Wellfound | Same optional alert intake once sign-in is verified and a [saved search alert](https://help.wellfound.com/article/782-saved-searches) is turned on; this draft does not finish account verification. |

Public remote feeds require explicit India or worldwide eligibility on the feed/posting. APAC alone is not sufficient. Jobs with unverified locations coming from email are marked for review, not presented as eligible. The filter screens out explicit L1/L3, lead and unrelated role titles, plus clear night/rotation and short-notice conflicts. Missing shift, exact site, salary or notice terms still require checking. Keyword coverage is not an ATS or hiring score. Storage continues to deduplicate by source and job ID, with canonical-posting-link deduplication for imports within the same run; cross-board duplicates with distinct links can still occur.

## Optional email intake

1. Set job alerts on the relevant boards. Use a **separate Gmail mailbox used only for job alerts**, with alerts delivered directly there or using a forwarding setup that preserves the board's From address. Do not reuse a primary Gmail inbox or the SMTP report credentials.
2. Add the dedicated mailbox address and its Gmail app password as **GitHub Actions secrets** named `PORTAL_ALERTS_EMAIL` and `PORTAL_ALERTS_APP_PASSWORD`. Do not paste either credential into a file or PR.
3. Alert reading uses IMAP read-only and only parses recently delivered job-alert messages. It does not read attachments or follow personalized/tracking links, and it does not store messages, account tokens or email bodies. A board that only sends redirect links or non-matching alerts may return no jobs. Opaque Naukri cards may still be included as manual-review leads without links; opaque links from other portals are skipped.
4. Without both secrets, public feeds and the existing JobSpy routes still work; alert-only sources are not live. Do not infer delivery from account/profile completion alone.

## GitHub-only history and rollout

The private repository's scheduled job restores and saves the SQLite job history
on the dedicated `job-digest-state` branch, using the workflow's own GitHub
token. No Supabase account or secrets are required. The branch contains only a
job database snapshot, not the checkout, email contents, credentials, or logs.
If no state exists yet, the first live run creates it and old listings can be
classified as new once. Subsequent runs restore the snapshot before scraping.
Runs are serialized, pushes never force-overwrite history, and state failure
stops a send. State is saved before SMTP to prevent repeat digests; after an
SMTP failure, previously recorded jobs can remain under Recent rather than New.
Do not make the repository or its state history public.

Before rollout, keep the existing `EMAIL_*` secrets, provision the dedicated
alert inbox, and verify that Naukri alerts arrive in its INBOX with the original
Naukri From address (a manual forward is not equivalent). In GitHub Actions,
choose this branch and run `mailbox-check`: it reads only the alert inbox and
prints the Naukri shortlist count, with no send or state writes. The default
`preview` runs local fixtures on the runner and requires no secrets. Only a
scheduled run on private `main` or explicit `deliver` on private `main`
can write the job state and send the production email.

## No-email local check

Run in scratch with the production database and mailbox variables unset; this mode can still write to a **local** SQLite database.

```bash
python -m unittest -v test_portal_sources.py
python search_jobs_v3.py --portal-only --no-email --no-claude --export-json portal-results.json
```

Integration tests use fixture feeds and mail plus an isolated local database: a repeated run must not report the same imported job as new. The Git state test uses a temporary local Git remote, not the real repository. It does not validate GitHub branch rules, SMTP or live mailbox delivery.

### Additional GitHub source: JobAlfred India

The public [JobAlfred India JSON list by BytArc](https://github.com/BytArc/jobalfred-jobs)
is a supplemental source, not an exhaustive India search. It covers India roles
at global companies using Greenhouse, Lever and Ashby. The adapter reads the
data only: it does not install their code, open autofill links, or sign in.
It passes recent Windows/Wintel/AD titles for Mumbai/Navi Mumbai and nearby
locations or explicitly India-remote roles through the existing filters.
Only recognized ATS job-detail URLs are included, so custom career domains are
not covered. Job descriptions are absent; verify level, shift and notice on
the employer page. An upstream snapshot more than 72 hours old is ignored.

Data credit: [JobAlfred by BytArc](https://github.com/BytArc/jobalfred-jobs),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Adapted by filtering
and normalizing metadata and links. Employers retain rights in their material.

[JobSpy](https://github.com/speedyapply/JobSpy) is already used by this project;
do not add a duplicate wrapper. Other GitHub references such as
[Career Page Job Monitor](https://github.com/udaninn/career-page-job-monitor)
were considered but not installed: they require building and maintaining a
company board list, rather than providing the ready-to-read India feed.

### Naukri alert cards with non-public links

The dedicated mailbox intake also recognizes the observed “Urgently hiring for”
and “Check out jobs applied by other” templates from the two allowlisted Naukri
alert addresses. Cards with a `/jd/` URL are read as **manual review leads**:
title, employer text as shown (it may be truncated) and location only. The URL,
query, tracking token, recipient data and email contents are not copied into
digest rows. No request to the job URL is made, and there is no Apply button.
Look up the title and employer on Naukri or the employer's careers page.
A repeat title/employer/location in the same source is de-duplicated; similarly
named vacancies can collapse until their public links are verified.
A lead is not proof of an open posting, shift, notice acceptance or posting date.
