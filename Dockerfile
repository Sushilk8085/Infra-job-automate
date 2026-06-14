FROM python:3.11-slim

# ── System dependencies ───────────────────────────────────────────────────────
RUN apt-get update && apt-get install -y \
    gcc \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ── Python dependencies ───────────────────────────────────────────────────────
COPY requirements_v3.txt .
RUN pip install --no-cache-dir -r requirements_v3.txt

# ── Application files ─────────────────────────────────────────────────────────
COPY search_jobs_v3.py .
COPY email_report_v3.py .
COPY config.yaml.template ./config.yaml

# ── Runtime directories ───────────────────────────────────────────────────────
RUN mkdir -p /app/job_data/logs /app/job_data/cache

# ── Environment ───────────────────────────────────────────────────────────────
ENV PYTHONUNBUFFERED=1

# ── Default command ───────────────────────────────────────────────────────────
CMD ["python", "search_jobs_v3.py"]
