# Job Intelligence Scraper - Enhanced Version

An intelligent job scraping and notification system for Windows Server and VMware infrastructure roles.

For the active L2 Wintel draft, see [Job sources and alert setup](PORTAL_SOURCES.md).

## 🚀 Features

### Core Features
- **Multi-source scraping**: Indeed, LinkedIn, Google Jobs via JobSpy
- **Intelligent filtering**: Smart matching for Windows/VMware roles with configurable thresholds
- **SQLite database**: Better performance and concurrent access vs CSV
- **Retry logic**: Automatic retry with exponential backoff for failed requests
- **Caching layer**: Reduces API calls and improves performance
- **Parallel processing**: Configurable concurrency with smart rate limiting

### Notifications
- **Email reports**: Rich HTML reports with job details
- **Slack integration**: Send notifications to Slack channels
- **Microsoft Teams**: Teams webhook support

### Advanced Features
- **Command-line interface**: Full CLI with argument support
- **YAML configuration**: Flexible config file support
- **Metrics tracking**: Performance and success metrics
- **Progress bars**: Visual feedback during scraping
- **Company filters**: Blacklist/whitelist companies
- **Export options**: Export to JSON for further processing

## 📋 Requirements

- Python 3.8+
- Gmail account (for email reports) or custom SMTP server
- Optional: Slack webhook URL
- Optional: Teams webhook URL

## 🔧 Installation

### 1. Clone or download the script

```bash
git clone <your-repo-url>
cd job-intelligence-scraper
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Set up environment variables

Create a `.env` file or export these variables:

```bash
# Email Configuration (Required for email reports)
export EMAIL_USER="your-email@gmail.com"
export EMAIL_PASS="your-app-password"  # Use Gmail App Password, not regular password
export EMAIL_TO="recipient@example.com"

# Optional: Custom SMTP server
export SMTP_SERVER="smtp.gmail.com"
export SMTP_PORT="587"

# Optional: Slack Integration
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/YOUR/WEBHOOK/URL"

# Optional: Teams Integration
export TEAMS_WEBHOOK_URL="https://outlook.office.com/webhook/YOUR/WEBHOOK/URL"
```

#### Getting Gmail App Password:
1. Go to Google Account settings
2. Security → 2-Step Verification (enable if not already)
3. App passwords → Generate new app password
4. Use the generated 16-character password as EMAIL_PASS

### 4. Configure the script

Copy the template config file:

```bash
cp config.yaml.template config.yaml
```

Edit `config.yaml` to customize:
- Job roles to search
- Locations to target
- Scraping parameters
- Filtering thresholds
- Company filters

## 🎯 Usage

### Basic Usage

```bash
python search_jobs_enhanced.py
```

### With Custom Config

```bash
python search_jobs_enhanced.py --config my_config.yaml
```

### Command-line Options

```bash
# Override roles
python search_jobs_enhanced.py --roles "Windows Administrator" "VMware Engineer"

# Override locations
python search_jobs_enhanced.py --locations "Mumbai" "Pune"

# Change lookback period
python search_jobs_enhanced.py --days 14

# Adjust concurrency
python search_jobs_enhanced.py --concurrency 10

# Skip email report
python search_jobs_enhanced.py --no-email

# Disable caching
python search_jobs_enhanced.py --no-cache

# Test mode (1 query only)
python search_jobs_enhanced.py --test

# Verbose logging
python search_jobs_enhanced.py --verbose

# Export to JSON
python search_jobs_enhanced.py --export-json results.json
```

### Schedule with Cron

Run daily at 9 AM:

```bash
# Edit crontab
crontab -e

# Add this line
0 9 * * * cd /path/to/scraper && /usr/bin/python3 search_jobs_enhanced.py >> /var/log/job_scraper.log 2>&1
```

## 📊 Configuration Guide

### config.yaml Structure

```yaml
# Job roles to search for
roles:
  - Windows Server Administrator
  - VMware Administrator

# Locations to search in
locations:
  - Hyderabad
  - Bengaluru

# Job sites to scrape
jobspy_sites:
  - indeed
  - linkedin
  - google

# Scraping settings
scraping:
  results_per_query: 40      # Jobs to fetch per query
  days_old: 7                # Only jobs from last N days
  concurrency: 6             # Parallel requests
  batch_delay_min: 12        # Min delay between batches (seconds)
  batch_delay_max: 18        # Max delay between batches (seconds)
  max_retries: 3             # Retry failed requests
  retry_delay_base: 5        # Base delay for exponential backoff

# Filtering settings
filtering:
  min_match_percent: 25      # Minimum skill match percentage

# Email report settings
email:
  max_new_per_source: 80     # Max new jobs to show per source
  max_recent_per_source: 100 # Max recent jobs to show per source
  recent_window_hours: 72    # Recent jobs time window

# Caching settings
cache:
  enabled: true              # Enable/disable caching
  ttl_hours: 6               # Cache time-to-live

# Notification settings
notifications:
  email_enabled: true
  slack_enabled: false
  teams_enabled: false

# Optional filters
company_blacklist:
  - "Company to avoid"

company_whitelist:
  - "Preferred company"
```

## 📁 Data Storage

All data is stored in the `job_data/` directory:

```
job_data/
├── jobs.db              # SQLite database
├── last_run.json        # Last run timestamp
├── metrics.json         # Performance metrics
├── logs/                # Log files
│   └── run_YYYYMMDD_HHMMSS.log
└── cache/               # Cached API responses
    └── *.pkl
```

## 🔍 How It Works

### 1. Scraping
- Queries JobSpy for each combination of role × location × site
- Runs queries in parallel batches with rate limiting
- Retries failed queries with exponential backoff
- Caches results to reduce API calls

### 2. Filtering
Jobs are filtered through multiple stages:

1. **Title blocking**: Removes developer/network/Linux roles
2. **Content matching**: Requires Windows OR VMware keywords
3. **Skill scoring**: Calculates match percentage based on:
   - Windows/Active Directory skills (35%)
   - VMware/vSphere skills (35%)
   - ITSM/Monitoring skills (20%)
   - Automation skills (10%)
4. **Minimum threshold**: Only keeps jobs above min_match_percent

### 3. Deduplication
- Uses SQLite with composite primary key (source, job_id)
- Updates existing jobs if seen again
- Tracks first_seen and last_seen timestamps

### 4. Notifications
- Generates rich HTML email reports
- Sends Slack/Teams notifications (if configured)
- Groups jobs by source and sorts by priority

## 📈 Metrics

The script tracks:
- `jobs_scraped`: Total jobs found
- `queries_completed`: Successful queries
- `queries_failed`: Failed queries
- `new_jobs_added`: New jobs in database
- `emails_sent`: Successful email sends
- `slack_notifications_sent`: Slack notifications
- Operation timings (scraping, database, email)

Metrics are saved to `job_data/metrics.json`

## 🐛 Troubleshooting

### "JobSpy not installed"
```bash
pip install python-jobspy
```

### "Missing EMAIL_USER / EMAIL_PASS / EMAIL_TO"
Set the environment variables:
```bash
export EMAIL_USER="your-email@gmail.com"
export EMAIL_PASS="your-app-password"
export EMAIL_TO="recipient@example.com"
```

### Gmail "Username and Password not accepted"
- Use an App Password, not your regular password
- Enable 2-Factor Authentication first
- Generate App Password in Google Account settings

### "Invalid EMAIL_TO format"
Ensure the email address is valid:
```bash
export EMAIL_TO="valid@email.com"
```

### No jobs found
- Adjust `min_match_percent` lower (e.g., 20)
- Increase `days_old` (e.g., 14)
- Check if locations/roles are correctly spelled
- Try `--test` mode to verify configuration

### Rate limiting issues
- Increase `batch_delay_min` and `batch_delay_max`
- Decrease `concurrency`
- Enable caching to reduce API calls

## 🔒 Security Best Practices

1. **Never commit credentials**: Use environment variables or secret managers
2. **Use App Passwords**: Don't use your main email password
3. **Restrict log access**: Logs may contain sanitized but sensitive info
4. **Review email recipients**: Ensure EMAIL_TO is correct
5. **Secure webhook URLs**: Don't share Slack/Teams webhooks publicly

## 🐳 Docker Support

### Build the image

```bash
docker build -t job-scraper .
```

### Run with environment variables

```bash
docker run -d \
  -e EMAIL_USER="your-email@gmail.com" \
  -e EMAIL_PASS="your-app-password" \
  -e EMAIL_TO="recipient@example.com" \
  -v $(pwd)/job_data:/app/job_data \
  job-scraper
```

### Using docker-compose

```bash
docker-compose up -d
```

## 📝 Example Output

### Email Report
- **New Openings**: Jobs found since last run, grouped by source
- **Recent Openings**: All jobs from last 72 hours
- Sorted by priority and match percentage
- Shows: priority score, match %, freshness, title, company, location, CTC, skills

### Console Output
```
╔══════════════════════════════════════════════════════════════════════════════╗
║                    JOB INTELLIGENCE AUTOMATION                               ║
║                     Windows/VMware Roles (Enhanced)                          ║
╚══════════════════════════════════════════════════════════════════════════════╝
2024-01-15 09:00:00 - INFO - Last run: 14-Jan-2024 09:00 AM
2024-01-15 09:00:00 - INFO - Current run: 15-Jan-2024 09:00 AM
2024-01-15 09:00:00 - INFO - Starting JobSpy scraping session
2024-01-15 09:00:00 - INFO - Total queries: 90 (6 roles × 5 locations × 3 sites)
...
2024-01-15 09:05:30 - INFO - Scraping complete: 147 relevant jobs found
2024-01-15 09:05:35 - INFO - New jobs added to database: 23
2024-01-15 09:05:40 - INFO - Email sent successfully to recipient@example.com
╔══════════════════════════════════════════════════════════════════════════════╗
║                              RUN COMPLETE                                    ║
╚══════════════════════════════════════════════════════════════════════════════╝
```

## 🤝 Contributing

Contributions welcome! Areas for improvement:
- Additional job sites/scrapers
- Better matching algorithms
- More notification channels
- Analytics dashboard
- Machine learning for job relevance

## 📄 License

MIT License - See LICENSE file for details

## 🙏 Acknowledgments

- [JobSpy](https://github.com/cullenwatson/JobSpy) for the job scraping library
- Built with improvements from debugging and enhancement analysis

## 📞 Support

For issues or questions:
1. Check the Troubleshooting section
2. Review logs in `job_data/logs/`
3. Run with `--verbose` flag for detailed output
4. Open an issue with logs and configuration (sanitized)

---

**Happy Job Hunting! 🎯**
