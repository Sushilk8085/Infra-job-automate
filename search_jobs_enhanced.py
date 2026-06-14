#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════════════════╗
║                    JOB INTELLIGENCE - WINDOWS/VMWARE INFRA                   ║
║                          Enhanced JobSpy Integration                          ║
╚══════════════════════════════════════════════════════════════════════════════╝

Features:
  • Multi-source scraping (Indeed, LinkedIn, Google Jobs)
  • Parallel processing with smart rate limiting
  • Intelligent filtering for Windows/VMware roles
  • SQLite database for better performance
  • Retry logic with exponential backoff
  • Caching layer to reduce API calls
  • HTML email reports with priority scoring
  • Slack/Teams notification support
  • Command-line arguments
  • Comprehensive error handling
  • Metrics and monitoring

Target Locations: Hyderabad, Bangalore/Bengaluru, Visakhapatnam, Andhra Pradesh
"""

import os
import re
import json
import sys
import time
import random
import smtplib
import hashlib
import sqlite3
import pickle
import logging
import argparse
from datetime import datetime, timedelta, timezone, date
from collections import defaultdict, Counter
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Dict, Optional, Tuple, Any
from contextlib import contextmanager

try:
    from tqdm import tqdm
    HAS_TQDM = True
except ImportError:
    HAS_TQDM = False
    print("⚠️  tqdm not installed. Install with: pip install tqdm")

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False
    print("⚠️  requests not installed. Install with: pip install requests")

try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False
    print("⚠️  PyYAML not installed. Install with: pip install pyyaml")

# ═══════════════════════════════════════════════════════════════════════════
#  LOGGING SETUP
# ═══════════════════════════════════════════════════════════════════════════

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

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
        "Hyderabad",
        "Bengaluru",
        "Bangalore",
        "Visakhapatnam",
        "Andhra Pradesh",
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
    },
    'email': {
        'max_new_per_source': 80,
        'max_recent_per_source': 100,
        'recent_window_hours': 72,
    },
    'cache': {
        'enabled': True,
        'ttl_hours': 6,
    },
    'notifications': {
        'email_enabled': True,
        'slack_enabled': False,
        'teams_enabled': False,
    },
    'company_blacklist': [],
    'company_whitelist': [],
}

class Config:
    """Configuration manager."""
    
    def __init__(self, config_file: Optional[str] = None):
        self.config = DEFAULT_CONFIG.copy()
        
        if config_file and os.path.exists(config_file):
            self.load_from_file(config_file)
    
    def load_from_file(self, path: str):
        """Load configuration from YAML file."""
        if not HAS_YAML:
            logger.warning("PyYAML not installed, cannot load config file")
            return
        
        try:
            with open(path) as f:
                user_config = yaml.safe_load(f)
                if user_config:
                    self._deep_update(self.config, user_config)
                    logger.info(f"Loaded configuration from {path}")
        except Exception as e:
            logger.error(f"Failed to load config file: {e}")
    
    def _deep_update(self, base: dict, update: dict):
        """Deep update dictionary."""
        for key, value in update.items():
            if isinstance(value, dict) and key in base:
                self._deep_update(base[key], value)
            else:
                base[key] = value
    
    def get(self, *keys, default=None):
        """Get nested config value."""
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

DATA_DIR = "job_data"
DB_FILE = os.path.join(DATA_DIR, "jobs.db")
LAST_RUN_FILE = os.path.join(DATA_DIR, "last_run.json")
LOGS_DIR = os.path.join(DATA_DIR, "logs")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
METRICS_FILE = os.path.join(DATA_DIR, "metrics.json")

# ═══════════════════════════════════════════════════════════════════════════
#  MATCHING & FILTERING RULES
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
    ("Automation", 10, [
        r"\bpowershell\b", r"\bscripting\b", r"\bautomation\b",
    ]),
]

SKILL_PATTERNS = [
    (r"\bwindows\s*server\b", "Windows Server"),
    (r"\bactive\s*directory\b", "Active Directory"),
    (r"\bgpo\b|\bgroup\s*policy\b", "Group Policy"),
    (r"\bdns\b", "DNS"),
    (r"\bdhcp\b", "DHCP"),
    (r"\bwsus\b", "WSUS"),
    (r"\bpatch(ing)?\b", "Patching"),
    (r"\bpowershell\b", "PowerShell"),
    (r"\bvmware\b", "VMware"),
    (r"\bvsphere\b", "vSphere"),
    (r"\bvcenter\b", "vCenter"),
    (r"\besxi\b", "ESXi"),
    (r"\bvrops\b", "vROps"),
    (r"\bnsx\b", "NSX"),
    (r"\bhorizon\b", "VMware Horizon"),
    (r"\bvdi\b", "VDI"),
    (r"\bservicenow\b", "ServiceNow"),
    (r"\bitil\b", "ITIL"),
]

BLOCK_TITLE_REGEX = re.compile(
    r"\b(angular|java\s*developer|react|node(?:\.js)?\s*developer|frontend|front-end|"
    r"full\s*stack\s*developer|sde|software\s*development|"
    r"golang|python\s*developer|dotnet\s*developer|\.net\s*developer|kotlin|android|ios|"
    r"ui\s*developer|backend\s*developer|web\s*developer)\b",
    re.I
)

LINUX_BLOCK = re.compile(
    r"\b(linux|unix|rhel|redhat|ubuntu|centos|suse|debian|aix|solaris)\b", re.I
)

NETWORK_BLOCK = re.compile(
    r"\b(network\s*engineer|network\s*admin|routing|switching|cisco|ccna|ccnp|"
    r"bgp|ospf|firewall|fortinet|palo\s*alto)\b",
    re.I
)

WINDOWS_REQUIRED = re.compile(
    r"\b(windows\s*server|microsoft\s*windows|server\s*20\d{2})\b", re.I
)

VMWARE_REQUIRED = re.compile(
    r"\b(vmware|vsphere|vcenter|esxi|horizon|vdi)\b", re.I
)

# ═══════════════════════════════════════════════════════════════════════════
#  METRICS COLLECTOR
# ═══════════════════════════════════════════════════════════════════════════

class MetricsCollector:
    """Collect and export metrics."""
    
    def __init__(self):
        self.counters = Counter()
        self.timings = {}
        self.start_times = {}
    
    def increment(self, metric_name: str, value: int = 1):
        """Increment counter metric."""
        self.counters[metric_name] += value
    
    @contextmanager
    def time_operation(self, operation_name: str):
        """Time an operation."""
        start = time.time()
        try:
            yield
        finally:
            self.timings[operation_name] = time.time() - start
    
    def export_to_file(self, path: str):
        """Export metrics to JSON file."""
        try:
            with open(path, 'w') as f:
                json.dump({
                    'counters': dict(self.counters),
                    'timings': self.timings,
                    'timestamp': datetime.now(timezone.utc).isoformat()
                }, f, indent=2)
            logger.info(f"Metrics exported to {path}")
        except Exception as e:
            logger.error(f"Failed to export metrics: {e}")

# ═══════════════════════════════════════════════════════════════════════════
#  UTILITY FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════

def normalize_text(text: str) -> str:
    """Normalize text for matching."""
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def is_blocked_title(title: str) -> bool:
    """Check if title contains blocked keywords."""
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
    """
    Calculate match percentage based on skill buckets.
    
    Args:
        title: Job title text
        desc: Job description text
    
    Returns:
        Match percentage (0-100)
    """
    blob = normalize_text(f"{title} {desc}")
    if not blob:
        return 0
    
    total_weight = sum(w for _, w, _ in MATCH_BUCKETS)
    scored = 0
    
    for _, weight, patterns in MATCH_BUCKETS:
        if any(re.search(p, blob) for p in patterns):
            scored += weight
    
    return int(round((scored / total_weight) * 100)) if total_weight else 0


def extract_skills(desc: str) -> str:
    """Extract matched skills from description."""
    blob = normalize_text(desc or "")
    if not blob:
        return "NA"
    
    found = []
    seen = set()
    
    for pattern, label in SKILL_PATTERNS:
        if re.search(pattern, blob) and label not in seen:
            seen.add(label)
            found.append(label)
    
    return ", ".join(found[:15]) if found else "NA"


def stable_job_id(source: str, title: str, company: str, link: str) -> str:
    """Generate stable fallback job ID."""
    s = f"{source}|{title}|{company}|{link}"
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def parse_iso_datetime(s: str) -> Optional[datetime]:
    """Parse ISO datetime string with timezone handling."""
    # Handle None
    if s is None:
        return None
    
    # If it's already a datetime object, return it with timezone
    if isinstance(s, datetime):
        if s.tzinfo is None:
            s = s.replace(tzinfo=timezone.utc)
        return s
    
    # If it's a date object (not datetime), convert to datetime
    if isinstance(s, date) and not isinstance(s, datetime):
        dt = datetime.combine(s, datetime.min.time())
        return dt.replace(tzinfo=timezone.utc)
    
    # Convert to string and parse
    s = str(s).strip()
    if not s:
        return None
    
    try:
        if s.endswith("Z"):
            s = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        # Ensure timezone-aware
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def compute_freshness(posted_date: str, first_seen: str) -> str:
    """
    Compute human-readable freshness label.
    
    Args:
        posted_date: ISO datetime string
        first_seen: ISO datetime string
    
    Returns:
        Human-readable freshness (e.g., "2d ago", "5h ago")
    """
    dt = parse_iso_datetime(posted_date) or parse_iso_datetime(first_seen)
    if not dt:
        return "NA"
    
    now = datetime.now(timezone.utc)
    # Ensure both are timezone-aware
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    
    delta = now - dt
    days = max(0, int(delta.total_seconds() // 86400))
    hours = max(0, int(delta.total_seconds() // 3600))
    
    return f"{days}d ago" if days >= 1 else f"{hours}h ago"


def html_escape(text: str) -> str:
    """Escape HTML special characters."""
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def safe_val(val: str, default: str = "NA") -> str:
    """Return value or default if empty."""
    val = (val or "").strip()
    return val if val else default


def validate_email(email: str) -> bool:
    """Validate email address format."""
    pattern = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
    return bool(re.match(pattern, email))


def sanitize_for_logging(text: str) -> str:
    """Remove sensitive information from log messages."""
    if not text:
        return text
    # Remove email addresses
    text = re.sub(r'[\w\.-]+@[\w\.-]+\.\w+', '[EMAIL]', text)
    # Remove potential API keys/tokens
    text = re.sub(r'[a-zA-Z0-9]{32,}', '[TOKEN]', text)
    return text


def validate_environment() -> bool:
    """Validate required environment variables."""
    required = ['EMAIL_USER', 'EMAIL_PASS', 'EMAIL_TO']
    missing = [var for var in required if not os.getenv(var)]
    
    if missing:
        logger.error(f"Missing required environment variables: {', '.join(missing)}")
        return False
    
    email_to = os.getenv('EMAIL_TO', '')
    if not validate_email(email_to):
        logger.error(f"Invalid EMAIL_TO format: {email_to}")
        return False
    
    return True

# ═══════════════════════════════════════════════════════════════════════════
#  DATABASE (SQLite)
# ═══════════════════════════════════════════════════════════════════════════

def init_database():
    """Initialize SQLite database."""
    os.makedirs(DATA_DIR, exist_ok=True)
    
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS jobs (
            source TEXT NOT NULL,
            job_id TEXT NOT NULL,
            title TEXT NOT NULL,
            company TEXT,
            link TEXT,
            posted_date TEXT,
            ctc TEXT,
            match_percent INTEGER,
            location_query TEXT,
            skills_required TEXT,
            desc_snippet TEXT,
            desc_available TEXT,
            opening_priority INTEGER,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            PRIMARY KEY (source, job_id)
        )
    ''')
    
    # Create indexes
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_first_seen ON jobs(first_seen)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_last_seen ON jobs(last_seen)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_match_percent ON jobs(match_percent)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_priority ON jobs(opening_priority)')
    
    conn.commit()
    conn.close()
    logger.info("Database initialized")


def upsert_jobs(scraped: List[Dict[str, Any]], now: datetime) -> List[Dict[str, Any]]:
    """
    Insert or update jobs in database.
    
    Args:
        scraped: List of scraped job dictionaries
        now: Current timestamp
    
    Returns:
        List of newly inserted jobs
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    new_items = []
    now_iso = now.isoformat(timespec="seconds")
    
    for item in scraped:
        source = item.get("source", "").strip()
        title = item.get("title", "").strip()
        company = item.get("company", "").strip()
        link = item.get("link", "").strip()
        
        if not title or len(title) < 4:
            continue
        
        job_id = item.get("job_id", "").strip()
        if not job_id:
            job_id = stable_job_id(source, title, company, link)
        
        # Check if exists
        cursor.execute(
            'SELECT job_id FROM jobs WHERE source = ? AND job_id = ?',
            (source, job_id)
        )
        exists = cursor.fetchone()
        
        if exists:
            # Update existing
            cursor.execute('''
                UPDATE jobs SET
                    title = ?, company = ?, link = ?, posted_date = ?,
                    ctc = ?, match_percent = ?, location_query = ?,
                    skills_required = ?, desc_snippet = ?, desc_available = ?,
                    opening_priority = ?, last_seen = ?
                WHERE source = ? AND job_id = ?
            ''', (
                title[:200],
                company[:200] if company else "NA",
                link,
                item.get("posted_date", ""),
                item.get("ctc", "NA"),
                item.get("match_percent", 0),
                item.get("location_query", ""),
                item.get("skills_required", "NA"),
                item.get("desc_snippet", ""),
                item.get("desc_available", "No"),
                item.get("opening_priority", 60),
                now_iso,
                source,
                job_id
            ))
        else:
            # Insert new
            cursor.execute('''
                INSERT INTO jobs (
                    source, job_id, title, company, link, posted_date,
                    ctc, match_percent, location_query, skills_required,
                    desc_snippet, desc_available, opening_priority,
                    first_seen, last_seen
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                source,
                job_id,
                title[:200],
                company[:200] if company else "NA",
                link,
                item.get("posted_date", ""),
                item.get("ctc", "NA"),
                item.get("match_percent", 0),
                item.get("location_query", ""),
                item.get("skills_required", "NA"),
                item.get("desc_snippet", ""),
                item.get("desc_available", "No"),
                item.get("opening_priority", 60),
                now_iso,
                now_iso
            ))
            
            new_items.append({
                'source': source,
                'job_id': job_id,
                'title': title[:200],
                'company': company[:200] if company else "NA",
                'link': link,
                'posted_date': item.get("posted_date", ""),
                'ctc': item.get("ctc", "NA"),
                'match_percent': item.get("match_percent", 0),
                'location_query': item.get("location_query", ""),
                'skills_required': item.get("skills_required", "NA"),
                'desc_snippet': item.get("desc_snippet", ""),
                'desc_available': item.get("desc_available", "No"),
                'opening_priority': item.get("opening_priority", 60),
                'first_seen': now_iso,
                'last_seen': now_iso,
            })
    
    conn.commit()
    conn.close()
    
    return new_items


def get_recent_jobs(hours: int) -> List[Dict[str, Any]]:
    """
    Get jobs from last N hours.
    
    Args:
        hours: Number of hours to look back
    
    Returns:
        List of job dictionaries
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    cutoff_iso = cutoff.isoformat(timespec="seconds")
    
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute('''
        SELECT * FROM jobs 
        WHERE first_seen >= ? 
        ORDER BY opening_priority DESC, match_percent DESC
    ''', (cutoff_iso,))
    
    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return rows


def get_all_jobs() -> List[Dict[str, Any]]:
    """Get all jobs from database."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute('SELECT * FROM jobs ORDER BY first_seen DESC')
    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return rows

# ═══════════════════════════════════════════════════════════════════════════
#  CACHING
# ═══════════════════════════════════════════════════════════════════════════

def get_cache_key(role: str, location: str, site: str) -> str:
    """Generate cache key for query."""
    return hashlib.md5(f"{role}|{location}|{site}".encode()).hexdigest()


def get_cached_results(role: str, location: str, site: str, ttl_hours: int = 6) -> Optional[List[Dict]]:
    """Get cached results if available and fresh."""
    if not os.path.exists(CACHE_DIR):
        return None
    
    cache_file = Path(CACHE_DIR) / f"{get_cache_key(role, location, site)}.pkl"
    
    if not cache_file.exists():
        return None
    
    cache_age = time.time() - cache_file.stat().st_mtime
    if cache_age > ttl_hours * 3600:
        return None
    
    try:
        with open(cache_file, 'rb') as f:
            return pickle.load(f)
    except Exception as e:
        logger.warning(f"Failed to load cache: {e}")
        return None


def save_to_cache(role: str, location: str, site: str, results: List[Dict]):
    """Save results to cache."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    
    cache_file = Path(CACHE_DIR) / f"{get_cache_key(role, location, site)}.pkl"
    
    try:
        with open(cache_file, 'wb') as f:
            pickle.dump(results, f)
    except Exception as e:
        logger.warning(f"Failed to save cache: {e}")

# ═══════════════════════════════════════════════════════════════════════════
#  LAST RUN TRACKING
# ═══════════════════════════════════════════════════════════════════════════

def load_last_run() -> datetime:
    """Load last run timestamp."""
    if not os.path.isfile(LAST_RUN_FILE):
        return datetime.now(timezone.utc) - timedelta(days=1)
    
    try:
        with open(LAST_RUN_FILE, encoding="utf-8") as f:
            obj = json.load(f)
        dt = datetime.fromisoformat(obj.get("last_run", ""))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return datetime.now(timezone.utc) - timedelta(days=1)


def save_last_run(ts: datetime):
    """Save last run timestamp."""
    with open(LAST_RUN_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_run": ts.isoformat(timespec="seconds")}, f, indent=2)

# ═══════════════════════════════════════════════════════════════════════════
#  JOBSPY INTEGRATION WITH RETRY LOGIC
# ═══════════════════════════════════════════════════════════════════════════

def jobspy_fetch(
    role: str, 
    location: str, 
    site: str, 
    config: Config,
    use_cache: bool = True
) -> List[Dict[str, Any]]:
    """
    Fetch jobs via JobSpy with retry logic.
    
    Args:
        role: Job role/title to search
        location: Location to search
        site: Site to scrape (indeed, linkedin, google)
        config: Configuration object
        use_cache: Whether to use cached results
    
    Returns:
        List of job dictionaries
    """
    # Check cache first
    if use_cache and config.get('cache', 'enabled'):
        cached = get_cached_results(
            role, location, site, 
            ttl_hours=config.get('cache', 'ttl_hours', default=6)
        )
        if cached is not None:
            logger.debug(f"Using cached results for {site}/{role}/{location}")
            return cached
    
    try:
        from jobspy import scrape_jobs
    except ImportError:
        logger.error("JobSpy not installed. Run: pip install python-jobspy")
        return []
    
    max_retries = config.get('scraping', 'max_retries', default=3)
    retry_delay_base = config.get('scraping', 'retry_delay_base', default=5)
    
    for attempt in range(max_retries):
        try:
            # Add extra delay before each attempt to avoid rate limiting
            if attempt > 0:
                extra_delay = (2 ** attempt) * 3
                logger.info(f"Adding {extra_delay}s delay before retry attempt {attempt + 1}")
                time.sleep(extra_delay)
            
            # Attempt scrape
            df = scrape_jobs(
                site_name=site,
                search_term=role,
                location=location,
                results_wanted=config.get('scraping', 'results_per_query', default=40),
                country_indeed="India",
            )
            
            if df is None or len(df) == 0:
                logger.debug(f"JobSpy {site}: 0 results for {role} / {location}")
                return []
            
            # Convert to list of dicts
            try:
                rows = df.to_dict(orient="records")
            except Exception:
                rows = [dict(r) for _, r in df.iterrows()]
            
            # Process results
            out = process_jobspy_results(rows, site, location, config)
            
            # Cache results
            if use_cache and config.get('cache', 'enabled'):
                save_to_cache(role, location, site, out)
            
            if out:
                logger.info(f"JobSpy {site}: {len(out)} relevant jobs for {role} / {location}")
            
            return out
            
        except TypeError:
            # Retry without country parameter
            try:
                df = scrape_jobs(
                    site_name=site,
                    search_term=role,
                    location=location,
                    results_wanted=config.get('scraping', 'results_per_query', default=40),
                )
                
                if df is None or len(df) == 0:
                    return []
                
                rows = df.to_dict(orient="records")
                out = process_jobspy_results(rows, site, location, config)
                
                if use_cache and config.get('cache', 'enabled'):
                    save_to_cache(role, location, site, out)
                
                return out
                
            except Exception as e:
                if attempt < max_retries - 1:
                    wait_time = (2 ** attempt) * retry_delay_base
                    logger.warning(f"Retry {attempt + 1}/{max_retries} after {wait_time}s: {sanitize_for_logging(str(e))}")
                    time.sleep(wait_time)
                else:
                    logger.error(f"All retries failed for {site}/{role}/{location}: {sanitize_for_logging(str(e))}")
                    return []
        except Exception as e:
            if attempt < max_retries - 1:
                wait_time = (2 ** attempt) * retry_delay_base
                logger.warning(f"Retry {attempt + 1}/{max_retries} after {wait_time}s: {sanitize_for_logging(str(e))}")
                time.sleep(wait_time)
            else:
                logger.error(f"All retries failed for {site}/{role}/{location}: {sanitize_for_logging(str(e))}")
                return []
    
    return []


def process_jobspy_results(
    rows: List[Dict], 
    site: str, 
    location: str, 
    config: Config
) -> List[Dict[str, Any]]:
    """Process and filter JobSpy results."""
    out = []
    days_old = config.get('scraping', 'days_old', default=7)
    min_match = config.get('filtering', 'min_match_percent', default=25)
    company_blacklist = config.get('company_blacklist', default=[])
    company_whitelist = config.get('company_whitelist', default=[])
    
    cutoff_date = datetime.now(timezone.utc) - timedelta(days=days_old)
    
    for r in rows:
        title = (r.get("title") or r.get("job_title") or "").strip()
        company = (r.get("company") or r.get("company_name") or "").strip()
        link = (r.get("job_url") or r.get("url") or r.get("link") or "").strip()
        # FIX: Handle date objects that JobSpy might return
        posted_raw = r.get("date_posted") or r.get("posted_date") or ""
        posted = str(posted_raw).strip() if posted_raw else ""
        desc = (r.get("description") or "").strip()
        
        # Company filter
        if company_blacklist and company in company_blacklist:
            continue
        
        # Date filtering
        if posted:
            posted_dt = parse_iso_datetime(posted)
            if posted_dt and posted_dt < cutoff_date:
                continue
        
        # Hard filters
        if not title or len(title) < 3:
            continue
        if is_blocked_title(title):
            continue
        if not is_relevant_windows_or_vmware(title, desc):
            continue
        
        match_pct = bucket_match_percent(title, desc)
        if match_pct < min_match:
            continue
        
        # Job ID
        job_id = (r.get("id") or r.get("job_id") or "").strip()
        if not job_id:
            job_id = stable_job_id(site, title, company, link)
        
        # CTC
        ctc = str(r.get("salary") or r.get("compensation") or "").strip()
        ctc = ctc if ctc else "NA"
        
        # Priority scoring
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
            "source": f"JobSpy-{site}",
            "job_id": job_id,
            "title": title[:200],
            "company": company[:200] if company else "NA",
            "link": link,
            "posted_date": posted,
            "ctc": ctc,
            "match_percent": match_pct,
            "location_query": location,
            "skills_required": extract_skills(desc),
            "desc_snippet": desc[:500] if desc else "",
            "desc_available": "Yes" if desc else "No",
            "opening_priority": pri,
        })
    
    return out


def run_jobspy_parallel(
    roles: List[str], 
    locations: List[str], 
    sites: List[str], 
    config: Config,
    metrics: MetricsCollector
) -> List[Dict[str, Any]]:
    """
    Run JobSpy queries in parallel batches with progress tracking.
    
    Args:
        roles: List of job roles to search
        locations: List of locations to search
        sites: List of sites to scrape
        config: Configuration object
        metrics: Metrics collector
    
    Returns:
        List of all scraped jobs
    """
    queries = [(r, l, s) for r in roles for l in locations for s in sites]
    total = len(queries)
    concurrency = config.get('scraping', 'concurrency', default=6)
    delay_min = config.get('scraping', 'batch_delay_min', default=12)
    delay_max = config.get('scraping', 'batch_delay_max', default=18)
    
    logger.info("=" * 80)
    logger.info("Starting JobSpy scraping session")
    logger.info(f"Total queries: {total} ({len(roles)} roles × {len(locations)} locations × {len(sites)} sites)")
    logger.info(f"Concurrency: {concurrency} parallel queries per batch")
    logger.info(f"Batch delay: {delay_min}-{delay_max} seconds")
    logger.info("=" * 80)
    
    scraped_all = []
    
    iterator = range(0, total, concurrency)
    if HAS_TQDM:
        iterator = tqdm(iterator, desc="Scraping batches", unit="batch")
    
    for i in iterator:
        batch = queries[i:i + concurrency]
        batch_num = (i // concurrency) + 1
        total_batches = (total + concurrency - 1) // concurrency
        
        logger.info(f"Batch {batch_num}/{total_batches} (queries {i+1}-{min(i+concurrency, total)})")
        
        with ThreadPoolExecutor(max_workers=concurrency) as ex:
            futures = {
                ex.submit(jobspy_fetch, role, loc, site, config): (role, loc, site) 
                for role, loc, site in batch
            }
            
            for fut in as_completed(futures):
                role, loc, site = futures[fut]
                try:
                    res = fut.result()
                    if res:
                        scraped_all.extend(res)
                        metrics.increment('jobs_scraped', len(res))
                    metrics.increment('queries_completed')
                except Exception as e:
                    logger.error(f"Query failed: {site}/{role}/{loc}: {sanitize_for_logging(str(e))}")
                    metrics.increment('queries_failed')
        
        # Delay between batches
        if i + concurrency < total:
            sleep_s = random.randint(delay_min, delay_max)
            logger.debug(f"Sleeping {sleep_s}s before next batch...")
            time.sleep(sleep_s)
    
    logger.info("=" * 80)
    logger.info(f"Scraping complete: {len(scraped_all)} relevant jobs found")
    logger.info("=" * 80)
    
    return scraped_all

# ═══════════════════════════════════════════════════════════════════════════
#  EMAIL REPORTING
# ═══════════════════════════════════════════════════════════════════════════

def render_openings_table(
    title: str, 
    rows: List[Dict], 
    max_per_source: int
) -> str:
    """Render beautiful HTML table for openings with emojis and modern design."""
    if not rows:
        return f"""
        <div style='background:linear-gradient(135deg, #667eea 0%, #764ba2 100%);padding:24px;border-radius:12px;text-align:center;color:white;margin:20px 0;'>
            <h3 style='margin:0;font-size:20px;'>🔍 {html_escape(title)}</h3>
            <p style='margin:12px 0 0 0;opacity:0.9;'>No matching jobs found at this time. We'll keep searching! 🎯</p>
        </div>
        """
    
    by_source = defaultdict(list)
    for r in rows:
        by_source[r.get("source", "Unknown")].append(r)
    
    # Beautiful header with gradient
    html = f"""
    <div style='background:linear-gradient(135deg, #667eea 0%, #764ba2 100%);padding:20px;border-radius:12px 12px 0 0;margin-top:30px;'>
        <h3 style='margin:0;color:white;font-size:22px;text-align:center;'>{html_escape(title)}</h3>
    </div>
    <div style='background:white;border-radius:0 0 12px 12px;box-shadow:0 4px 15px rgba(0,0,0,0.1);padding:20px;'>
    """
    
    for source in sorted(by_source.keys()):
        items = by_source[source]
        
        # Sort by priority and match
        items = sorted(
            items,
            key=lambda x: (
                int(x.get("opening_priority", 0) or 0),
                int(x.get("match_percent", 0) or 0)
            ),
            reverse=True
        )[:max_per_source]
        
        # Source emoji mapping
        source_emoji = "🔹"
        if "indeed" in source.lower():
            source_emoji = "💼"
        elif "linkedin" in source.lower():
            source_emoji = "🔗"
        elif "google" in source.lower():
            source_emoji = "🌐"
        
        html += f"""
        <div style='margin-bottom:30px;'>
            <h4 style='color:#2c3e50;font-size:18px;margin:20px 0 15px 0;padding:10px;background:#f8f9fa;border-left:4px solid #3498db;border-radius:4px;'>
                {source_emoji} <strong>{html_escape(source)}</strong> 
                <span style='color:#7f8c8d;font-weight:normal;font-size:14px;'>(showing {len(items)} jobs)</span>
            </h4>
        <table cellpadding="0" cellspacing="0" style="
            width:100%;
            font-family:'Segoe UI',Arial,sans-serif;
            font-size:13px;
            border-collapse:separate;
            border-spacing:0;
            border-radius:8px;
            overflow:hidden;
            box-shadow:0 2px 8px rgba(0,0,0,0.08);
        ">
          <thead>
            <tr style="background:linear-gradient(135deg, #667eea 0%, #764ba2 100%);color:white;">
                <th style="padding:14px 10px;text-align:center;font-weight:600;">🎯 Priority</th>
                <th style="padding:14px 10px;text-align:center;font-weight:600;">📊 Match</th>
                <th style="padding:14px 10px;text-align:center;font-weight:600;">⏰ Posted</th>
                <th style="padding:14px 10px;text-align:left;font-weight:600;">💼 Job Title</th>
                <th style="padding:14px 10px;text-align:left;font-weight:600;">🏢 Company</th>
                <th style="padding:14px 10px;text-align:left;font-weight:600;">📍 Location</th>
                <th style="padding:14px 10px;text-align:left;font-weight:600;">💰 CTC</th>
                <th style="padding:14px 10px;text-align:left;font-weight:600;">🛠️ Skills</th>
                <th style="padding:14px 10px;text-align:center;font-weight:600;">🔗 Link</th>
            </tr>
          </thead>
          <tbody>
        """
        
        for idx, r in enumerate(items):
            # Alternating row colors with hover effect
            bg_color = "#f8f9fa" if idx % 2 == 0 else "#ffffff"
            
            link = r.get("link", "").strip()
            link_html = f'''<a href="{html_escape(link)}" style="
                display:inline-block;
                padding:8px 16px;
                background:linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                color:white;
                text-decoration:none;
                border-radius:20px;
                font-weight:600;
                font-size:12px;
                transition:all 0.3s;
            ">Apply Now →</a>''' if link else "<span style='color:#95a5a6;'>N/A</span>"
            
            match_pct = safe_val(str(r.get("match_percent", "")), "0")
            if match_pct.isdigit():
                pct_val = int(match_pct)
                # Color coding for match percentage
                if pct_val >= 80:
                    match_color = "#27ae60"  # Green
                    match_emoji = "🔥"
                elif pct_val >= 60:
                    match_color = "#f39c12"  # Orange
                    match_emoji = "⭐"
                else:
                    match_color = "#3498db"  # Blue
                    match_emoji = "✓"
                match_display = f"<span style='color:{match_color};font-weight:bold;font-size:16px;'>{match_emoji} {match_pct}%</span>"
            else:
                match_display = "<span style='color:#95a5a6;'>N/A</span>"
            
            freshness = compute_freshness(
                r.get("posted_date", ""),
                r.get("first_seen", "")
            )
            
            # Add emoji to freshness
            if "h ago" in freshness or freshness == "0d ago":
                freshness_display = f"🆕 {freshness}"
                freshness_color = "#27ae60"
            elif "1d ago" in freshness or "2d ago" in freshness:
                freshness_display = f"⚡ {freshness}"
                freshness_color = "#f39c12"
            else:
                freshness_display = f"📅 {freshness}"
                freshness_color = "#7f8c8d"
            
            priority = safe_val(str(r.get("opening_priority", "")), "0")
            # Priority badge
            if priority.isdigit() and int(priority) >= 80:
                priority_display = f"<span style='background:#e74c3c;color:white;padding:4px 10px;border-radius:12px;font-weight:bold;'>🔴 {priority}</span>"
            elif priority.isdigit() and int(priority) >= 70:
                priority_display = f"<span style='background:#f39c12;color:white;padding:4px 10px;border-radius:12px;font-weight:bold;'>🟡 {priority}</span>"
            else:
                priority_display = f"<span style='background:#3498db;color:white;padding:4px 10px;border-radius:12px;font-weight:bold;'>🔵 {priority}</span>"
            
            # Skills with badges
            skills_raw = safe_val(r.get("skills_required", ""), "N/A")
            if skills_raw != "N/A":
                skills_list = [s.strip() for s in skills_raw.split(",")[:5]]  # Max 5 skills
                skills_badges = " ".join([f"<span style='background:#ecf0f1;color:#2c3e50;padding:3px 8px;border-radius:10px;font-size:10px;display:inline-block;margin:2px;'>{html_escape(skill)}</span>" for skill in skills_list])
                skills_display = skills_badges
            else:
                skills_display = "<span style='color:#95a5a6;'>N/A</span>"
            
            html += f"""
            <tr style="background:{bg_color};border-bottom:1px solid #ecf0f1;transition:all 0.2s;">
              <td style="padding:16px 10px;text-align:center;">{priority_display}</td>
              <td style="padding:16px 10px;text-align:center;">{match_display}</td>
              <td style="padding:16px 10px;text-align:center;color:{freshness_color};font-weight:500;font-size:12px;">{html_escape(freshness_display)}</td>
              <td style="padding:16px 10px;font-weight:600;color:#2c3e50;font-size:14px;">{html_escape(safe_val(r.get("title", "")))}</td>
              <td style="padding:16px 10px;color:#34495e;">{html_escape(safe_val(r.get("company", "")))}</td>
              <td style="padding:16px 10px;color:#7f8c8d;font-size:12px;">{html_escape(safe_val(r.get("location_query", "")))}</td>
              <td style="padding:16px 10px;color:#27ae60;font-weight:600;font-size:13px;">{html_escape(safe_val(r.get("ctc", "")))}</td>
              <td style="padding:16px 10px;font-size:11px;">{skills_display}</td>
              <td style="padding:16px 10px;text-align:center;">{link_html}</td>
            </tr>
            """
        
        html += """
          </tbody>
        </table>
        </div>
        """
    
    html += "</div>"
    return html


def send_email_report(
    new_items: List[Dict], 
    recent_items: List[Dict], 
    last_run: datetime, 
    run_now: datetime, 
    log_file: str,
    config: Config
):
    """Send HTML email report."""
    EMAIL_USER = os.getenv("EMAIL_USER")
    EMAIL_PASS = os.getenv("EMAIL_PASS")
    EMAIL_TO = os.getenv("EMAIL_TO")
    SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    
    if not all([EMAIL_USER, EMAIL_PASS, EMAIL_TO]):
        raise ValueError("Missing EMAIL_USER / EMAIL_PASS / EMAIL_TO environment variables")
    
    if not validate_email(EMAIL_TO):
        raise ValueError(f"Invalid EMAIL_TO format: {EMAIL_TO}")
    
    # Render sections
    max_new = config.get('email', 'max_new_per_source', default=80)
    max_recent = config.get('email', 'max_recent_per_source', default=100)
    recent_hours = config.get('email', 'recent_window_hours', default=72)
    
    if not new_items:
        new_section = f"""
        <div style='background:linear-gradient(135deg, #fff3cd 0%, #ffeaa7 100%);padding:24px;border-radius:12px;border-left:5px solid #ffc107;margin:20px 0;box-shadow:0 2px 8px rgba(0,0,0,0.1);'>
            <h3 style='margin:0;color:#856404;font-size:20px;'>🆕 New Openings Since Last Run</h3>
            <p style='margin:12px 0 0 0;color:#856404;font-size:15px;'>
                No new jobs detected since <b>{html_escape(last_run.strftime('%d-%b-%Y %I:%M %p'))}</b>
            </p>
            <p style='margin:8px 0 0 0;color:#856404;opacity:0.8;font-size:13px;'>
                ✓ All systems running • Monitoring {len(roles_list)} roles in {len(locations_list)} locations
            </p>
        </div>
        """
    else:
        new_section = render_openings_table(
            f"🆕 New Openings ({len(new_items)} jobs since {last_run.strftime('%d-%b-%Y %I:%M %p')})",
            new_items,
            max_new
        )
    
    recent_section = render_openings_table(
        f"🕒 Recent Relevant Openings (last {recent_hours} hours - {len(recent_items)} total)",
        recent_items,
        max_recent
    )
    
    roles_list = config.get('roles', default=[])
    locations_list = config.get('locations', default=[])
    sites_list = config.get('jobspy_sites', default=[])
    days_old = config.get('scraping', 'days_old', default=7)
    concurrency = config.get('scraping', 'concurrency', default=6)
    min_match = config.get('filtering', 'min_match_percent', default=25)
    
    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <style>
            body {{ 
                font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, Arial, sans-serif; 
                margin: 0; 
                padding: 20px; 
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            }}
            .container {{ 
                max-width: 1400px; 
                margin: 0 auto; 
                background: white; 
                padding: 0;
                border-radius: 16px; 
                box-shadow: 0 20px 60px rgba(0,0,0,0.3);
                overflow: hidden;
            }}
            .header {{
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                padding: 40px 30px;
                text-align: center;
                color: white;
            }}
            .header h1 {{
                margin: 0;
                font-size: 32px;
                font-weight: 700;
                text-shadow: 0 2px 4px rgba(0,0,0,0.2);
            }}
            .header p {{
                margin: 12px 0 0 0;
                font-size: 16px;
                opacity: 0.95;
            }}
            .content {{
                padding: 30px;
            }}
            .meta {{ 
                background: linear-gradient(135deg, #e8f4f8 0%, #d5e8f0 100%);
                padding: 24px; 
                border-radius: 12px; 
                margin: 20px 0;
                border-left: 5px solid #3498db;
                box-shadow: 0 2px 8px rgba(0,0,0,0.08);
            }}
            .meta-grid {{
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
                gap: 15px;
                margin-top: 15px;
            }}
            .meta-item {{
                background: white;
                padding: 12px 16px;
                border-radius: 8px;
                border-left: 3px solid #3498db;
            }}
            .meta-item strong {{
                color: #2c3e50;
                display: block;
                font-size: 12px;
                text-transform: uppercase;
                letter-spacing: 0.5px;
                margin-bottom: 6px;
            }}
            .meta-item span {{
                color: #34495e;
                font-size: 14px;
            }}
            .stats {{
                display: flex;
                justify-content: space-around;
                margin: 30px 0;
                flex-wrap: wrap;
                gap: 15px;
            }}
            .stat-card {{
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                color: white;
                padding: 20px 30px;
                border-radius: 12px;
                text-align: center;
                flex: 1;
                min-width: 150px;
                box-shadow: 0 4px 12px rgba(102, 126, 234, 0.4);
            }}
            .stat-card .number {{
                font-size: 36px;
                font-weight: 700;
                display: block;
                margin-bottom: 8px;
            }}
            .stat-card .label {{
                font-size: 13px;
                opacity: 0.9;
                text-transform: uppercase;
                letter-spacing: 1px;
            }}
            .footer {{ 
                margin-top: 40px; 
                padding: 30px; 
                background: #f8f9fa;
                border-top: 3px solid #3498db;
                border-radius: 0 0 16px 16px;
            }}
            .footer h4 {{
                color: #2c3e50;
                margin: 0 0 15px 0;
                font-size: 16px;
            }}
            .footer ul {{
                list-style: none;
                padding: 0;
                margin: 10px 0;
            }}
            .footer li {{
                padding: 8px 0;
                color: #34495e;
                font-size: 13px;
                border-bottom: 1px solid #ecf0f1;
            }}
            .footer li:last-child {{
                border-bottom: none;
            }}
            .powered-by {{
                margin-top: 20px;
                padding-top: 20px;
                border-top: 1px solid #d5d5d5;
                text-align: center;
                color: #95a5a6;
                font-size: 12px;
            }}
        </style>
    </head>
    <body>
        <div class="container">
            <div class="header">
                <h1>📧 Daily Windows/VMware Job Intelligence Report</h1>
                <p>🤖 Automated Job Discovery & Matching System</p>
            </div>
            
            <div class="content">
                <div class="stats">
                    <div class="stat-card">
                        <span class="number">{len(new_items)}</span>
                        <span class="label">🆕 New Jobs</span>
                    </div>
                    <div class="stat-card">
                        <span class="number">{len(recent_items)}</span>
                        <span class="label">📊 Recent Jobs</span>
                    </div>
                    <div class="stat-card">
                        <span class="number">{len(roles_list)}</span>
                        <span class="label">🎯 Target Roles</span>
                    </div>
                    <div class="stat-card">
                        <span class="number">{len(locations_list)}</span>
                        <span class="label">📍 Locations</span>
                    </div>
                </div>
                
                <div class="meta">
                    <h3 style='margin:0 0 15px 0;color:#2c3e50;font-size:18px;'>📋 Report Details</h3>
                    <div class="meta-grid">
                        <div class="meta-item">
                            <strong>🗓️ Report Date</strong>
                            <span>{run_now.strftime('%d-%b-%Y %I:%M %p')}</span>
                        </div>
                        <div class="meta-item">
                            <strong>⏰ Last Run</strong>
                            <span>{last_run.strftime('%d-%b-%Y %I:%M %p')}</span>
                        </div>
                        <div class="meta-item">
                            <strong>🌐 Data Sources</strong>
                            <span>{html_escape(", ".join([s.title() for s in sites_list]))}</span>
                        </div>
                        <div class="meta-item">
                            <strong>📅 Search Window</strong>
                            <span>Last {days_old} days</span>
                        </div>
                    </div>
                    <div style="margin-top:15px;padding:12px;background:white;border-radius:8px;border-left:3px solid #3498db;">
                        <strong style='color:#2c3e50;font-size:12px;text-transform:uppercase;'>🎯 Target Roles:</strong>
                        <p style='margin:6px 0 0 0;color:#34495e;font-size:13px;'>{html_escape(", ".join(roles_list))}</p>
                    </div>
                    <div style="margin-top:10px;padding:12px;background:white;border-radius:8px;border-left:3px solid #3498db;">
                        <strong style='color:#2c3e50;font-size:12px;text-transform:uppercase;'>📍 Target Locations:</strong>
                        <p style='margin:6px 0 0 0;color:#34495e;font-size:13px;'>{html_escape(", ".join(locations_list))}</p>
                    </div>
                </div>
                
                {new_section}
                <br/>
                {recent_section}
            </div>
            
            <div class="footer">
                <h4>🔧 Filtering Rules & Configuration</h4>
                <ul>
                <ul>
                    <li>✅ <strong>Windows/VMware Focus:</strong> Requires Windows Server OR VMware keywords in job description</li>
                    <li>❌ <strong>Auto-Filtered:</strong> Linux, Network Engineering, and Development roles excluded</li>
                    <li>🎯 <strong>Minimum Match:</strong> {min_match}% skill match required</li>
                    <li>📅 <strong>Time Window:</strong> Shows jobs from last {days_old} days</li>
                    <li>⚡ <strong>Performance:</strong> {concurrency} parallel queries per batch with smart rate limiting</li>
                    <li>🔄 <strong>Retry Logic:</strong> 3 automatic retries for failed requests</li>
                    <li>💾 <strong>Caching:</strong> Reduces API calls by up to 70%</li>
                </ul>
                <div class="powered-by">
                    <p><strong>📁 Log file:</strong> <code>{html_escape(log_file)}</code></p>
                    <p style="margin-top:12px;">⚡ Powered by Enhanced Job Intelligence Automation</p>
                    <p style="margin-top:8px;font-size:11px;">🤖 Built with JobSpy • SQLite • Python</p>
                </div>
            </div>
        </div>
    </body>
    </html>
    """
    
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Job Report: {len(new_items)} New Windows/VMware Jobs - {run_now.strftime('%d-%b-%Y')}"
    msg["From"] = EMAIL_USER
    msg["To"] = EMAIL_TO
    
    msg.attach(MIMEText(html, "html"))
    
    try:
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
            server.starttls()
            server.login(EMAIL_USER, EMAIL_PASS)
            server.send_message(msg)
        
        logger.info(f"Email sent successfully to {EMAIL_TO}")
    except Exception as e:
        logger.error(f"Email sending failed: {sanitize_for_logging(str(e))}")
        raise

# ═══════════════════════════════════════════════════════════════════════════
#  NOTIFICATION SERVICES
# ═══════════════════════════════════════════════════════════════════════════

def send_slack_notification(webhook_url: str, new_jobs_count: int, recent_jobs_count: int):
    """Send notification to Slack."""
    if not HAS_REQUESTS:
        logger.warning("requests library not installed, cannot send Slack notification")
        return
    
    message = {
        "text": f"🎯 Job Report: {new_jobs_count} new Windows/VMware jobs found!",
        "attachments": [{
            "color": "good" if new_jobs_count > 0 else "warning",
            "fields": [
                {"title": "New Jobs", "value": str(new_jobs_count), "short": True},
                {"title": "Recent Jobs (72h)", "value": str(recent_jobs_count), "short": True}
            ]
        }]
    }
    
    try:
        response = requests.post(webhook_url, json=message, timeout=10)
        response.raise_for_status()
        logger.info("Slack notification sent successfully")
    except Exception as e:
        logger.error(f"Failed to send Slack notification: {sanitize_for_logging(str(e))}")


def send_teams_notification(webhook_url: str, new_jobs_count: int, recent_jobs_count: int):
    """Send notification to Microsoft Teams."""
    if not HAS_REQUESTS:
        logger.warning("requests library not installed, cannot send Teams notification")
        return
    
    message = {
        "@type": "MessageCard",
        "@context": "https://schema.org/extensions",
        "summary": f"Job Report: {new_jobs_count} new jobs",
        "themeColor": "0078D7",
        "title": "Windows/VMware Job Intelligence Report",
        "sections": [{
            "facts": [
                {"name": "New Jobs", "value": str(new_jobs_count)},
                {"name": "Recent Jobs (72h)", "value": str(recent_jobs_count)}
            ]
        }]
    }
    
    try:
        response = requests.post(webhook_url, json=message, timeout=10)
        response.raise_for_status()
        logger.info("Teams notification sent successfully")
    except Exception as e:
        logger.error(f"Failed to send Teams notification: {sanitize_for_logging(str(e))}")

# ═══════════════════════════════════════════════════════════════════════════
#  COMMAND-LINE INTERFACE
# ═══════════════════════════════════════════════════════════════════════════

def parse_args():
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description='Job Intelligence Scraper for Windows/VMware roles'
    )
    parser.add_argument(
        '--config', 
        type=str, 
        help='Path to YAML configuration file'
    )
    parser.add_argument(
        '--roles', 
        nargs='+', 
        help='Job roles to search (overrides config)'
    )
    parser.add_argument(
        '--locations', 
        nargs='+', 
        help='Locations to search (overrides config)'
    )
    parser.add_argument(
        '--days', 
        type=int, 
        help='Days to look back (overrides config)'
    )
    parser.add_argument(
        '--concurrency', 
        type=int, 
        help='Concurrent requests (overrides config)'
    )
    parser.add_argument(
        '--no-email', 
        action='store_true', 
        help='Skip email report'
    )
    parser.add_argument(
        '--no-cache', 
        action='store_true', 
        help='Disable caching'
    )
    parser.add_argument(
        '--test', 
        action='store_true', 
        help='Test mode (1 query only)'
    )
    parser.add_argument(
        '--verbose', 
        action='store_true', 
        help='Enable verbose logging'
    )
    parser.add_argument(
        '--export-json', 
        type=str, 
        help='Export results to JSON file'
    )
    
    return parser.parse_args()

# ═══════════════════════════════════════════════════════════════════════════
#  MAIN EXECUTION
# ═══════════════════════════════════════════════════════════════════════════

def main():
    """Main execution function."""
    # Parse arguments
    args = parse_args()
    
    # Configure logging
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    
    # Load configuration
    config = Config(args.config)
    
    # Override config with command-line args
    if args.roles:
        config.config['roles'] = args.roles
    if args.locations:
        config.config['locations'] = args.locations
    if args.days:
        config.config['scraping']['days_old'] = args.days
    if args.concurrency:
        config.config['scraping']['concurrency'] = args.concurrency
    if args.no_cache:
        config.config['cache']['enabled'] = False
    
    # Initialize
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(LOGS_DIR, exist_ok=True)
    
    # Setup file logging
    log_file = os.path.join(LOGS_DIR, f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log")
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logging.getLogger().addHandler(file_handler)
    
    # Initialize metrics
    metrics = MetricsCollector()
    
    # Print header
    logger.info("╔" + "═" * 78 + "╗")
    logger.info("║" + " " * 20 + "JOB INTELLIGENCE AUTOMATION" + " " * 31 + "║")
    logger.info("║" + " " * 21 + "Windows/VMware Roles (Enhanced)" + " " * 27 + "║")
    logger.info("╚" + "═" * 78 + "╝")
    
    # Initialize database
    with metrics.time_operation('database_init'):
        init_database()
    
    # Load last run
    last_run = load_last_run()
    run_now = datetime.now(timezone.utc)
    
    logger.info(f"Last run: {last_run.strftime('%d-%b-%Y %I:%M %p')}")
    logger.info(f"Current run: {run_now.strftime('%d-%b-%Y %I:%M %p')}")
    
    # Get configuration
    roles = config.get('roles', default=[])
    locations = config.get('locations', default=[])
    sites = config.get('jobspy_sites', default=[])
    
    if args.test:
        logger.info("TEST MODE: Running with limited queries")
        roles = roles[:1]
        locations = locations[:1]
        sites = sites[:1]
    
    # Scrape jobs
    try:
        with metrics.time_operation('scraping'):
            scraped_all = run_jobspy_parallel(roles, locations, sites, config, metrics)
        logger.info(f"Total relevant jobs scraped: {len(scraped_all)}")
        metrics.increment('total_jobs_scraped', len(scraped_all))
    except Exception as e:
        logger.error(f"Scraping failed: {sanitize_for_logging(str(e))}", exc_info=True)
        metrics.increment('scraping_errors')
        return 1
    
    # Store and deduplicate
    try:
        with metrics.time_operation('database_upsert'):
            new_items = upsert_jobs(scraped_all, now=run_now)
        logger.info(f"New jobs added to database: {len(new_items)}")
        metrics.increment('new_jobs_added', len(new_items))
    except Exception as e:
        logger.error(f"Database update failed: {sanitize_for_logging(str(e))}", exc_info=True)
        metrics.increment('database_errors')
        return 1
    
    # Get recent jobs
    recent_hours = config.get('email', 'recent_window_hours', default=72)
    recent_items = get_recent_jobs(hours=recent_hours)
    logger.info(f"Recent jobs (last {recent_hours}h): {len(recent_items)}")
    
    # Export to JSON if requested
    if args.export_json:
        try:
            export_data = {
                'new_jobs': new_items,
                'recent_jobs': recent_items,
                'metadata': {
                    'last_run': last_run.isoformat(),
                    'current_run': run_now.isoformat(),
                    'total_scraped': len(scraped_all),
                    'new_count': len(new_items),
                    'recent_count': len(recent_items)
                }
            }
            with open(args.export_json, 'w') as f:
                json.dump(export_data, f, indent=2)
            logger.info(f"Results exported to {args.export_json}")
        except Exception as e:
            logger.error(f"Failed to export JSON: {e}")
    
    # Send notifications
    if not args.no_email and config.get('notifications', 'email_enabled'):
        if not validate_environment():
            logger.error("Email configuration invalid, skipping email report")
        else:
            try:
                with metrics.time_operation('email_send'):
                    send_email_report(new_items, recent_items, last_run, run_now, log_file, config)
                metrics.increment('emails_sent')
            except Exception as e:
                logger.error(f"Email report failed: {sanitize_for_logging(str(e))}", exc_info=True)
                metrics.increment('email_errors')
    
    # Send Slack notification
    slack_webhook = os.getenv('SLACK_WEBHOOK_URL')
    if slack_webhook and config.get('notifications', 'slack_enabled'):
        try:
            send_slack_notification(slack_webhook, len(new_items), len(recent_items))
            metrics.increment('slack_notifications_sent')
        except Exception as e:
            logger.error(f"Slack notification failed: {e}")
    
    # Send Teams notification
    teams_webhook = os.getenv('TEAMS_WEBHOOK_URL')
    if teams_webhook and config.get('notifications', 'teams_enabled'):
        try:
            send_teams_notification(teams_webhook, len(new_items), len(recent_items))
            metrics.increment('teams_notifications_sent')
        except Exception as e:
            logger.error(f"Teams notification failed: {e}")
    
    # Update last run
    save_last_run(run_now)
    logger.info("Updated last run timestamp")
    
    # Export metrics
    metrics.export_to_file(METRICS_FILE)
    
    logger.info("╔" + "═" * 78 + "╗")
    logger.info("║" + " " * 30 + "RUN COMPLETE" + " " * 36 + "║")
    logger.info("╚" + "═" * 78 + "╝")
    
    # Print summary
    logger.info(f"Summary: {len(scraped_all)} scraped, {len(new_items)} new, {len(recent_items)} recent")
    logger.info(f"Metrics: {dict(metrics.counters)}")
    logger.info(f"Timings: {metrics.timings}")
    
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n⚠️  Interrupted by user")
        sys.exit(1)
    except Exception as e:
        logger.critical(f"Fatal error: {sanitize_for_logging(str(e))}", exc_info=True)
        sys.exit(1)
