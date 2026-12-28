"""Private, durable, conservative L2 job digest. No paid APIs or scraped credentials."""
import hashlib
import json
import re
import smtplib
import os
from email.message import EmailMessage
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, urlunsplit
from job_seen_ledger import job_key, read_state, update_history, persist_state

STATE = Path("digest_state/seen.json")
REPORT = Path("job_data/digest_report.json")
IST = timezone(timedelta(hours=5, minutes=30))
LOCAL = r"\b(?:navi mumbai|mumbai|bombay|panvel|thane|airoli|belapur|vashi|nerul|ghansoli|turbhe|kopar khairane|powai|andheri|goregaon|malad|bkc|kurla)\b"
CORE = r"\b(?:wintel|windows\s+server|windows\s+administrator|windows\s+infrastructure|active\s+directory|vmware|vsphere|vcenter|esxi)\b"
ROLE = r"\b(?:server|wintel|windows|system[s]?|infrastructure|vmware|virtualization|active directory|technical support)\b"
REJECT_TITLE = r"\b(?:l\s*3|level\s*3|tier\s*3|architect|lead|manager|director|principal|head|linux|network engineer|desktop|helpdesk|service desk|developer|dba|sap|storage administrator|backup administrator|cloud architect|devops|euc|gpu|vdi|horizon|vcf)\b"
REJECT_SCOPE = r"\b(?:l\s*2\s*/\s*l?\s*3|l\s*3\s+(?:support|engineer|escalation owner)|level\s*3\s+support|third[- ]level support|team lead|gpu cluster|vmware cloud foundation|rhel administration|red hat enterprise linux)\b"
SHIFT_BAD = r"\b(?:night[- ]shift[s]?|rotat(?:ing|ional)[- ]shift[s]?|us shifts?|24\s*[x×/]\s*7|graveyard shift|overnight shift)\b"
SHIFT_DAY = r"\b(?:day[- ]shift[s]?|general[- ]shift[s]?|morning[- ]shift[s]?|regular business hours)\b"
REMOTE = r"\b(?:remote (?:role|position|work|job)|fully remote|100% remote|work from home|wfh|work-from-home)\b"
HYBRID = r"\bhybrid\b"
OUTSIDE = r"\b(?:jamnagar|ahmedabad|bengaluru|bangalore|hyderabad|chennai|delhi|noida|gurugram|gurgaon|kolkata|pune|visakhapatnam|singapore|united states|usa|uk|united kingdom|canada|dubai|uae)\b"
APPLIED_LINKEDIN = {"4503882736"}
APPLIED_NAUKRI = {"101226017844","081226057203","021226012208","231226021372","211226005996","170326044626"}

def val(x):
    if x is None: return ""
    s = str(x).strip()
    return "" if s.lower() in {"nan","nat","none","<na>","na","n/a"} else s

def matches(pattern, text):
    return bool(re.search(pattern, text, re.I))

def canonical_identity(row, site):
    """Prefer native listing identifiers; remove marketing parameters, not identity."""
    link = val(row.get("job_url") or row.get("url") or row.get("link"))
    u = urlsplit(link)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        return None
    host = u.hostname.lower()
    path = u.path.rstrip("/")
    q = parse_qs(u.query)
    if (host == "linkedin.com" or host.endswith(".linkedin.com")) and "/jobs/view/" in path:
        m = re.search(r"(\d+)$", path)
        if m:
            if m[1] in APPLIED_LINKEDIN: return None
            return "linkedin", m[1], f"https://www.linkedin.com/jobs/view/{m[1]}/"
    if host == "indeed.com" or host.endswith(".indeed.com"):
        ident = (q.get("jk") or q.get("vjk") or [""])[0]
        if re.fullmatch(r"[A-Za-z0-9_-]+", ident):
            return "indeed", ident, f"https://in.indeed.com/viewjob?jk={ident}"
    if host == "naukri.com" or host.endswith(".naukri.com"):
        m = re.search(r"(\d{12})$", path)
        if m:
            if m[1] in APPLIED_NAUKRI: return None
            return "naukri", m[1], urlunsplit(("https",u.netloc,u.path,"",""))
    ident = val(row.get("id") or row.get("job_id"))
    if ident and site in {"indeed","linkedin"}:
        ident = re.sub(r"^(?:in|indeed|li|linkedin)-", "", ident)
        if site == "linkedin" and ident in APPLIED_LINKEDIN: return None
        return site, ident, link
    # Preserve unknown query params: some employer links require them.
    clean_q = "&".join(x for x in u.query.split("&") if x and not re.match(r"^(utm_[^=]*|gclid|fbclid|trk|ref|trackingId)=", x, re.I))
    sanitized = urlunsplit((u.scheme,u.netloc,u.path,clean_q,""))
    if not path and not clean_q: return None
    return host, hashlib.sha256(sanitized.encode()).hexdigest(), sanitized

def qualify(row, site, now, max_days=7):
    """Return normalized record or a specific exclusion reason. Unknown shift is flagged."""
    title = val(row.get("title") or row.get("job_title"))
    desc = val(row.get("description"))
    location = val(row.get("location") or row.get("job_location"))
    company = val(row.get("company") or row.get("company_name"))
    if not title or not company or not matches(ROLE,title) or matches(REJECT_TITLE,title):
        return None, "role/title mismatch"
    if not matches(CORE,title+" "+desc) or matches(REJECT_SCOPE,desc):
        return None, "non-Wintel or L3/specialist scope"
    if matches(r"\b(?:job closed|position closed|no longer accepting applications|vacancy filled|application deadline passed)\b", desc):
        return None, "closed"
    posted = val(row.get("date_posted") or row.get("posted_date"))
    try:
        dt = datetime.fromisoformat(posted.replace("Z","+00:00"))
        if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
        if dt.date() < (now-timedelta(days=max_days)).date() or dt > now+timedelta(days=1):
            return None, "stale/future posting"
    except ValueError:
        return None, "posting date unavailable"
    if matches(SHIFT_BAD, title+" "+desc): return None,"night/rotating shift"
    remote = (str(row.get("is_remote")).lower() == "true" or matches(r"\bremote\b", location) or matches(REMOTE,title+" "+desc))
    if matches(r"\b(?:not remote|no remote (?:work|option)|work from office only|no work from home)\b", desc):
        remote = False
    # Location in provider result, NOT search query.
    india = matches(r"\b(?:india|maharashtra|karnataka|telangana|gujarat|tamil nadu|pune|bengaluru|bangalore|hyderabad|chennai|delhi|noida|gurugram|gurgaon|kolkata|visakhapatnam|ahmedabad|jamnagar)\b|"+LOCAL,location)
    foreign = matches(r"\b(?:united states|usa|uk|united kingdom|canada|singapore|dubai|uae|us only|us citizenship|us work authorization)\b", location+" "+desc)
    # Avoid mismatched header when description explicitly places the job elsewhere.
    elsewhere = matches(r"(?:location|based in|work location|work from office|onsite|on-site)\s*[:\-]?\s*"+OUTSIDE,desc)
    if foreign or (elsewhere and not remote): return None,"nonlocal or foreign scope"
    if remote and india:
        mode = "remote (confirm India eligibility)"
    elif matches(LOCAL,location) and not matches(OUTSIDE,location):
        mode = "hybrid" if matches(HYBRID,title+" "+desc) else "local onsite / mode unconfirmed"
    else:
        return None,"actual work location not verified as local/India remote"
    interval = val(row.get("interval")).lower()
    currency = val(row.get("currency")).upper()
    pay = val(row.get("max_amount"))
    # Only reject well-defined INR pay ceilings; don't guess currency or interval.
    if currency == "INR" and pay:
        try:
            annual = float(pay)*({"yearly":1,"year":1,"annual":1,"monthly":12,"month":12}.get(interval,0))
            if annual and annual < 760000: return None,"advertised ceiling below current CTC"
        except ValueError: pass
    # Explicit low INR monthly ranges in description.
    m = re.search(r"(?:₹|INR|Rs\.?)[ ]*([\d,]+)\s*(?:[-–]|to)\s*(?:₹|INR|Rs\.?)?\s*([\d,]+)\s*(?:/\s*month|per month|monthly)",desc,re.I)
    if m and int(m[2].replace(",",""))*12 < 760000: return None,"advertised monthly ceiling below current CTC"
    ident = canonical_identity(row,site)
    if ident is None: return None,"no valid stable link or already applied"
    source, jid, link = ident
    shift = "day shift" if matches(SHIFT_DAY,title+" "+desc) else "shift not stated — confirm before applying"
    return {"source":source,"job_id":jid,"title":title[:200],"company":company[:200],
            "link":link,"posted_date":posted[:10],"location_query":location[:150],"work_mode":mode,
            "shift":shift,"ctc":val(row.get("salary") or row.get("compensation"))[:120] or (f"{pay} {currency}/{interval} max" if pay else "not disclosed"),
            "skills_required":", ".join(sorted({m.group(0).lower() for m in re.finditer(CORE+"|"+r"\b(?:powershell|dns|dhcp|gpo|wsus|servicenow|itil|patching)\b",title+" "+desc,re.I)})),
            "match_percent":0,"opening_priority":100 if shift=="day shift" else 70,
            "claude_score":None,"claude_reasoning":None}, ""

def prepare(rows, now, state_path=STATE, report_path=REPORT, query_failures=0):
    state=read_state(state_path)
    if state.get("pending"):
        raise RuntimeError("Previous digest delivery is unresolved; reconcile before retrying to avoid duplicates.")
    new,current,next_state,baseline=update_history(state_path,rows,now)
    # On baseline show eligible current listings once, never mislabel them NEW.
    offered=current if baseline else new
    offered.sort(key=lambda r:(r["shift"]!="day shift",not r["work_mode"].startswith("remote"),r["title"].lower()))
    stamp=now.astimezone(timezone.utc).isoformat(timespec="seconds")
    # Only a narrow digest payload is stored temporarily, not in git.
    payload={"baseline":baseline,"generated":stamp,"items":offered,"observed":len(current),"new_count":len(new),"query_failures":query_failures}
    data=json.dumps(payload,sort_keys=True,ensure_ascii=False)
    marker=hashlib.sha256(data.encode()).hexdigest()
    report_path.parent.mkdir(parents=True,exist_ok=True)
    report_path.write_text(data,encoding="utf-8")
    next_state["pending"]=marker
    persist_state(state_path,next_state)
    return payload

def format_digest(payload):
    stamp=datetime.fromisoformat(payload["generated"]).astimezone(IST)
    heading="Baseline matches (not NEW)" if payload["baseline"] else "New since saved baseline"
    lines=[f"L2 Windows/Wintel Job Alert | {stamp:%d %b %Y %I:%M %p IST}",heading,
           f"{len(payload['items'])} eligible listing(s); {payload['observed']} observed in this run.",
           "Dates and roles are source-reported; availability and eligibility should be confirmed on the employer listing. Night/rotating shifts excluded; unstated shifts flagged. No applications submitted.",""]
    for i,r in enumerate(payload["items"],1):
        lines += [f"{i}. {r['title']} | {r['company']}",f"{r['location_query']} | {r['work_mode']} | {r['shift']}",
                  f"Posted: {r['posted_date']} | CTC: {r['ctc']}",f"Skills: {r['skills_required'] or 'See listing'}",r["link"],""]
    if payload.get("query_failures"):
        lines.insert(3,f"Partial source coverage: {payload['query_failures']} query failure(s).")
    if not payload["items"]: lines.append("No new eligible listings in this scan. Older jobs are not repeated.")
    return "\n".join(lines)

def deliver(state_path=STATE,report_path=REPORT, smtp_factory=smtplib.SMTP):
    state=read_state(state_path)
    data=report_path.read_text(encoding="utf-8")
    if not state.get("pending") or state["pending"]!=hashlib.sha256(data.encode()).hexdigest():
        raise RuntimeError("Digest does not match committed pending state; refusing delivery.")
    payload=json.loads(data)
    sender,recipient,password=(os.environ.get(k,"") for k in ("EMAIL_USER","EMAIL_TO","EMAIL_PASS"))
    if not sender or not recipient or not password or not re.fullmatch(r"[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+",recipient):
        raise RuntimeError("Existing SMTP settings missing or invalid")
    msg=EmailMessage()
    msg["From"]=sender; msg["To"]=recipient
    label="Baseline" if payload["baseline"] else "New"
    msg["Subject"]=f"L2 Job Alert: {len(payload['items'])} {label} | {datetime.fromisoformat(payload['generated']).astimezone(IST):%d %b %Y}"
    msg.set_content(format_digest(payload))
    with smtp_factory(os.environ.get("SMTP_SERVER","smtp.gmail.com"),int(os.environ.get("SMTP_PORT","587")),timeout=30) as smtp:
        smtp.starttls()
        smtp.login(sender,password)
        refused=smtp.send_message(msg)
        if refused: raise RuntimeError("SMTP did not accept report for its existing recipient")
    # If SMTP succeeds but commit fails, keep remote pending marker; fail closed next day.
    state.pop("pending")
    persist_state(state_path,state)
    return payload
