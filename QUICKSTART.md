# Quick Start Guide

Get up and running in 5 minutes!

## Step 1: Install Dependencies

```bash
pip install -r requirements.txt
```

## Step 2: Set Up Gmail App Password

1. Go to [Google Account Security](https://myaccount.google.com/security)
2. Enable 2-Step Verification if not already enabled
3. Go to App Passwords
4. Create a new app password for "Mail"
5. Copy the 16-character password

## Step 3: Configure Environment Variables

Create a `.env` file (or export these):

```bash
export EMAIL_USER="your-email@gmail.com"
export EMAIL_PASS="xxxx xxxx xxxx xxxx"  # Your 16-char app password
export EMAIL_TO="where-to-send-reports@example.com"
```

Or on Windows:
```cmd
set EMAIL_USER=your-email@gmail.com
set EMAIL_PASS=xxxx xxxx xxxx xxxx
set EMAIL_TO=where-to-send-reports@example.com
```

## Step 4: Test the Script

Run in test mode first:

```bash
python search_jobs_enhanced.py --test --verbose
```

This will:
- Run only 1 query (fast)
- Show verbose output
- Help you verify everything is working

## Step 5: Run Full Scrape

If test succeeds, run the full scrape:

```bash
python search_jobs_enhanced.py
```

## Step 6: Check Your Email

You should receive an HTML email report with job listings!

## Step 7: Schedule Daily Runs

### On Linux/Mac:

```bash
# Edit crontab
crontab -e

# Add this line (runs daily at 9 AM)
0 9 * * * cd /path/to/scraper && python3 search_jobs_enhanced.py
```

### On Windows:

Use Task Scheduler:
1. Open Task Scheduler
2. Create Basic Task
3. Set trigger: Daily at 9:00 AM
4. Action: Start a program
5. Program: `python`
6. Arguments: `C:\path\to\search_jobs_enhanced.py`

## Customization

Edit `config.yaml` to change:
- Job roles to search
- Locations
- Filtering thresholds
- Email settings

## Troubleshooting

### "JobSpy not installed"
```bash
pip install python-jobspy
```

### "Missing environment variables"
Make sure you've set EMAIL_USER, EMAIL_PASS, and EMAIL_TO

### "Username and Password not accepted"
- Use App Password, not your regular Gmail password
- Make sure 2FA is enabled
- Check for typos in the password

### Still having issues?
Run with verbose mode:
```bash
python search_jobs_enhanced.py --test --verbose
```

Check the logs in `job_data/logs/`

## What's Next?

- Review the jobs in your email
- Fine-tune the filters in config.yaml
- Set up Slack notifications (optional)
- Schedule it to run daily

Happy job hunting! 🎯
