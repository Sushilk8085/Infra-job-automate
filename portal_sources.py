"""Public job feeds and optional dedicated mailbox intake for L2 Wintel."""
import hashlib
import imaplib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

WN_URL = "https://www.workingnomads.com/api/exposed_jobs/"
JOBALFRED_URL = "https://raw.githubusercontent.com/BytArc/jobalfred-jobs/main/data/india-gcc.json"
JOBALFRED_SOURCE = "JobAlfred (CC BY 4.0)"
WWR_URL = "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss"
DOMAINS = {
    "naukri": ("naukri.com", r"/job-listings-"),
    "foundit": ("foundit.in", r"/(?:job|seeker/job)/"),
    "hirist": ("hirist.com", r"/j/"),
    "hirist-tech": ("hirist.tech", r"/j/"),
    "wellfound": ("wellfound.com", r"/(?:jobs/\d|company/[^/]+/jobs/\d)"),
    "linkedin": ("linkedin.com", r"/jobs/view/"),
    "indeed": ("indeed.com", r"/(?:viewjob|rc/clk)$"),
    "workingnomads": ("workingnomads.com", r"/(?:job/go/\d|jobs/[^/?]+)"),
    "weworkremotely": ("weworkremotely.com", r"/remote-jobs/"),
}
WIN = re.compile(r"\b(?:wintel|windows\s+(?:server|infrastructure|support|management|ad|(?:systems?\s+)?(?:admin\w*|engineer))|active directory)\b", re.I)
VM = re.compile(r"\b(?:vmware|vsphere|esxi|vcenter)\b", re.I)
FAMILY = re.compile(r"\b(?:windows|wintel|active directory|vmware|virtuali[sz]ation|systems?|sysadmin|server|infrastructure|technical support|it support)\b", re.I)
BLOCK = re.compile(r"\b(?:l\s*[13]|level\s*[13]|tier\s*[13]|l2\s*[/&-]\s*3|architect|lead|manager|director|security analyst|bilingual|data cent(?:er|re) (?:ops|operations|technician)|linux admin|devops|sre|network admin|desktop support|storage admin|backup admin)\b", re.I)
LOCAL = re.compile(r"\b(?:navi mumbai|mumbai|panvel|thane)\b", re.I)
REMOTE = re.compile(r"\b(?:remote|work from home|wfh|work from anywhere)\b", re.I)
INDIA = re.compile(r"\b(?:india|worldwide|global(?:ly)?|anywhere(?: in the world)?)\b", re.I)
RESTRICTED = re.compile(r"\b(?:india (?:excluded|not eligible)|(?:no|except) india|(?:u\.?s\.?|united states|canada|europe|uk) only|must (?:be (?:based|located|resid(?:e|ing))|reside) in (?:the )?(?:u\.?s\.?|united states|canada|europe|uk)\b)\b", re.I)
SHIFT = re.compile(r"\b(?:night shift|rotat(?:ing|ional) shifts?|us shift)\b", re.I)
NOTICE = re.compile(r"\b(?:immediate joiners? only|(?:join|joining) within (?:15|30|45|60) days|notice period (?:of |up to )?(?:15|30|45|60) days)\b", re.I)
ALERT_SUBJECT = re.compile(r"\b(?:job alerts?|jobs? for you|new jobs?|recommended jobs?|job recommendations?|jobs? you (?:may|might) like|jobs? match|matching jobs?|job digest|jobs? of the week)\b", re.I)
NON_JOB_ALERT = re.compile(r"\b(?:verification|otp|password|application (?:received|sent|submitted)|interview|invited you|recruiter message)\b", re.I)
ATS_LINKS = {
    "boards.greenhouse.io": r"/[a-z0-9_-]+/jobs/[0-9]+",
    "job-boards.greenhouse.io": r"/[a-z0-9_-]+/jobs/[0-9]+",
    "jobs.lever.co": r"/[a-z0-9_-]+/[a-f0-9-]{36}",
    "jobs.eu.lever.co": r"/[a-z0-9_-]+/[a-f0-9-]{36}",
    "jobs.ashbyhq.com": r"/[a-z0-9_-]+/[a-f0-9-]{36}",
}
NAUKRI_ALERT_SENDERS = {"naukrialerts@naukri.com", "naukrialerts@jobs.naukri.com"}
NAUKRI_ALERT_SUBJECT = re.compile(r"\b(?:urgently hiring for|check out jobs applied by other)\b", re.I)
# Only the title anchor and adjacent visible table cells in the observed alert
# template are read. The /jd/ token and query never leave this routine.
NAUKRI_TITLE_ANCHOR = re.compile(
    r"""<a\b[^>]*?\bhref\s*=\s*(["'])(https://www\.naukri\.com/jd/[^"'<>\s]+)\1[^>]*>\s*([^<>]{1,200})</a\s*>""",
    re.I,
)
NAUKRI_TEXT_CELL = re.compile(r"<td\b([^<>]{0,900})>\s*([^<>]{1,220})</td\s*>", re.I)
NAUKRI_LOCATION_CELL = re.compile(r"""\bclass\s*=\s*(["'])cart_subheading\1""", re.I)
MAX_BYTES = 6 * 1024 * 1024


class JobHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text, self.links, self.anchor, self.label = [], [], None, []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        if tag == "a" and not self.hidden:
            self.anchor, self.label = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self.hidden:
            return
        self.text.append(data)
        if self.anchor:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        if tag == "a" and self.anchor:
            self.links.append((self.anchor, " ".join(" ".join(self.label).split())))
            self.anchor = None


def plain(value):
    p = JobHTML()
    p.feed(str(value or ""))
    return " ".join(" ".join(p.text).split())


def source_for_host(host):
    for source, (domain, _) in DOMAINS.items():
        if host == domain or host.endswith("." + domain):
            return source
    return None


def clean_link(raw, source=None):
    try:
        p = urlsplit(str(raw or "").strip())
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (None, 443):
            return ""
        platform = source_for_host(p.hostname.lower())
        if not platform or (source and platform != source):
            return ""
        if not re.match(DOMAINS[platform][1], p.path):
            return ""
        query = ""
        if platform == "indeed":
            ids = [v for k, v in parse_qsl(p.query) if k == "jk" and re.fullmatch(r"[A-Za-z0-9_-]{6,40}", v)]
            if len(ids) != 1:
                return ""
            query = urlencode({"jk": ids[0]})
            return urlunsplit(("https", "in.indeed.com", "/viewjob", query, ""))
        return urlunsplit(("https", p.hostname.lower(), p.path.rstrip("/"), "", ""))
    except ValueError:
        return ""


def suitable(title, description="", region="", *, public_remote=False, eligibility_review=False):
    if not FAMILY.search(title) or BLOCK.search(title):
        return False
    text = f"{title} {description}"
    if not (WIN.search(text) or (VM.search(text) and re.search(r"\b(?:windows|active directory)\b", text, re.I))):
        return False
    # Escalation to L3 is fine, but explicitly combined L2/L3 ownership is not.
    if re.search(r"\b(?:l2\s*[/&-]\s*l?3|level\s*2\s*[/&-]\s*(?:level\s*)?3)\b", text, re.I):
        return False
    if SHIFT.search(text) or NOTICE.search(text):
        return False
    if public_remote or (REMOTE.search(f"{region} {text}") and not LOCAL.search(region)):
        if RESTRICTED.search(f"{region} {text}"):
            return False
        # A broad regional label or an unknown alert is not a confirmed India listing.
        return bool(INDIA.search(region) or re.search(r"\b(?:remote (?:from|in|within) india|india[- ]based|work from anywhere in india)\b", text, re.I)
                    or (eligibility_review and not region))
    return not region or bool(LOCAL.search(region) or (eligibility_review and region.lower() == "india"))


def read_public(url):
    with urlopen(Request(url, headers={"User-Agent": "InfraJobDigest/1.0"}), timeout=15) as reply:
        if urlsplit(reply.geturl()).hostname != urlsplit(url).hostname:
            raise ValueError("unexpected feed host")
        result = reply.read(MAX_BYTES + 1)
    if len(result) > MAX_BYTES:
        raise ValueError("feed exceeds size limit")
    return result


def nomads_rows(data):
    rows = json.loads(data)
    if not isinstance(rows, list):
        raise ValueError("unexpected Working Nomads format")
    for row in rows:
        if isinstance(row, dict):
            yield {
                "title": plain(row.get("title")), "company": plain(row.get("company_name")),
                "job_url": clean_link(row.get("url"), "workingnomads"),
                "description": plain(row.get("description")),
                "date_posted": row.get("pub_date"), "location": plain(row.get("location")),
            }


def rss_rows(data):
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("unexpected RSS declarations")
    root = ElementTree.fromstring(data)
    for item in root.findall("./channel/item"):
        def field(name):
            return next((e.text or "" for e in item if e.tag.rsplit("}", 1)[-1].lower() == name), "")
        company = plain(field("company"))
        title = plain(field("title"))
        if company and title.startswith(company + ": "):
            title = title[len(company) + 2:]
        region = plain(field("region") or field("location"))
        # WWR may omit region in sysadmin RSS: do not claim eligibility on that basis.
        if not region and re.search(r"\banywhere in the world\b", title, re.I):
            region = "Worldwide"
        try:
            posted = parsedate_to_datetime(field("pubdate")).isoformat()
        except (ValueError, TypeError):
            posted = ""
        yield {"title": title, "company": company, "job_url": clean_link(field("link"), "weworkremotely"),
               "description": plain(field("description")), "date_posted": posted, "location": region}


def ats_posting_link(raw):
    """Only recognized HTTPS job-detail URLs, not aggregators or autofill links."""
    try:
        if not isinstance(raw, str) or len(raw) > 1000:
            return ""
        parts = urlsplit(raw)
        host, path = parts.hostname, parts.path.rstrip("/")
        if (parts.scheme != "https" or parts.netloc != host or host not in ATS_LINKS
                or not re.fullmatch(ATS_LINKS[host], path, re.I)):
            return ""
        if host == "boards.greenhouse.io":
            host = "job-boards.greenhouse.io"
        return urlunsplit(("https", host, path, "", ""))
    except ValueError:
        return ""


def jobalfred_rows(data, *, now=None):
    """Read and filter the CC BY 4.0 India list (no third-party code or sign-in)."""
    now = now or datetime.now(timezone.utc)
    payload = json.loads(data)
    if (not isinstance(payload, dict) or payload.get("list") != "india-gcc"
            or payload.get("licence") != "CC-BY-4.0" or not isinstance(payload.get("jobs"), list)):
        raise ValueError("unexpected JobAlfred feed schema or license")
    built = datetime.fromisoformat(str(payload.get("built")).replace("Z", "+00:00"))
    if not built.tzinfo or not now - timedelta(days=3) <= built <= now + timedelta(hours=1):
        raise ValueError("stale or future JobAlfred feed")
    for row in payload["jobs"]:
        if not isinstance(row, dict) or row.get("posted_kind") not in ("first_published", "published", "created"):
            continue
        title, company, area = (" ".join(str(row.get(k) or "").split()) for k in ("title", "company", "location"))
        if any(not v or len(v) > 220 or "<" in v or ">" in v for v in (title, company, area)):
            continue
        if re.search(r"\b(?:software|developer|endpoint|detection|intern|principal|staff)\b", title, re.I):
            continue
        if (not LOCAL.search(area) and not (REMOTE.search(area) and re.search(r"\bindia\b", area, re.I))
                or RESTRICTED.search(area) or not suitable(title, region=area)):
            continue
        link = ats_posting_link(row.get("url")) or ats_posting_link(row.get("apply_url"))
        posted = row.get("posted")
        if not link or not isinstance(posted, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", posted):
            continue
        try:
            if not now.date() - timedelta(days=7) <= datetime.fromisoformat(posted).date() <= now.date():
                continue
        except ValueError:
            continue
        yield {"title": title, "company": company, "location": area, "job_url": link,
               "description": "", "date_posted": posted}


def collect_feeds(logger):
    for source, url, parser in (("workingnomads", WN_URL, nomads_rows), ("weworkremotely", WWR_URL, rss_rows)):
        try:
            rows = [x for x in parser(read_public(url)) if x["job_url"] and
                    suitable(x["title"], x["description"], x["location"], public_remote=True)]
            logger.info("Official feed %s: %d shortlisted", source, len(rows))
            for r in rows:
                yield source, r, f"Remote — {r['location'] or 'India eligibility stated in posting'}"
        except (OSError, ValueError, TypeError, ElementTree.ParseError):
            logger.warning("Official feed %s unavailable; continuing with other sources", source)
    try:
        rows = list(jobalfred_rows(read_public(JOBALFRED_URL)))
        logger.info("GitHub JobAlfred India feed: %d shortlisted", len(rows))
        for row in rows:
            yield JOBALFRED_SOURCE, row, f"{row['location']} — verify level, shift and notice"
    except (OSError, ValueError, TypeError):
        logger.warning("GitHub JobAlfred India feed unavailable; continuing with other sources")


def visible_alert_field(value, limit):
    text = " ".join(unescape(value).split())
    if not 2 <= len(text) <= limit or not any(c.isalpha() for c in text):
        return ""
    if any(c in text for c in '<>') or re.search(r"(?i)https?://|www\.", text):
        return ""
    return text


def naukri_review_jobs(html):
    """Represent opaque alert cards as text leads; do not produce an Apply URL."""
    anchors = list(NAUKRI_TITLE_ANCHOR.finditer(html))
    for i, m in enumerate(anchors):
        title = visible_alert_field(m[3], 170)
        end = min(m.end() + 4500, anchors[i + 1].start() if i + 1 < len(anchors) else len(html))
        company, region = "", ""
        for cell in NAUKRI_TEXT_CELL.finditer(html, m.end(), end):
            if NAUKRI_LOCATION_CELL.search(cell[1]):
                region = visible_alert_field(cell[2], 100)
                break
            if not company:
                company = visible_alert_field(cell[2], 100)
        if not (title and company and region and suitable(title, region=region)):
            continue
        identity = "\0".join(x.casefold() for x in (title, company, region))
        job_id = "naukri-review-" + hashlib.sha256(identity.encode()).hexdigest()[:20]
        yield {"title": title, "company": company, "location": region, "job_url": "",
               "description": "", "id": job_id}, f"{region} | Verify manually on Naukri"


def alert_jobs(message):
    """Return public posting links only. Never follow email tracking/redirect links."""
    sender = parseaddr(message.get("From", ""))[1].lower()
    address = sender.rsplit("@", 1)
    source = source_for_host(address[-1]) if len(address) == 2 else None
    subject = str(message.get("Subject", ""))
    is_naukri_alert = sender in NAUKRI_ALERT_SENDERS
    approved_subject = ALERT_SUBJECT.search(subject) or (is_naukri_alert and NAUKRI_ALERT_SUBJECT.search(subject))
    if not source or not approved_subject or NON_JOB_ALERT.search(subject):
        return
    body = message.get_body(preferencelist=("html",))
    if not body:
        return
    html = body.get_content()
    if not isinstance(html, str) or len(html) > MAX_BYTES:
        return
    p = JobHTML()
    p.feed(html)
    seen = set()
    for href, label in p.links:
        link = clean_link(href, source)
        if not link or link in seen or len(label) > 170 or not suitable(label):
            continue
        seen.add(link)
        # The alert arrival date is not the employer's posting date.
        yield source, {"title": label, "job_url": link, "description": ""}, "Job alert — verify location, shift and notice"
    if is_naukri_alert:
        for row, location in naukri_review_jobs(html):
            if row["id"] not in seen:
                seen.add(row["id"])
                yield source, row, location


def collect_alerts(logger, days=7, *, strict=False):
    """Opt in only with a dedicated alerts mailbox. Read-only IMAP, no portal login."""
    credentials = os.getenv("PORTAL_ALERTS_EMAIL"), os.getenv("PORTAL_ALERTS_APP_PASSWORD")
    if not all(credentials):
        if strict:
            raise RuntimeError("Dedicated alert inbox secrets are missing")
        logger.info("Job alert mailbox not configured; public sources only")
        return
    try:
        with imaplib.IMAP4_SSL("imap.gmail.com", timeout=18) as client:
            client.login(*credentials)
            if client.select("INBOX", readonly=True)[0] != "OK":
                raise ValueError("alert inbox unavailable")
            since = (datetime.now(timezone.utc) - timedelta(days=min(max(days, 1), 14))).strftime("%d-%b-%Y")
            status, ids = client.uid("SEARCH", None, "SINCE", since)
            if status != "OK":
                raise ValueError("alert search failed")
            for uid in (ids[0] or b"").split()[-50:]:
                status, parts = client.uid("FETCH", uid, f"(BODY.PEEK[]<0.{MAX_BYTES}>)")
                if status != "OK":
                    continue
                for part in parts:
                    if isinstance(part, tuple) and len(part[1]) < MAX_BYTES:
                        try:
                            yield from alert_jobs(BytesParser(policy=policy.default).parsebytes(part[1]))
                        except (LookupError, ValueError, TypeError):
                            continue
    except (OSError, imaplib.IMAP4.error, ValueError):
        if strict:
            raise RuntimeError("Dedicated alert inbox could not be read") from None
        logger.warning("Job alert mailbox unavailable; continuing with public sources")

def l2_keyword_coverage(title, description):
    """Advertised skill overlap only; not a hiring probability."""
    text = f"{title} {description}"
    groups = (
        (25, WIN), (15, VM),
        (15, re.compile(r"\b(?:active directory|gpo|group policy|dns|dhcp)\b", re.I)),
        (15, re.compile(r"\b(?:powershell|winrm)\b", re.I)),
        (10, re.compile(r"\b(?:servicenow|itsm|incident management|itil)\b", re.I)),
        (10, re.compile(r"\b(?:wsus|patching|hardening|vapt)\b", re.I)),
        (10, re.compile(r"\b(?:wsfc|failover clustering|disaster recovery)\b", re.I)),
    )
    return sum(weight for weight, pattern in groups if pattern.search(text))
