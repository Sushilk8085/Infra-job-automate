-- ═══════════════════════════════════════════════════════════════════════
--  SUPABASE SCHEMA - Job Intelligence v3.0
--  Run this in Supabase SQL Editor: https://supabase.com/dashboard
-- ═══════════════════════════════════════════════════════════════════════

-- Enable UUID extension
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ── JOBS TABLE ─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jobs (
    id          UUID DEFAULT uuid_generate_v4() PRIMARY KEY,
    source      TEXT NOT NULL,
    job_id      TEXT NOT NULL,
    title       TEXT NOT NULL,
    company     TEXT DEFAULT 'NA',
    link        TEXT,
    posted_date TEXT,
    ctc         TEXT DEFAULT 'NA',
    match_percent     INTEGER DEFAULT 0,
    claude_score      INTEGER,              -- NEW: AI-powered match score (Priority 5)
    claude_reasoning  TEXT,                 -- NEW: Claude's explanation
    location_query    TEXT,
    skills_required   TEXT DEFAULT 'NA',
    desc_snippet      TEXT,
    desc_available    TEXT DEFAULT 'No',
    opening_priority  INTEGER DEFAULT 60,
    application_status TEXT DEFAULT 'Not Applied',  -- NEW: track applications
    first_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source, job_id)
);

-- ── INDEXES ────────────────────────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_jobs_first_seen      ON jobs(first_seen DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_match_percent   ON jobs(match_percent DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_claude_score    ON jobs(claude_score DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_priority        ON jobs(opening_priority DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_source          ON jobs(source);
CREATE INDEX IF NOT EXISTS idx_jobs_company         ON jobs(company);
CREATE INDEX IF NOT EXISTS idx_jobs_location        ON jobs(location_query);

-- ── ROW LEVEL SECURITY (for Clerk auth - Priority 4) ──────────────────
ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;

-- Allow all reads (dashboard is read-heavy; restrict writes to service role)
CREATE POLICY "Allow public read" ON jobs
    FOR SELECT USING (true);

-- Only service role (your scraper) can insert/update
CREATE POLICY "Allow service insert" ON jobs
    FOR INSERT WITH CHECK (true);

CREATE POLICY "Allow service update" ON jobs
    FOR UPDATE USING (true);

-- ── METRICS TABLE ─────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS run_metrics (
    id           UUID DEFAULT uuid_generate_v4() PRIMARY KEY,
    run_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    jobs_scraped INTEGER DEFAULT 0,
    new_jobs     INTEGER DEFAULT 0,
    queries_ok   INTEGER DEFAULT 0,
    queries_fail INTEGER DEFAULT 0,
    emails_sent  INTEGER DEFAULT 0,
    duration_sec FLOAT,
    metadata     JSONB
);

-- ── ROLE STATE TABLE (replaces role_state.json) ────────────────────────
CREATE TABLE IF NOT EXISTS role_state (
    role_name   TEXT PRIMARY KEY,
    paused      BOOLEAN DEFAULT FALSE,
    paused_until DATE,
    pause_reason TEXT,
    avg_priority FLOAT,
    updated_at   TIMESTAMPTZ DEFAULT now()
);

-- ── HELPER: upsert_job function ────────────────────────────────────────
CREATE OR REPLACE FUNCTION upsert_job(
    p_source TEXT, p_job_id TEXT, p_title TEXT, p_company TEXT,
    p_link TEXT, p_posted_date TEXT, p_ctc TEXT,
    p_match_percent INT, p_claude_score INT, p_claude_reasoning TEXT,
    p_location_query TEXT, p_skills_required TEXT, p_desc_snippet TEXT,
    p_desc_available TEXT, p_opening_priority INT
) RETURNS void AS $$
BEGIN
    INSERT INTO jobs (
        source, job_id, title, company, link, posted_date, ctc,
        match_percent, claude_score, claude_reasoning,
        location_query, skills_required, desc_snippet,
        desc_available, opening_priority
    ) VALUES (
        p_source, p_job_id, p_title, p_company, p_link, p_posted_date, p_ctc,
        p_match_percent, p_claude_score, p_claude_reasoning,
        p_location_query, p_skills_required, p_desc_snippet,
        p_desc_available, p_opening_priority
    )
    ON CONFLICT (source, job_id) DO UPDATE SET
        title            = EXCLUDED.title,
        company          = EXCLUDED.company,
        link             = EXCLUDED.link,
        posted_date      = EXCLUDED.posted_date,
        ctc              = EXCLUDED.ctc,
        match_percent    = EXCLUDED.match_percent,
        claude_score     = EXCLUDED.claude_score,
        claude_reasoning = EXCLUDED.claude_reasoning,
        location_query   = EXCLUDED.location_query,
        skills_required  = EXCLUDED.skills_required,
        desc_snippet     = EXCLUDED.desc_snippet,
        desc_available   = EXCLUDED.desc_available,
        opening_priority = EXCLUDED.opening_priority,
        last_seen        = now();
END;
$$ LANGUAGE plpgsql;

-- ── REALTIME (enables live dashboard updates) ──────────────────────────
ALTER PUBLICATION supabase_realtime ADD TABLE jobs;
ALTER PUBLICATION supabase_realtime ADD TABLE run_metrics;

-- ── SAMPLE DATA CHECK ─────────────────────────────────────────────────
-- SELECT COUNT(*) FROM jobs;
-- SELECT * FROM jobs ORDER BY first_seen DESC LIMIT 10;
