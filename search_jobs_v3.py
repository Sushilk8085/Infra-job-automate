#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════════════════╗
║              JOB INTELLIGENCE v3.0 — FULLY UPGRADED                         ║
║                                                                              ║
║  Priority 1: Supabase    → Cloud DB (replaces SQLite)                        ║
║  Priority 2: GitHub Actions → Scheduled via .github/workflows/scrape.yml     ║
║  Priority 3: Better Stack   → Centralized logging & error alerts             ║
║  Priority 4: Vercel + Clerk → Dashboard lives in dashboard_nextjs/           ║
║  Priority 5: Claude API     → AI-powered resume matching & scoring           ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import os
import re
import json
import sys
import time
import random
import hashlib
import pickle
import logging
import argparse
from datetime import datetime, timedelta, timezone, date
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Dict, Optional
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from github_digest_state import GitHubDigestState
from portal_sources import WIN, ats_posting_link, clean_link, collect_alerts, collect_feeds, l2_keyword_coverage, suitable
import smtplib

# ── OPTIONAL IMPORTS ─────────────────────────────────────────────────────────

try:
    from tqdm import tqdm
    HAS_TQDM = True
except ImportError:
    HAS_TQDM = False

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False

try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False

# Priority 1: Supabase
try:
    from supabase import create_client, Client as SupabaseClient
    HAS_SUPABASE = True
except ImportError:
    HAS_SUPABASE = False
    print("⚠️  supabase not installed. Run: pip install supabase")

# Priority 3: Better Stack (Logtail)
try:
    from logtail import LogtailHandler
    HAS_LOGTAIL = True
except ImportError:
    HAS_LOGTAIL = False

# Priority 5: Claude API
try:
    import anthropic
    HAS_ANTHROPIC = True
except ImportError:
    HAS_ANTHROPIC = False
    print("⚠️  anthropic not installed. Run: pip install anthropic")

# ── Email report module (drop-in replacement for old send_email_report) ──────
try:
    from email_report_v3 import send_email_report
    HAS_EMAIL_REPORT_V3 = True
except ImportError:
    HAS_EMAIL_REPORT_V3 = False
    print("⚠️  email_report_v3.py not found — falling back to basic email report")


# ═══════════════════════════════════════════════════════════════════════════
#  PRIORITY 3 — BETTER STACK LOGGING SETUP
# ═══════════════════════════════════════════════════════════════════════════

def setup_logging(log_file: str) -> logging.Logger:
    """
    Configure logging with:
    - Console output
    - File output (local fallback)
    - Better Stack (Logtail) for centralized cloud logging
    """
    logger = logging.getLogger("job_intelligence")
    logger.setLevel(logging.INFO)
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    # Console
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    # File
    fh = logging.FileHandler(log_file)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    # Better Stack (Priority 3)
    betterstack_token = os.getenv("BETTERSTACK_TOKEN")
    if betterstack_token and HAS_LOGTAIL:
        lh = LogtailHandler(source_token=betterstack_token)
        lh.setLevel(logging.INFO)
        logger.addHandler(lh)
        logger.info("✅ Better Stack logging enabled")
    elif betterstack_token:
        logger.warning("BETTERSTACK_TOKEN set but logtail not installed (pip install logtail-python)")

    return logger


# ═══════════════════════════════════════════════════════════════════════════
#  CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════

DEFAULT_CONFIG = {
    'roles': [
        "Windows Server Administrator",
        "System Engineer",
        "VMware Administrator",
        "System Analyst",
        "IT Engineer",
        "Infrastructure Engineer",
    ],
    'locations': [
        "Hyderabad", "Bengaluru", "Bangalore",
        "Visakhapatnam", "Andhra Pradesh",
    ],
    'jobspy_sites': ["indeed", "linkedin", "google"],
    'scraping': {
        'results_per_query': 40,
        'days_old': 7,
        'concurrency': 6,
        'batch_delay_min': 12,
        'batch_delay_max': 18,
        'max_retries': 3,
        'retry_delay_base': 5,
    },
    'filtering': {
        'min_match_percent': 25,
        # Roles with avg opening_priority below this threshold for
        # `role_pause_window_days` consecutive days get auto-paused.
        'role_pause_threshold': 65,
        'role_pause_window_days': 7,
    },
    'email': {
        'max_new_per_source': 80,
        'max_recent_per_source': 100,
        'recent_window_hours': 72,
    },
    'cache': {'enabled': True, 'ttl_hours': 6},
    'notifications': {
        'email_enabled': True,
        'slack_enabled': False,
        'teams_enabled': False,
    },
    'claude_matching': {
        'enabled': True,
        'model': 'claude-haiku-4-5-20251001',
        'min_desc_length': 100,
        'batch_size': 10,
    },
    'company_blacklist': [],
    'company_whitelist': [],

    # candidate_profile is intentionally empty here.
    # Set it in config.yaml so it stays out of version control.
    'candidate_profile': "",
}


class Config:
    def __init__(self, config_file: Optional[str] = None):
        self.config = DEFAULT_CONFIG.copy()
        if config_file and os.path.exists(config_file):
            self._load_from_file(config_file)

    def _load_from_file(self, path: str):
        if not HAS_YAML:
            return
        try:
            with open(path) as f:
                user_config = yaml.safe_load(f)
                if user_config:
                    self._deep_update(self.config, user_config)
        except Exception as e:
            print(f"Config load error: {e}")

    def _deep_update(self, base: dict, update: dict):
        for key, value in update.items():
            if isinstance(value, dict) and key in base:
                self._deep_update(base[key], value)
            else:
                base[key] = value

    def get(self, *keys, default=None):
        value = self.config
        for key in keys:
            if isinstance(value, dict):
                value = value.get(key)
            else:
                return default
            if value is None:
                return default
        return value


# ═══════════════════════════════════════════════════════════════════════════
#  FILE PATHS
# ═══════════════════════════════════════════════════════════════════════════

DATA_DIR      = "job_data"
LOGS_DIR      = os.path.join(DATA_DIR, "logs")
CACHE_DIR     = os.path.join(DATA_DIR, "cache")
METRICS_FILE  = os.path.join(DATA_DIR, "metrics.json")
LAST_RUN_FILE = os.path.join(DATA_DIR, "last_run.json")
ROLE_STATE_FILE = os.path.join(DATA_DIR, "role_state.json")


# ═══════════════════════════════════════════════════════════════════════════
#  PRIORITY 1 — SUPABASE DATABASE LAYER
# ═══════════════════════════════════════════════════════════════════════════

# SQLite fallback paths (used when Supabase is unreachable)
import sqlite3
SQLITE_DB_FILE = os.path.join(DATA_DIR, "jobs_fallback.db")

_supabase_reachable: Optional[bool] = None  # cached per-run connectivity flag


def _validate_supabase_url(url: str) -> bool:
    """
    Validate the Supabase URL format and attempt DNS resolution.
    Returns True only if the host is reachable at DNS level.
    """
    import re as _re
    if not url:
        return False
    url = url.strip()
    # Must look like https://<project-ref>.supabase.co
    if not _re.match(r'^https://[a-zA-Z0-9\-]+\.supabase\.co/?$', url):
        return False
    try:
        import socket
        host = url.replace("https://", "").rstrip("/")
        socket.setdefaulttimeout(5)
        socket.getaddrinfo(host, 443)
        return True
    except Exception:
        return False


def get_supabase_client() -> Optional["SupabaseClient"]:
    """
    Get authenticated Supabase client.
    Validates URL format and DNS reachability before returning client.
    Returns None if Supabase is not configured or unreachable.
    """
    global _supabase_reachable
    if not HAS_SUPABASE:
        return None
    url = (os.getenv("SUPABASE_URL") or "").strip()
    key = (os.getenv("SUPABASE_SERVICE_KEY") or "").strip()
    if not url or not key:
        return None
    # Cache the reachability check so we only do DNS lookup once per run
    if _supabase_reachable is None:
        _supabase_reachable = _validate_supabase_url(url)
    if not _supabase_reachable:
        return None
    try:
        return create_client(url, key)
    except Exception:
        return None


# ── SQLite fallback DB ────────────────────────────────────────────────────────

def _sqlite_init():
    """Initialize SQLite fallback database."""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(SQLITE_DB_FILE)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            source TEXT NOT NULL,
            job_id TEXT NOT NULL,
            title TEXT NOT NULL,
            company TEXT DEFAULT 'NA',
            link TEXT,
            posted_date TEXT,
            ctc TEXT DEFAULT 'NA',
            match_percent INTEGER DEFAULT 0,
            claude_score INTEGER,
            claude_reasoning TEXT,
            location_query TEXT,
            skills_required TEXT DEFAULT 'NA',
            desc_snippet TEXT,
            desc_available TEXT DEFAULT 'No',
            opening_priority INTEGER DEFAULT 60,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            PRIMARY KEY (source, job_id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_first_seen ON jobs(first_seen)")
    conn.commit()
    conn.close()


def _sqlite_upsert_jobs(scraped: List[Dict], now: datetime) -> List[Dict]:
    """Upsert jobs into SQLite fallback. Returns newly inserted jobs."""
    _sqlite_init()
    conn = sqlite3.connect(SQLITE_DB_FILE)
    conn.row_factory = sqlite3.Row
    now_iso = now.isoformat(timespec="seconds")
    new_items = []
    for item in scraped:
        source  = item.get("source", "").strip()
        title   = item.get("title", "").strip()
        company = item.get("company", "").strip()
        job_id  = item.get("job_id", "").strip()
        if not title or len(title) < 4:
            continue
        if not job_id:
            job_id = stable_job_id(source, title, company, item.get("link", ""))
        existing = conn.execute(
            "SELECT job_id FROM jobs WHERE source=? AND job_id=?", (source, job_id)
        ).fetchone()
        row_vals = (
            title[:200], company[:200] if company else "NA",
            item.get("link", ""), item.get("posted_date", ""),
            item.get("ctc", "NA"), item.get("match_percent", 0),
            item.get("claude_score"), item.get("claude_reasoning"),
            item.get("location_query", ""), item.get("skills_required", "NA"),
            item.get("desc_snippet", ""), item.get("desc_available", "No"),
            item.get("opening_priority", 60), now_iso,
        )
        if existing:
            conn.execute("""
                UPDATE jobs SET title=?,company=?,link=?,posted_date=?,ctc=?,
                match_percent=?,claude_score=?,claude_reasoning=?,location_query=?,
                skills_required=?,desc_snippet=?,desc_available=?,opening_priority=?,
                last_seen=? WHERE source=? AND job_id=?
            """, row_vals + (source, job_id))
        else:
            conn.execute("""
                INSERT INTO jobs (title,company,link,posted_date,ctc,match_percent,
                claude_score,claude_reasoning,location_query,skills_required,
                desc_snippet,desc_available,opening_priority,last_seen,
                source,job_id,first_seen)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, row_vals + (source, job_id, now_iso))
            new_items.append({**item, "source": source, "job_id": job_id,
                               "first_seen": now_iso, "last_seen": now_iso})
    conn.commit()
    conn.close()
    return new_items


def _sqlite_get_recent_jobs(hours: int) -> List[Dict]:
    """Get recent jobs from SQLite fallback."""
    if not os.path.exists(SQLITE_DB_FILE):
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    conn = sqlite3.connect(SQLITE_DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM jobs WHERE first_seen >= ? ORDER BY opening_priority DESC, match_percent DESC",
        (cutoff,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Supabase functions ────────────────────────────────────────────────────────

def supabase_upsert_jobs(
    client: "SupabaseClient",
    scraped: List[Dict],
    now: datetime,
    logger: logging.Logger,
    *, require_supabase: bool = False,
) -> List[Dict]:
    """
    Upsert jobs into Supabase using batch operations.
    Falls back to SQLite if Supabase is unreachable.
    Returns list of newly inserted jobs.
    """
    if not client:
        if require_supabase:
            raise RuntimeError("Persistent job storage is unavailable; no report sent.")
        logger.warning("Supabase unavailable — writing to SQLite fallback")
        return _sqlite_upsert_jobs(scraped, now)

    now_iso = now.isoformat(timespec="seconds")
    new_items = []
    errors = 0

    # Build rows list first
    rows_to_process = []
    seen = set()
    for item in scraped:
        source  = item.get("source", "").strip()
        title   = item.get("title", "").strip()
        company = item.get("company", "").strip()
        job_id  = item.get("job_id", "").strip()
        if not title or len(title) < 4:
            continue
        if not job_id:
            job_id = stable_job_id(source, title, company, item.get("link", ""))
        key = (source, job_id)
        if key in seen:
            continue
        seen.add(key)
        rows_to_process.append((source, job_id, title, company, item))

    # --- Step 1: bulk-fetch existing job_ids to avoid N×2 round trips ---
    existing_keys: set = set()
    try:
        all_ids = list(dict.fromkeys(r[1] for r in rows_to_process))
        for i in range(0, len(all_ids), 100):
            res = client.table("jobs").select("source,job_id") \
                .in_("job_id", all_ids[i:i + 100]).execute()
            existing_keys.update((r["source"], r["job_id"]) for r in (res.data or []))
    except Exception as e:
        logger.warning(f"Supabase bulk-fetch check failed ({e}) — falling back to per-row upsert")
        existing_keys = None  # signal: use per-row fallback

    # --- Step 2: upsert rows ---
    inserts = []
    updates = []
    for source, job_id, title, company, item in rows_to_process:
        row = {
            "source":           source,
            "job_id":           job_id,
            "title":            title[:200],
            "company":          company[:200] if company else "NA",
            "link":             item.get("link", ""),
            "posted_date":      item.get("posted_date", ""),
            "ctc":              item.get("ctc", "NA"),
            "match_percent":    item.get("match_percent", 0),
            "claude_score":     item.get("claude_score"),
            "claude_reasoning": item.get("claude_reasoning"),
            "location_query":   item.get("location_query", ""),
            "skills_required":  item.get("skills_required", "NA"),
            "desc_snippet":     item.get("desc_snippet", ""),
            "desc_available":   item.get("desc_available", "No"),
            "opening_priority": item.get("opening_priority", 60),
            "last_seen":        now_iso,
        }
        if existing_keys is None:
            # Per-row fallback path (bulk check failed)
            try:
                ex = client.table("jobs").select("job_id") \
                    .eq("source", source).eq("job_id", job_id).execute()
                if ex.data:
                    client.table("jobs").update(row) \
                        .eq("source", source).eq("job_id", job_id).execute()
                else:
                    row["first_seen"] = now_iso
                    client.table("jobs").insert(row).execute()
                    new_items.append(row)
            except Exception as e:
                errors += 1
                if errors <= 5:
                    logger.warning(f"Supabase upsert error for {title[:50]}: {e}")
                elif errors == 6:
                    logger.warning("Supabase upsert errors suppressed after 5 — check connectivity")
        else:
            if (source, job_id) in existing_keys:
                updates.append((row, source, job_id))
            else:
                row["first_seen"] = now_iso
                inserts.append(row)
                new_items.append(row)

    if existing_keys is not None:
        # Batch inserts (chunks of 100)
        for i in range(0, len(inserts), 100):
            chunk = inserts[i:i + 100]
            if not chunk:
                continue
            try:
                client.table("jobs").insert(chunk).execute()
            except Exception as e:
                errors += len(chunk)
                logger.warning(f"Supabase batch insert failed ({len(chunk)} rows): {e}")
                # Remove from new_items if insert failed
                failed_ids = {r["job_id"] for r in chunk}
                new_items = [r for r in new_items if r.get("job_id") not in failed_ids]

        # Batch updates via upsert with on_conflict (more efficient than per-row UPDATE)
        update_rows = [r for r, _, _ in updates]
        for i in range(0, len(update_rows), 100):
            chunk = update_rows[i:i + 100]
            if not chunk:
                continue
            try:
                client.table("jobs").upsert(
                    chunk, on_conflict="source,job_id"
                ).execute()
            except Exception as e:
                errors += len(chunk)
                logger.warning(f"Supabase batch upsert failed ({len(chunk)} rows): {e}")

    if errors:
        logger.warning(f"Supabase: {errors} upsert errors total — check SUPABASE_URL/key")

    if errors and require_supabase:
        raise RuntimeError("Persistent job writes failed; no report sent.")

    # Mirror to SQLite in local mode so data isn't lost if Supabase had errors
    if errors > 0:
        logger.info("Mirroring scraped jobs to SQLite fallback due to Supabase errors")
        _sqlite_upsert_jobs(scraped, now)

    return new_items


def supabase_get_recent_jobs(
    client: "SupabaseClient",
    hours: int,
    logger: logging.Logger
) -> List[Dict]:
    """Get jobs from last N hours from Supabase. Falls back to SQLite."""
    if not client:
        rows = _sqlite_get_recent_jobs(hours)
        logger.info(f"SQLite fallback: {len(rows)} recent jobs")
        return rows
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    try:
        result = (
            client.table("jobs")
            .select("*")
            .gte("first_seen", cutoff)
            .order("opening_priority", desc=True)
            .order("match_percent", desc=True)
            .execute()
        )
        data = result.data or []
        if not data:
            # Supabase returned empty — check SQLite fallback too
            sqlite_rows = _sqlite_get_recent_jobs(hours)
            if sqlite_rows:
                logger.info(f"Supabase returned 0 recent — using {len(sqlite_rows)} from SQLite fallback")
                return sqlite_rows
        return data
    except Exception as e:
        logger.error(f"Supabase fetch error: {e} — falling back to SQLite")
        return _sqlite_get_recent_jobs(hours)


def supabase_log_metrics(
    client: "SupabaseClient",
    metrics: dict,
    duration_sec: float,
    logger: logging.Logger
):
    """Log run metrics to Supabase run_metrics table."""
    if not client:
        return
    try:
        client.table("run_metrics").insert({
            "jobs_scraped": metrics.get("jobs_scraped", 0),
            "new_jobs":     metrics.get("new_jobs_added", 0),
            "queries_ok":   metrics.get("queries_completed", 0),
            "queries_fail": metrics.get("queries_failed", 0),
            "emails_sent":  metrics.get("emails_sent", 0),
            "duration_sec": round(duration_sec, 2),
            "metadata":     metrics,
        }).execute()
        logger.info("✅ Metrics logged to Supabase")
    except Exception as e:
        logger.warning(f"Failed to log metrics to Supabase: {e}")


def supabase_sync_role_state(
    client: "SupabaseClient",
    role_state_file: str,
    logger: logging.Logger
):
    """Sync role_state.json to Supabase role_state table."""
    if not client or not os.path.exists(role_state_file):
        return
    try:
        with open(role_state_file) as f:
            state = json.load(f)
        for role, info in state.get("paused_roles", {}).items():
            client.table("role_state").upsert({
                "role_name":    role,
                "paused":       True,
                "paused_until": info.get("until"),
                "pause_reason": info.get("reason"),
            }).execute()
        logger.info("✅ role_state synced to Supabase")
    except Exception as e:
        logger.warning(f"role_state sync failed: {e}")


# ═══════════════════════════════════════════════════════════════════════════
#  PRIORITY 5 — CLAUDE API JOB MATCHING
# ═══════════════════════════════════════════════════════════════════════════

def claude_score_jobs_batch(
    jobs: List[Dict],
    candidate_profile: str,
    model: str,
    logger: logging.Logger
) -> List[Dict]:
    """
    Use Claude API to score jobs against candidate profile.
    Returns jobs with claude_score (0-100) and claude_reasoning added.
    """
    if not HAS_ANTHROPIC:
        logger.warning("anthropic library not installed — skipping AI scoring")
        return jobs

    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        logger.warning("ANTHROPIC_API_KEY not set — skipping AI scoring")
        return jobs

    client = anthropic.Anthropic(api_key=api_key)

    job_summaries = []
    for i, job in enumerate(jobs):
        job_summaries.append(
            f"[{i}] Title: {job.get('title','')}\n"
            f"    Company: {job.get('company','')}\n"
            f"    Skills: {job.get('skills_required','')}\n"
            f"    Desc: {(job.get('desc_snippet','') or '')[:300]}"
        )

    prompt = f"""You are a job matching expert. Score each job's fit for this candidate.

CANDIDATE PROFILE:
{candidate_profile.strip()}

JOBS TO SCORE:
{chr(10).join(job_summaries)}

For each job [index], respond ONLY with a JSON array:
[
  {{"index": 0, "score": 85, "reason": "Strong Windows Server + VMware match, ITIL a bonus"}},
  {{"index": 1, "score": 40, "reason": "Partial match, lacks VMware requirement"}},
  ...
]

Rules:
- score 0-100 (100 = perfect fit)
- reason max 15 words
- Include ALL jobs in order
- Return ONLY the JSON array, no other text
"""

    try:
        response = client.messages.create(
            model=model,
            max_tokens=1000,
            messages=[{"role": "user", "content": prompt}]
        )
        raw = re.sub(r"```json|```", "", response.content[0].text.strip()).strip()
        scores = json.loads(raw)

        for entry in scores:
            idx = entry.get("index")
            if idx is not None and 0 <= idx < len(jobs):
                jobs[idx]["claude_score"]     = int(entry.get("score", 0))
                jobs[idx]["claude_reasoning"] = str(entry.get("reason", ""))

        logger.info(f"✅ Claude scored {len(scores)} jobs")

    except json.JSONDecodeError as e:
        logger.warning(f"Claude response JSON parse error: {e}")
    except Exception as e:
        logger.error(f"Claude API error: {e}")

    return jobs


def claude_score_all_jobs(
    scraped: List[Dict],
    config: Config,
    logger: logging.Logger
) -> List[Dict]:
    """Score all scraped jobs using Claude API in batches."""
    if not config.get('claude_matching', 'enabled'):
        return scraped

    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        logger.info("Skipping Claude scoring (ANTHROPIC_API_KEY not set)")
        return scraped

    model        = config.get('claude_matching', 'model', default='claude-haiku-4-5-20251001')
    batch_size   = config.get('claude_matching', 'batch_size', default=10)
    min_desc_len = config.get('claude_matching', 'min_desc_length', default=100)
    profile      = config.get('candidate_profile', default='')

    if not profile:
        logger.warning("candidate_profile is empty in config.yaml — skipping Claude scoring")
        return scraped

    scoreable  = [j for j in scraped if len(j.get('desc_snippet') or '') >= min_desc_len]
    unscorable = [j for j in scraped if j not in scoreable]

    logger.info(f"Claude scoring {len(scoreable)} jobs (skipping {len(unscorable)} short/no desc)")

    scored = []
    for i in range(0, len(scoreable), batch_size):
        batch = scoreable[i:i + batch_size]
        logger.info(f"  Batch {i//batch_size + 1}/{(len(scoreable)-1)//batch_size + 1} ({len(batch)} jobs)...")
        batch = claude_score_jobs_batch(batch, profile, model, logger)
        scored.extend(batch)
        if i + batch_size < len(scoreable):
            time.sleep(1)

    return scored + unscorable


def claude_weekly_summary(
    recent_jobs: List[Dict],
    config: Config,
    logger: logging.Logger
) -> str:
    """
    Generate a weekly market insights summary using Claude.
    Returns HTML string to embed in email.
    """
    if not HAS_ANTHROPIC or not os.getenv("ANTHROPIC_API_KEY"):
        return ""
    if not recent_jobs:
        return ""

    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

    companies  = Counter(j.get('company', '') for j in recent_jobs).most_common(10)
    skills_all = []
    for j in recent_jobs:
        skills_all.extend((j.get('skills_required') or '').split(','))
    top_skills = Counter(s.strip() for s in skills_all if s.strip()).most_common(10)
    locations  = Counter(j.get('location_query', '') for j in recent_jobs).most_common(5)
    avg_match  = sum(j.get('match_percent', 0) for j in recent_jobs) / max(len(recent_jobs), 1)

    # Derive role mix for richer subject line
    role_label = _derive_role_label(config)

    prompt = f"""Analyze this {role_label} job market data and give 3 key insights in 2-3 sentences each.

Data:
- Total jobs this week: {len(recent_jobs)}
- Average match score: {avg_match:.0f}%
- Top hiring companies: {[c[0] for c in companies[:5]]}
- Most demanded skills: {[s[0] for s in top_skills[:8]]}
- Active locations: {[l[0] for l in locations]}

Format as JSON:
{{"insights": ["insight 1", "insight 2", "insight 3"], "action": "one actionable tip for the candidate"}}
Return ONLY the JSON.
"""
    try:
        resp = client.messages.create(
            model='claude-haiku-4-5-20251001',
            max_tokens=500,
            messages=[{"role": "user", "content": prompt}]
        )
        raw  = re.sub(r"```json|```", "", resp.content[0].text).strip()
        data = json.loads(raw)

        insights_html = "".join(
            f"<li style='margin:8px 0;color:#34495e;'>{i}</li>"
            for i in data.get('insights', [])
        )
        action = data.get('action', '')

        return f"""
        <div style='background:linear-gradient(135deg,#e8f5e9,#c8e6c9);padding:20px;border-radius:12px;
                    border-left:5px solid #4caf50;margin:20px 0;'>
            <h3 style='color:#2e7d32;margin:0 0 12px 0;'>🤖 Claude Market Insights</h3>
            <ul style='margin:0;padding-left:20px;'>{insights_html}</ul>
            <div style='margin-top:12px;padding:10px;background:white;border-radius:8px;'>
                <strong style='color:#1b5e20;'>💡 Action:</strong>
                <span style='color:#2e7d32;'> {action}</span>
            </div>
        </div>
        """
    except Exception as e:
        logger.warning(f"Weekly summary generation failed: {e}")
        return ""


def _derive_role_label(config: Config) -> str:
    """Build a short label from active roles for log/email subject lines."""
    roles = config.get('roles', default=[])
    has_win = any(re.search(r'windows|wintel|server', r, re.I) for r in roles)
    has_vm  = any(re.search(r'vmware|vsphere|virtualiz', r, re.I) for r in roles)
    if has_win and has_vm:
        return "Windows/VMware Infrastructure"
    elif has_win:
        return "Windows Infrastructure"
    elif has_vm:
        return "VMware Infrastructure"
    return "Infrastructure"


# ── Fallback email for when email_report_v3.py is absent ─────────────────────

def _fallback_send_email(
    new_items: List[Dict], recent_items: List[Dict],
    last_run: datetime, run_now: datetime,
    log_file: str, config: Config, logger: logging.Logger,
    claude_insights_html: str = "",
):
    """Minimal plain-table email — used only if email_report_v3.py is missing."""
    EMAIL_USER  = os.getenv("EMAIL_USER", "")
    EMAIL_PASS  = os.getenv("EMAIL_PASS", "")
    EMAIL_TO    = os.getenv("EMAIL_TO", "")
    SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    SMTP_PORT   = int(os.getenv("SMTP_PORT", "587"))

    role_label = _derive_role_label(config)
    n_top  = sum(1 for j in new_items if (j.get("claude_score") or j.get("opening_priority", 0)) >= 75)
    n_good = sum(1 for j in new_items if 50 <= (j.get("claude_score") or j.get("opening_priority", 0)) < 75)

    rows_html = ""
    for r in sorted(new_items, key=lambda x: -(x.get("claude_score") or x.get("opening_priority", 0))):
        link = r.get("link", "")
        apply_btn = f'<a href="{link}">Apply</a>' if link else "—"
        rows_html += (
            f"<tr><td>{r.get('claude_score') or r.get('match_percent','')}</td>"
            f"<td>{r.get('title','')}</td><td>{r.get('company','')}</td>"
            f"<td>{r.get('location_query','')}</td><td>{r.get('ctc','')}</td>"
            f"<td>{apply_btn}</td></tr>"
        )

    html = f"""<!DOCTYPE html><html><body>
    <h2>📧 Job Intelligence Report — {run_now.strftime('%d-%b-%Y')}</h2>
    {claude_insights_html}
    <h3>🆕 New Jobs ({len(new_items)})</h3>
    <table border="1" cellpadding="6"><tr>
      <th>Score</th><th>Title</th><th>Company</th>
      <th>Location</th><th>CTC</th><th>Link</th>
    </tr>{rows_html}</table>
    <p style="color:#aaa;font-size:11px;">Job Intelligence v3.0 fallback email</p>
    </body></html>"""

    msg = MIMEMultipart("alternative")
    msg["Subject"] = (
        f"Job Report: {len(new_items)} New {role_label} | "
        f"🔥{n_top} Top ⭐{n_good} Good — {run_now.strftime('%d-%b-%Y')}"
    )
    msg["From"] = EMAIL_USER
    msg["To"]   = EMAIL_TO
    msg.attach(MIMEText(html, "html"))

    with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
        server.starttls()
        server.login(EMAIL_USER, EMAIL_PASS)
        server.send_message(msg)

    logger.info(f"✅ Fallback email sent to {sanitize_for_logging(EMAIL_TO)}")


# ═══════════════════════════════════════════════════════════════════════════
#  MATCHING & FILTERING
# ═══════════════════════════════════════════════════════════════════════════

MATCH_BUCKETS = [
    ("Windows/AD", 30, [
        r"\bwindows\s*server\b", r"\bserver\s*20(12|16|19|22)\b",
        r"\bactive\s*directory\b", r"\bad\s*ds\b", r"\bgpo\b",
        r"\bgroup\s*policy\b", r"\bdns\b", r"\bdhcp\b",
        r"\bwsus\b", r"\bpatch(ing)?\b", r"\bwintel\b",
    ]),
    ("VMware", 30, [
        r"\bvmware\b", r"\bvsphere\b", r"\bvcenter\b", r"\besxi\b",
        r"\bvrops\b", r"\bvrealize\s*operations\b", r"\bnsx\b",
        r"\bdrs\b", r"\bhorizon\b", r"\bvdi\b", r"\bvirtual\s*desktop\b",
    ]),
    ("NetApp & Backup", 20, [
        r"\bnetapp\b", r"\bontap\b", r"\bbackup\b", r"\bveeam\b",
        r"\bcommvault\b", r"\bstorage\b", r"\bsnapshot\b", r"\brecovery\b",
        r"\bveritas\b", r"\bnetbackup\b",
    ]),
    ("O365 & Cloud", 20, [
        r"\bo365\b", r"\boffice\s*365\b", r"\bexchange\b", r"\bsharepoint\b",
        r"\bteams\b", r"\bazure\s*ad\b", r"\bentra\b", r"\bm365\b", r"\bmicrosoft\s*365\b",
    ]),
]

SKILL_PATTERNS = [
    (r"\bwindows\s*server\b", "Windows Server"), (r"\bactive\s*directory\b", "Active Directory"),
    (r"\bgpo\b|\bgroup\s*policy\b", "Group Policy"), (r"\bdns\b", "DNS"),
    (r"\bdhcp\b", "DHCP"), (r"\bwintel\b", "Wintel"), (r"\bpatch(ing)?\b", "Patching"),
    (r"\bpowershell\b", "PowerShell"), (r"\bvmware\b", "VMware"),
    (r"\bvsphere\b", "vSphere"), (r"\bvcenter\b", "vCenter"), (r"\besxi\b", "ESXi"),
    (r"\bhorizon\b", "VMware Horizon"), (r"\bvdi\b", "VDI"), (r"\bnetapp\b|\bontap\b", "NetApp"),
    (r"\bbackup\b|\bveeam\b|\bcommvault\b", "Backup & Recovery"), (r"\bo365\b|\boffice\s*365\b|\bm365\b", "Office 365"),
    (r"\bexchange\b", "Exchange Online"), (r"\bservicenow\b", "ServiceNow"), (r"\bitil\b", "ITIL"),
]

BLOCK_TITLE_REGEX = re.compile(
    r"\b(angular|java\s*developer|react|node(?:\.js)?\s*developer|frontend|front-end|"
    r"full\s*stack\s*developer|sde|software\s*development|"
    r"golang|python\s*developer|dotnet\s*developer|\.net\s*developer|kotlin|android|ios|"
    r"ui\s*developer|backend\s*developer|web\s*developer)\b", re.I
)
LINUX_BLOCK   = re.compile(r"\b(linux|unix|rhel|redhat|ubuntu|centos|suse|debian|aix|solaris)\b", re.I)
NETWORK_BLOCK = re.compile(r"\b(network\s*engineer|network\s*admin|routing|switching|cisco|ccna|ccnp|bgp|ospf|firewall|fortinet|palo\s*alto)\b", re.I)
WINDOWS_REQUIRED = re.compile(r"\b(windows\s*server|microsoft\s*windows|server\s*20\d{2}|wintel)\b", re.I)
VMWARE_REQUIRED  = re.compile(r"\b(vmware|vsphere|vcenter|esxi|horizon|vdi)\b", re.I)
NETAPP_REQUIRED  = re.compile(r"\b(netapp|ontap|backup|veeam|commvault|netbackup)\b", re.I)
O365_REQUIRED    = re.compile(r"\b(o365|office\s*365|m365|microsoft\s*365|exchange|sharepoint|teams)\b", re.I)


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()

def is_blocked_title(title: str) -> bool:
    return bool(BLOCK_TITLE_REGEX.search(title or ""))

def is_relevant_windows_or_vmware(title: str, desc: str) -> bool:
    t, d = title or "", desc or ""
    if LINUX_BLOCK.search(t) or NETWORK_BLOCK.search(t):
        return False
    combined = f"{t} {d}".lower()
    if WINDOWS_REQUIRED.search(combined) or VMWARE_REQUIRED.search(combined) or NETAPP_REQUIRED.search(combined) or O365_REQUIRED.search(combined):
        return True
    for kw in [r'\bsystem\s+(admin|engineer|analyst)\b', r'\binfrastructure\s+engineer\b',
                r'\bit\s+engineer\b', r'\bserver\s+admin', r'\bvirtualization\b', r'\bdatacenter\b',
                r'\bbackup\b', r'\bstorage\b', r'\bcloud\s+administrator\b']:
        if re.search(kw, combined, re.IGNORECASE):
            return True
    return False

def bucket_match_percent(title: str, desc: str) -> int:
    blob = normalize_text(f"{title} {desc}")
    if not blob:
        return 0
    total_weight = sum(w for _, w, _ in MATCH_BUCKETS)
    scored = sum(w for _, w, patterns in MATCH_BUCKETS if any(re.search(p, blob) for p in patterns))
    return int(round((scored / total_weight) * 100)) if total_weight else 0

def extract_skills(desc: str) -> str:
    blob = normalize_text(desc or "")
    if not blob:
        return "NA"
    found, seen = [], set()
    for pattern, label in SKILL_PATTERNS:
        if re.search(pattern, blob) and label not in seen:
            seen.add(label)
            found.append(label)
    return ", ".join(found[:15]) if found else "NA"

def stable_job_id(source: str, title: str, company: str, link: str) -> str:
    return hashlib.sha256(f"{source}|{title}|{company}|{link}".encode()).hexdigest()[:16]

def parse_iso_datetime(s) -> Optional[datetime]:
    if s is None:
        return None
    if isinstance(s, datetime):
        return s if s.tzinfo else s.replace(tzinfo=timezone.utc)
    if isinstance(s, date) and not isinstance(s, datetime):
        return datetime.combine(s, datetime.min.time()).replace(tzinfo=timezone.utc)
    s = str(s).strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None

def compute_freshness(posted_date: str, first_seen: str) -> str:
    dt = parse_iso_datetime(posted_date) or parse_iso_datetime(first_seen)
    if not dt:
        return "NA"
    now = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = now - dt
    days  = max(0, int(delta.total_seconds() // 86400))
    hours = max(0, int(delta.total_seconds() // 3600))
    return f"{days}d ago" if days >= 1 else f"{hours}h ago"

def html_escape(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def safe_val(val: str, default: str = "NA") -> str:
    val = (val or "").strip()
    return val if val else default

def validate_email(email: str) -> bool:
    return bool(re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email))

def sanitize_for_logging(text: str) -> str:
    if not text:
        return text
    text = re.sub(r'[\w\.-]+@[\w\.-]+\.\w+', '[EMAIL]', text)
    text = re.sub(r'[a-zA-Z0-9]{32,}', '[TOKEN]', text)
    return text

def validate_environment() -> bool:
    missing = [v for v in ['EMAIL_USER', 'EMAIL_PASS', 'EMAIL_TO'] if not os.getenv(v)]
    if missing:
        return False
    return validate_email(os.getenv('EMAIL_TO', ''))


# ═══════════════════════════════════════════════════════════════════════════
#  ROLE STATE — auto-resume paused roles
# ═══════════════════════════════════════════════════════════════════════════

def load_role_state() -> dict:
    if not os.path.exists(ROLE_STATE_FILE):
        return {"paused_roles": {}}
    with open(ROLE_STATE_FILE) as f:
        return json.load(f)

def save_role_state(state: dict):
    with open(ROLE_STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

def get_active_roles(all_roles: List[str], config: Config) -> List[str]:
    """
    Filter out roles that are currently paused. Auto-resume expired pauses.
    Pausing is controlled externally (e.g. analytics pipeline) using
    filtering.role_pause_threshold and filtering.role_pause_window_days
    from config.yaml. See role_state.json for current state.
    """
    state  = load_role_state()
    paused = state.get("paused_roles", {})
    today  = date.today().isoformat()
    changed = False

    for role in list(paused.keys()):
        until = paused[role].get("until", "")
        if until and until <= today:
            del paused[role]
            changed = True

    if changed:
        state["paused_roles"] = paused
        save_role_state(state)

    active  = [r for r in all_roles if r not in paused]
    skipped = [r for r in all_roles if r in paused]
    if skipped:
        print(f"⏸️  Paused roles (auto-skipping): {skipped}")
    return active


# ═══════════════════════════════════════════════════════════════════════════
#  CACHING
# ═══════════════════════════════════════════════════════════════════════════

def get_cache_key(role: str, location: str, site: str) -> str:
    return hashlib.md5(f"{role}|{location}|{site}".encode()).hexdigest()

def get_cached_results(role: str, location: str, site: str, ttl_hours: int = 6) -> Optional[List[Dict]]:
    cache_file = Path(CACHE_DIR) / f"{get_cache_key(role, location, site)}.pkl"
    if not cache_file.exists():
        return None
    if time.time() - cache_file.stat().st_mtime > ttl_hours * 3600:
        return None
    try:
        with open(cache_file, 'rb') as f:
            return pickle.load(f)
    except Exception:
        return None

def save_to_cache(role: str, location: str, site: str, results: List[Dict]):
    os.makedirs(CACHE_DIR, exist_ok=True)
    try:
        with open(Path(CACHE_DIR) / f"{get_cache_key(role, location, site)}.pkl", 'wb') as f:
            pickle.dump(results, f)
    except Exception:
        pass


# ═══════════════════════════════════════════════════════════════════════════
#  LAST RUN
# ═══════════════════════════════════════════════════════════════════════════

def load_last_run() -> datetime:
    if not os.path.isfile(LAST_RUN_FILE):
        return datetime.now(timezone.utc) - timedelta(days=1)
    try:
        with open(LAST_RUN_FILE) as f:
            obj = json.load(f)
        dt = datetime.fromisoformat(obj.get("last_run", ""))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return datetime.now(timezone.utc) - timedelta(days=1)

def save_last_run(ts: datetime):
    with open(LAST_RUN_FILE, "w") as f:
        json.dump({"last_run": ts.isoformat(timespec="seconds")}, f, indent=2)


# ═══════════════════════════════════════════════════════════════════════════
#  JOBSPY INTEGRATION
# ═══════════════════════════════════════════════════════════════════════════

def process_jobspy_results(rows: List[Dict], site: str, location: str, config: Config) -> List[Dict]:
    out = []
    days_old          = config.get('scraping', 'days_old', default=7)
    min_match         = config.get('filtering', 'min_match_percent', default=25)
    company_blacklist = config.get('company_blacklist', default=[])
    company_whitelist = config.get('company_whitelist', default=[])
    cutoff_date       = datetime.now(timezone.utc) - timedelta(days=days_old)

    for r in rows:
        title      = (r.get("title") or r.get("job_title") or "").strip()
        company    = (r.get("company") or r.get("company_name") or "").strip()
        link       = (r.get("job_url") or r.get("url") or r.get("link") or "").strip()
        posted_raw = r.get("date_posted") or r.get("posted_date") or ""
        posted     = str(posted_raw).strip() if posted_raw else ""
        desc       = (r.get("description") or "").strip()

        if company_blacklist and company in company_blacklist:
            continue
        if posted:
            posted_dt = parse_iso_datetime(posted)
            if posted_dt and posted_dt < cutoff_date:
                continue
        if not title or len(title) < 3:
            continue
        if config.get("portal_sources", "l2_wintel_only", default=False):
            actual_location = str(r.get("location") or "").strip()
            if not suitable(title, desc, actual_location):
                continue
        if is_blocked_title(title):
            continue
        if not (is_relevant_windows_or_vmware(title, desc) or
                (config.get("portal_sources", "l2_wintel_only", default=False) and WIN.search(title))):
            continue

        match_pct = (l2_keyword_coverage(title, desc)
                     if config.get("portal_sources", "l2_wintel_only", default=False)
                     else bucket_match_percent(title, desc))
        if match_pct < min_match:
            continue

        job_id = (r.get("id") or r.get("job_id") or "").strip() or stable_job_id(site, title, company, link)
        ctc    = str(r.get("salary") or r.get("compensation") or "").strip() or "NA"

        pri = 60
        if WINDOWS_REQUIRED.search(title) or WINDOWS_REQUIRED.search(desc):
            pri += 5
        if VMWARE_REQUIRED.search(title) or VMWARE_REQUIRED.search(desc):
            pri += 5
        if NETAPP_REQUIRED.search(title) or NETAPP_REQUIRED.search(desc):
            pri += 10
        if O365_REQUIRED.search(title) or O365_REQUIRED.search(desc):
            pri += 10
        if company_whitelist and company in company_whitelist:
            pri += 15
        pri = min(95, pri)

        out.append({
            "source":           f"JobSpy-{site}",
            "job_id":           job_id,
            "title":            title[:200],
            "company":          company[:200] if company else "NA",
            "link":             link,
            "posted_date":      posted,
            "ctc":              ctc,
            "match_percent":    match_pct,
            "location_query":   location,
            "skills_required":  extract_skills(desc),
            "desc_snippet":     desc[:500] if desc else "",
            "desc_available":   "Yes" if desc else "No",
            "opening_priority": pri,
            "claude_score":     None,
            "claude_reasoning": None,
        })

    return out


def jobspy_fetch(role: str, location: str, site: str, config: Config, logger: logging.Logger) -> List[Dict]:
    if config.get('cache', 'enabled'):
        cached = get_cached_results(role, location, site, config.get('cache', 'ttl_hours', default=6))
        if cached is not None:
            logger.debug(f"Using cached results for {site}/{role}/{location}")
            return cached

    try:
        from jobspy import scrape_jobs
    except ImportError:
        logger.error("JobSpy not installed — pip install python-jobspy")
        return []

    max_retries = config.get('scraping', 'max_retries', default=3)
    retry_delay = config.get('scraping', 'retry_delay_base', default=5)

    for attempt in range(max_retries):
        try:
            if attempt > 0:
                extra_delay = (2 ** attempt) * 3
                logger.info(f"Adding {extra_delay}s delay before retry attempt {attempt + 1}")
                time.sleep(extra_delay)

            df = scrape_jobs(
                site_name=site, search_term=role, location=location,
                results_wanted=config.get('scraping', 'results_per_query', default=40),
                country_indeed="India",
            )
            if df is None or len(df) == 0:
                logger.debug(f"JobSpy {site}: 0 results for {role} / {location}")
                return []

            try:
                rows = df.to_dict(orient="records")
            except Exception:
                rows = [dict(r) for _, r in df.iterrows()]

            out = process_jobspy_results(rows, site, location, config)
            if config.get('cache', 'enabled'):
                save_to_cache(role, location, site, out)
            if out:
                logger.info(f"JobSpy {site}: {len(out)} relevant jobs for {role} / {location}")
            return out

        except TypeError:
            # Indeed (and occasionally other sites) raises TypeError when
            # country_indeed is not accepted by this version of JobSpy.
            # Retry without the country parameter so Indeed still works.
            logger.warning(f"TypeError on {site}/{role}/{location} — retrying without country_indeed")
            try:
                df = scrape_jobs(
                    site_name=site, search_term=role, location=location,
                    results_wanted=config.get('scraping', 'results_per_query', default=40),
                )
                if df is None or len(df) == 0:
                    return []

                try:
                    rows = df.to_dict(orient="records")
                except Exception:
                    rows = [dict(r) for _, r in df.iterrows()]

                out = process_jobspy_results(rows, site, location, config)
                if config.get('cache', 'enabled'):
                    save_to_cache(role, location, site, out)
                if out:
                    logger.info(f"JobSpy {site} (no country): {len(out)} relevant jobs for {role} / {location}")
                return out

            except Exception as e:
                if attempt < max_retries - 1:
                    wait = (2 ** attempt) * retry_delay
                    logger.warning(f"Retry {attempt+1}/{max_retries} in {wait}s: {sanitize_for_logging(str(e))}")
                    time.sleep(wait)
                else:
                    logger.error(f"All retries failed {site}/{role}/{location}: {sanitize_for_logging(str(e))}")
                    return []

        except Exception as e:
            if attempt < max_retries - 1:
                wait = (2 ** attempt) * retry_delay
                logger.warning(f"Retry {attempt+1}/{max_retries} in {wait}s: {sanitize_for_logging(str(e))}")
                time.sleep(wait)
            else:
                logger.error(f"All retries failed {site}/{role}/{location}: {sanitize_for_logging(str(e))}")
                return []
    return []


def run_jobspy_parallel(
    roles: List[str], locations: List[str], sites: List[str],
    config: Config, logger: logging.Logger, metrics: Counter
) -> List[Dict]:
    queries     = [(r, l, s) for r in roles for l in locations for s in sites]
    total       = len(queries)
    concurrency = config.get('scraping', 'concurrency', default=6)
    delay_min   = config.get('scraping', 'batch_delay_min', default=12)
    delay_max   = config.get('scraping', 'batch_delay_max', default=18)

    logger.info(f"🚀 Starting scrape: {total} queries ({len(roles)} roles × {len(locations)} locs × {len(sites)} sites)")
    scraped_all = []

    for i in range(0, total, concurrency):
        batch = queries[i:i + concurrency]
        with ThreadPoolExecutor(max_workers=concurrency) as ex:
            futures = {ex.submit(jobspy_fetch, r, l, s, config, logger): (r, l, s) for r, l, s in batch}
            for fut in as_completed(futures):
                try:
                    res = fut.result()
                    if res:
                        scraped_all.extend(res)
                        metrics['jobs_scraped'] += len(res)
                    metrics['queries_completed'] += 1
                except Exception as e:
                    logger.error(f"Query failed: {sanitize_for_logging(str(e))}")
                    metrics['queries_failed'] += 1

        if i + concurrency < total:
            time.sleep(random.randint(delay_min, delay_max))

    logger.info(f"✅ Scraping done: {len(scraped_all)} jobs found")
    return scraped_all


# ═══════════════════════════════════════════════════════════════════════════
#  CLI
# ═══════════════════════════════════════════════════════════════════════════

def parse_args():
    p = argparse.ArgumentParser(description='Job Intelligence v3.0')
    p.add_argument('--config',      type=str,    help='Path to config.yaml')
    p.add_argument('--roles',       nargs='+',   help='Override job roles to search')
    p.add_argument('--locations',   nargs='+',   help='Override locations to search')
    p.add_argument('--days',        type=int,    help='Lookback days for job postings')
    p.add_argument('--concurrency', type=int,    help='Parallel scraping workers')
    p.add_argument('--portal-only', action='store_true', help='Only use official portal feeds and configured alerts')
    p.add_argument('--no-email',    action='store_true', help='Skip sending email report')
    p.add_argument('--no-cache',    action='store_true', help='Disable response caching')
    p.add_argument('--no-claude',   action='store_true', help='Skip Claude AI scoring')
    p.add_argument('--test',        action='store_true', help='Test mode: 1 role × 1 loc × 1 site')
    p.add_argument('--verbose',     action='store_true', help='Enable DEBUG logging')
    p.add_argument('--export-json', type=str,    help='Export results to JSON file')
    p.add_argument('--github-state', action='store_true',
                   help='Restore and publish SQLite job history on the private GitHub state branch')
    p.add_argument('--require-supabase', action='store_true',
                   help='Stop before sending a report if persistent storage is unavailable')
    return p.parse_args()


# ═══════════════════════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════════════════════

def main():
    args   = parse_args()
    config = Config(args.config)

    # ── CLI overrides ──────────────────────────────────────────────────────
    if args.roles:       config.config['roles'] = args.roles
    if args.locations:   config.config['locations'] = args.locations
    if args.days:        config.config['scraping']['days_old'] = args.days
    if args.concurrency: config.config['scraping']['concurrency'] = args.concurrency
    if args.no_cache:    config.config['cache']['enabled'] = False
    if args.no_claude:   config.config['claude_matching']['enabled'] = False

    # ── Setup dirs & logging ───────────────────────────────────────────────
    for d in (DATA_DIR, LOGS_DIR):
        os.makedirs(d, exist_ok=True)
    log_file = os.path.join(LOGS_DIR, f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log")
    logger   = setup_logging(log_file)
    if args.verbose:
        logger.setLevel(logging.DEBUG)

    start_time = time.time()
    metrics    = Counter()

    logger.info("╔══════════════════════════════════════════════════╗")
    logger.info("║     JOB INTELLIGENCE v3.0  (Upgraded)            ║")
    logger.info("╚══════════════════════════════════════════════════╝")

    github_state = None
    if args.github_state:
        if args.require_supabase:
            raise SystemExit("Select only one persistent storage backend")
        if not args.no_email and not validate_environment():
            raise SystemExit("Email configuration failed; digest state was not changed")
        github_state = GitHubDigestState(SQLITE_DB_FILE)
        restored = github_state.restore()
        logger.info("GitHub job history: %s", "restored" if restored else "first run")

    # ── Supabase (Priority 1) ──────────────────────────────────────────────
    _supa_url = (os.getenv("SUPABASE_URL") or "").strip()
    _supa_key = (os.getenv("SUPABASE_SERVICE_KEY") or "").strip()
    if not github_state and (not _supa_url or not _supa_key):
        logger.warning("SUPABASE_URL or SUPABASE_SERVICE_KEY not set — using SQLite fallback")
    elif not github_state and not _validate_supabase_url(_supa_url):
        logger.warning(
            "Supabase host unreachable (DNS). Check SUPABASE_URL secret value. "
            "Using SQLite fallback for this run."
        )
    supabase = None if github_state else get_supabase_client()
    if args.require_supabase:
        try:
            if supabase is None:
                raise RuntimeError('No Supabase client')
            supabase.table('jobs').select('job_id').limit(1).execute()
        except Exception:
            logger.error('Persistent job storage unavailable. Check Supabase secrets and schema; no report sent.')
            raise SystemExit(1) from None
    if supabase:
        logger.info("Supabase connected OK")
        supabase_sync_role_state(supabase, ROLE_STATE_FILE, logger)
    elif not github_state:
        logger.warning("Running with SQLite fallback — jobs saved to job_data/jobs_fallback.db")

    # ── Times & roles ──────────────────────────────────────────────────────
    last_run     = load_last_run()
    run_now      = datetime.now(timezone.utc)
    all_roles    = config.get('roles', default=[])
    active_roles = get_active_roles(all_roles, config)
    locations    = config.get('locations', default=[])
    sites        = config.get('jobspy_sites', default=[])
    role_label   = _derive_role_label(config)

    logger.info(f"Last run : {last_run.strftime('%d-%b-%Y %I:%M %p')}")
    logger.info(f"Role mix : {role_label}")
    logger.info(f"Roles    : {active_roles}")

    if args.test:
        logger.info("🧪 TEST MODE: 1 role × 1 location × 1 site")
        active_roles = active_roles[:1]
        locations    = locations[:1]
        sites        = sites[:1]

    # ── SCRAPE ─────────────────────────────────────────────────────────────
    scraped_all = [] if args.portal_only else run_jobspy_parallel(active_roles, locations, sites, config, logger, metrics)
    if args.portal_only or (not args.test and config.get("portal_sources", "enabled", default=False)):
        from itertools import chain
        def portal_link_key(link):
            return clean_link(link) or ats_posting_link(link)

        seen_links = {portal_link_key(j.get("link")) for j in scraped_all}
        seen_links.discard("")
        for portal, row, location in chain(collect_feeds(logger), collect_alerts(logger, config.get("scraping", "days_old", default=7))):
            link = row["job_url"]
            key = portal_link_key(link)
            if not key and not link and portal == "naukri" and row.get("id", "").startswith("naukri-review-"):
                key = row["id"]
            if not key or key in seen_links:
                continue
            normalized = process_jobspy_results([row], portal, location, config)
            if normalized:
                item = normalized[0]
                item["source"] = f"Portal-{portal}"
                if not row.get("description"):
                    item["opening_priority"] = min(item["opening_priority"], 55)
                scraped_all.append(item)
                seen_links.add(key)

    # ── PRIORITY 5: CLAUDE AI SCORING ──────────────────────────────────────
    if scraped_all:
        logger.info("🤖 Running Claude AI job matching...")
        scraped_all = claude_score_all_jobs(scraped_all, config, logger)

    # ── PRIORITY 1: SUPABASE UPSERT ────────────────────────────────────────
    if supabase:
        new_items    = supabase_upsert_jobs(supabase, scraped_all, run_now, logger,
                                            require_supabase=args.require_supabase)
        recent_items = supabase_get_recent_jobs(
            supabase,
            config.get('email', 'recent_window_hours', default=72),
            logger
        )
        logger.info(f"Supabase: {len(new_items)} new, {len(recent_items)} recent")
    else:
        # Supabase unavailable — use SQLite fallback
        new_items    = _sqlite_upsert_jobs(scraped_all, run_now)
        recent_items = _sqlite_get_recent_jobs(
            config.get('email', 'recent_window_hours', default=72)
        )
        # If SQLite also has nothing (first run), use scraped_all so email still works
        if not recent_items:
            recent_items = scraped_all
        logger.info("%s: %d new, %d recent", "GitHub-backed SQLite" if github_state else "SQLite fallback",
                    len(new_items), len(recent_items))

    if github_state:
        # Save first so a lost runner or a failed DB push cannot send a repeat.
        github_state.publish()
        logger.info("GitHub job history saved before email")

    metrics['new_jobs_added'] = len(new_items)
    metrics['jobs_scraped']   = len(scraped_all)

    # ── EXPORT JSON ────────────────────────────────────────────────────────
    if args.export_json:
        with open(args.export_json, 'w') as f:
            json.dump({'new_jobs': new_items, 'recent_jobs': recent_items}, f, indent=2, default=str)
        logger.info(f"Exported to {args.export_json}")

    # ── EMAIL ──────────────────────────────────────────────────────────────
    if not args.no_email and config.get('notifications', 'email_enabled') and validate_environment():
        try:
            # Generate Claude market insights separately so it can be
            # passed cleanly to either email module
            claude_insights_html = claude_weekly_summary(recent_items, config, logger)

            if HAS_EMAIL_REPORT_V3:
                # ✅ Rich email with tier filters, location groups, interactive report
                send_email_report(
                    new_items, recent_items,
                    last_run, run_now,
                    log_file, config, logger,
                    claude_insights_html=claude_insights_html,
                )
            else:
                # Fallback: simple table email
                _fallback_send_email(
                    new_items, recent_items,
                    last_run, run_now,
                    log_file, config, logger,
                    claude_insights_html=claude_insights_html,
                )

            metrics['emails_sent'] = 1
        except Exception as e:
            logger.error(f"Email failed: {sanitize_for_logging(str(e))}")
            if github_state:
                return 1

    # ── LOG METRICS TO SUPABASE ────────────────────────────────────────────
    duration = time.time() - start_time
    if supabase:
        supabase_log_metrics(supabase, dict(metrics), duration, logger)

    # Save local metrics fallback
    try:
        with open(METRICS_FILE, "w") as f:
            json.dump({**dict(metrics), "duration_sec": round(duration, 2),
                       "run_at": run_now.isoformat()}, f, indent=2)
    except Exception:
        pass

    save_last_run(run_now)

    logger.info(
        f"✅ Done in {duration:.1f}s | "
        f"{metrics['jobs_scraped']} scraped, "
        f"{metrics['new_jobs_added']} new"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n⚠️  Interrupted")
        sys.exit(1)
    except Exception as e:
        logging.critical(f"Fatal: {sanitize_for_logging(str(e))}", exc_info=True)
        sys.exit(1)
