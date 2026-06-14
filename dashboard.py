#!/usr/bin/env python3
"""
Job Intelligence Dashboard v3
Reads from Supabase (cloud) with SQLite fallback for local dev.

Run:  streamlit run dashboard.py
"""

import os
import streamlit as st
import pandas as pd
import plotly.express as px
from datetime import datetime, timedelta

# ── DB backends ───────────────────────────────────────────────────────────────

try:
    from supabase import create_client
    HAS_SUPABASE = True
except ImportError:
    HAS_SUPABASE = False

# SQLite kept as local fallback (useful when running without Supabase creds)
import sqlite3
SQLITE_FILE = "job_data/jobs.db"

# ── Page config ───────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Job Intelligence Dashboard",
    page_icon="💼",
    layout="wide",
)

# ── Data loading ──────────────────────────────────────────────────────────────

@st.cache_data(ttl=300)
def load_jobs_supabase() -> pd.DataFrame:
    """Load all jobs from Supabase jobs table."""
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_ANON_KEY") or os.getenv("SUPABASE_SERVICE_KEY")
    if not (url and key and HAS_SUPABASE):
        return pd.DataFrame()
    try:
        client = create_client(url, key)
        result = (
            client.table("jobs")
            .select("*")
            .order("first_seen", desc=True)
            .limit(5000)
            .execute()
        )
        if not result.data:
            return pd.DataFrame()
        return pd.DataFrame(result.data)
    except Exception as e:
        st.warning(f"Supabase load error: {e}")
        return pd.DataFrame()


@st.cache_data(ttl=300)
def load_jobs_sqlite() -> pd.DataFrame:
    """Fallback: load from local SQLite."""
    if not os.path.exists(SQLITE_FILE):
        return pd.DataFrame()
    try:
        conn = sqlite3.connect(SQLITE_FILE)
        df   = pd.read_sql_query("SELECT * FROM jobs ORDER BY first_seen DESC", conn)
        conn.close()
        return df
    except Exception as e:
        st.warning(f"SQLite load error: {e}")
        return pd.DataFrame()


@st.cache_data(ttl=300)
def load_run_metrics() -> pd.DataFrame:
    """Load last 30 run metrics from Supabase (shows scrape health)."""
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_ANON_KEY") or os.getenv("SUPABASE_SERVICE_KEY")
    if not (url and key and HAS_SUPABASE):
        return pd.DataFrame()
    try:
        client = create_client(url, key)
        result = (
            client.table("run_metrics")
            .select("*")
            .order("run_at", desc=True)
            .limit(30)
            .execute()
        )
        return pd.DataFrame(result.data or [])
    except Exception:
        return pd.DataFrame()


def load_jobs() -> pd.DataFrame:
    """Prefer Supabase; fallback to SQLite."""
    df = load_jobs_supabase()
    if df.empty:
        df = load_jobs_sqlite()
        if not df.empty:
            st.info("ℹ️ Loaded from local SQLite (Supabase not configured or unreachable).")
    return df


# ── Tier helper ───────────────────────────────────────────────────────────────

def assign_tier(row) -> str:
    score = row.get("claude_score")
    if score is not None:
        if   score >= 75: return "🔥 Top"
        elif score >= 50: return "⭐ Good"
        else:             return "📋 Consider"
    pct = int(row.get("match_percent", 0))
    if   pct >= 70: return "🔥 Top"
    elif pct >= 45: return "⭐ Good"
    else:           return "📋 Consider"


# ── Main ──────────────────────────────────────────────────────────────────────

st.title("💼 Job Intelligence Dashboard v3")
st.caption("Powered by Supabase · Streamlit · Plotly · Claude API")
st.markdown("---")

# ── Load ──────────────────────────────────────────────────────────────────────
df = load_jobs()

if df.empty:
    st.error(
        "⚠️ No jobs found. Either:\n"
        "- Run `python search_jobs_v3.py` to scrape jobs, **or**\n"
        "- Set `SUPABASE_URL` and `SUPABASE_ANON_KEY` environment variables."
    )
    st.stop()

# ── Parse dates ───────────────────────────────────────────────────────────────
for col in ("first_seen", "last_seen"):
    if col in df.columns:
        df[col] = pd.to_datetime(df[col], utc=True, errors="coerce")

# ── Tier column ───────────────────────────────────────────────────────────────
df["tier"] = df.apply(assign_tier, axis=1)

# ── Sidebar filters ───────────────────────────────────────────────────────────
st.sidebar.header("🔍 Filters")

# Date range
date_range = st.sidebar.selectbox(
    "📅 Time Period",
    ["Last 24 Hours", "Last 7 Days", "Last 30 Days", "All Time"],
    index=1,
)
cutoff = None
if date_range == "Last 24 Hours":
    cutoff = datetime.now(tz=df["first_seen"].dt.tz) - timedelta(days=1)
elif date_range == "Last 7 Days":
    cutoff = datetime.now(tz=df["first_seen"].dt.tz) - timedelta(days=7)
elif date_range == "Last 30 Days":
    cutoff = datetime.now(tz=df["first_seen"].dt.tz) - timedelta(days=30)
if cutoff is not None:
    df = df[df["first_seen"] >= cutoff]

# Tier filter
all_tiers   = sorted(df["tier"].unique().tolist())
sel_tiers   = st.sidebar.multiselect("🏆 Tier", all_tiers, default=all_tiers)
if sel_tiers:
    df = df[df["tier"].isin(sel_tiers)]

# Source filter
all_sources = ["All"] + sorted(df["source"].dropna().unique().tolist())
sel_source  = st.sidebar.selectbox("📊 Source", all_sources)
if sel_source != "All":
    df = df[df["source"] == sel_source]

# Location filter
all_locs   = ["All"] + sorted(df["location_query"].dropna().unique().tolist())
sel_loc    = st.sidebar.selectbox("📍 Location", all_locs)
if sel_loc != "All":
    df = df[df["location_query"] == sel_loc]

# Match % slider
min_match = st.sidebar.slider("📊 Min Match %", 0, 100, 25)
df = df[df["match_percent"] >= min_match]

# AI score filter (only if claude_score column exists and has values)
if "claude_score" in df.columns and df["claude_score"].notna().any():
    min_ai = st.sidebar.slider("🤖 Min AI Score", 0, 100, 0)
    df = df[df["claude_score"].isna() | (df["claude_score"] >= min_ai)]

# Search box
search = st.sidebar.text_input("🔎 Search title / company")
if search:
    mask = (
        df["title"].str.contains(search, case=False, na=False) |
        df["company"].str.contains(search, case=False, na=False)
    )
    df = df[mask]

st.sidebar.markdown("---")
st.sidebar.caption(f"Showing {len(df):,} jobs")

# ── Top metrics ───────────────────────────────────────────────────────────────
col1, col2, col3, col4, col5 = st.columns(5)
col1.metric("🎯 Total Jobs",    len(df))
col2.metric("🔥 Top Picks",     len(df[df["tier"] == "🔥 Top"]))
col3.metric("⭐ Good Match",    len(df[df["tier"] == "⭐ Good"]))
col4.metric("🏢 Companies",     df["company"].nunique() if len(df) else 0)
avg_ai = df["claude_score"].mean() if "claude_score" in df.columns and df["claude_score"].notna().any() else None
avg_m  = df["match_percent"].mean() if len(df) else 0
col5.metric(
    "🤖 Avg AI Score" if avg_ai else "📊 Avg Match",
    f"{avg_ai:.0f}" if avg_ai else f"{avg_m:.1f}%"
)

st.markdown("---")

# ── Charts row 1 ─────────────────────────────────────────────────────────────
c1, c2, c3 = st.columns(3)

with c1:
    st.subheader("Tier Distribution")
    tier_counts = df["tier"].value_counts()
    fig = px.pie(
        values=tier_counts.values, names=tier_counts.index,
        color_discrete_map={"🔥 Top": "#27ae60", "⭐ Good": "#f39c12", "📋 Consider": "#7f8c8d"},
    )
    fig.update_traces(textposition="inside", textinfo="percent+label")
    st.plotly_chart(fig, use_container_width=True)

with c2:
    st.subheader("Jobs by Source")
    src_counts = df["source"].value_counts()
    fig = px.bar(
        x=src_counts.values, y=src_counts.index, orientation="h",
        labels={"x": "Jobs", "y": "Source"},
        color_discrete_sequence=["#667eea"],
    )
    st.plotly_chart(fig, use_container_width=True)

with c3:
    st.subheader("Top Locations")
    loc_counts = df["location_query"].value_counts().head(8)
    fig = px.bar(
        x=loc_counts.values, y=loc_counts.index, orientation="h",
        labels={"x": "Jobs", "y": "Location"},
        color_discrete_sequence=["#764ba2"],
    )
    st.plotly_chart(fig, use_container_width=True)

# ── Timeline ──────────────────────────────────────────────────────────────────
st.subheader("📈 Jobs Posted Over Time")
if len(df):
    df["date"] = df["first_seen"].dt.date
    timeline   = df.groupby(["date", "tier"]).size().reset_index(name="count")
    fig = px.line(
        timeline, x="date", y="count", color="tier",
        markers=True, labels={"date": "Date", "count": "Jobs"},
        color_discrete_map={"🔥 Top": "#27ae60", "⭐ Good": "#f39c12", "📋 Consider": "#7f8c8d"},
    )
    st.plotly_chart(fig, use_container_width=True)

# ── AI Score distribution (if available) ──────────────────────────────────────
if "claude_score" in df.columns and df["claude_score"].notna().any():
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("🤖 AI Score Distribution")
        fig = px.histogram(
            df.dropna(subset=["claude_score"]),
            x="claude_score", nbins=20,
            labels={"claude_score": "AI Score"},
            color_discrete_sequence=["#27ae60"],
        )
        st.plotly_chart(fig, use_container_width=True)
    with c2:
        st.subheader("📊 Match % Distribution")
        fig = px.histogram(
            df, x="match_percent", nbins=20,
            labels={"match_percent": "Match %"},
            color_discrete_sequence=["#764ba2"],
        )
        st.plotly_chart(fig, use_container_width=True)
else:
    st.subheader("📊 Match % Distribution")
    fig = px.histogram(df, x="match_percent", nbins=20, color_discrete_sequence=["#764ba2"])
    st.plotly_chart(fig, use_container_width=True)

# ── Top companies ─────────────────────────────────────────────────────────────
st.subheader("🏢 Top Hiring Companies")
top_co = df["company"].value_counts().head(15)
fig = px.bar(
    x=top_co.values, y=top_co.index, orientation="h",
    labels={"x": "Openings", "y": "Company"},
    color=top_co.values, color_continuous_scale="Purples",
)
st.plotly_chart(fig, use_container_width=True)

# ── Run metrics (if available) ────────────────────────────────────────────────
metrics_df = load_run_metrics()
if not metrics_df.empty:
    st.markdown("---")
    st.subheader("⚙️ Scraper Run History (last 30)")
    metrics_df["run_at"] = pd.to_datetime(metrics_df["run_at"], utc=True, errors="coerce")
    fig = px.bar(
        metrics_df.sort_values("run_at"),
        x="run_at", y=["new_jobs", "jobs_scraped"],
        labels={"run_at": "Run Time", "value": "Count", "variable": "Metric"},
        barmode="group",
    )
    st.plotly_chart(fig, use_container_width=True)

# ── Jobs table ────────────────────────────────────────────────────────────────
st.markdown("---")
st.subheader("📋 All Jobs")

display_cols = [
    c for c in [
        "tier", "claude_score", "match_percent", "title", "company",
        "location_query", "ctc", "source", "first_seen", "link", "skills_required"
    ] if c in df.columns
]

display_df = df[display_cols].copy().sort_values(
    ["tier", "match_percent"], ascending=[True, False]
)

rename_map = {
    "tier": "Tier", "claude_score": "AI Score", "match_percent": "Match %",
    "title": "Title", "company": "Company", "location_query": "Location",
    "ctc": "CTC", "source": "Source", "first_seen": "First Seen",
    "link": "Link", "skills_required": "Skills",
}
display_df = display_df.rename(columns=rename_map)

if "First Seen" in display_df.columns:
    display_df["First Seen"] = display_df["First Seen"].dt.strftime("%Y-%m-%d %H:%M")

col_config = {"Link": st.column_config.LinkColumn("Apply")}
if "Match %" in display_df.columns:
    col_config["Match %"] = st.column_config.NumberColumn(format="%d%%")
if "AI Score" in display_df.columns:
    col_config["AI Score"] = st.column_config.NumberColumn(format="%d")

st.dataframe(display_df, use_container_width=True, hide_index=True, column_config=col_config)

st.download_button(
    label="📥 Download CSV",
    data=display_df.to_csv(index=False),
    file_name=f"jobs_{datetime.now().strftime('%Y%m%d')}.csv",
    mime="text/csv",
)

# ── Footer ────────────────────────────────────────────────────────────────────
st.markdown("---")
st.markdown(
    "<div style='text-align:center;color:#666;font-size:12px;'>"
    "🤖 Job Intelligence Dashboard v3 · Supabase · Streamlit · Plotly · Claude API"
    "</div>",
    unsafe_allow_html=True,
)
