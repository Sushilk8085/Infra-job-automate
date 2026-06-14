#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════════════════╗
║       JOB INTELLIGENCE v3 — PREMIUM EMAIL + INTERACTIVE HTML REPORT         ║
║                                                                              ║
║  DROP-IN REPLACEMENT for send_email_report() in search_jobs_v3.py           ║
║                                                                              ║
║  Design: Dark-mode "Mission Control" intelligence dashboard aesthetic        ║
║  Email:  Rich HTML with animated stats, tier cards, skill tags               ║
║  Report: Full interactive SPA — search, sort, filter, dark/light toggle      ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import os
import re
import json
import smtplib
import logging
from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from collections import defaultdict, Counter
from typing import List, Dict, Optional
from pathlib import Path


# ═══════════════════════════════════════════════════════════════════════════
#  HELPERS
# ═══════════════════════════════════════════════════════════════════════════

def html_escape(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def safe_val(val, default: str = "NA") -> str:
    val = (str(val) if val is not None else "").strip()
    return val if val and val != "None" else default

def sanitize_for_logging(text: str) -> str:
    if not text:
        return text
    text = re.sub(r'[\w\.-]+@[\w\.-]+\.\w+', '[EMAIL]', text)
    text = re.sub(r'[a-zA-Z0-9]{32,}', '[TOKEN]', text)
    return text


# ═══════════════════════════════════════════════════════════════════════════
#  TIER & ROLE CLASSIFICATION
# ═══════════════════════════════════════════════════════════════════════════

def get_tier(row: Dict) -> str:
    score = row.get("claude_score")
    if score is not None:
        if   score >= 75: return "top"
        elif score >= 50: return "good"
        else:             return "consider"
    pct = int(row.get("match_percent", 0))
    if   pct >= 70: return "top"
    elif pct >= 45: return "good"
    else:           return "consider"

def get_role_type(row: Dict) -> str:
    text = (row.get("title","") + " " + row.get("desc_snippet","")).lower()
    has_win  = bool(re.search(r"windows|active.directory|ad.ds|wintel|server\s*20\d\d|o365|office\s*365|m365", text))
    has_vm   = bool(re.search(r"vmware|vsphere|vcenter|esxi|horizon|vdi", text))
    has_bkup = bool(re.search(r"netapp|ontap|backup|veeam|commvault|netbackup", text))
    
    # Return dominant tech type
    if has_bkup:   return "backup"
    elif has_vm:   return "vmware"
    elif has_win:  return "wintel"
    else:          return "mixed"

TIER_META = {
    "top":     {"label": "🔥 Top Picks",  "color": "#00d4aa", "glow": "rgba(0,212,170,.25)", "hex": "00d4aa"},
    "good":    {"label": "⭐ Good Match", "color": "#f5a623", "glow": "rgba(245,166,35,.25)",  "hex": "f5a623"},
    "consider":{"label": "📋 Consider",   "color": "#8892a4", "glow": "rgba(136,146,164,.15)","hex": "8892a4"},
}


# ═══════════════════════════════════════════════════════════════════════════
#  EMAIL HTML BUILDERS
# ═══════════════════════════════════════════════════════════════════════════

def _score_bar(pct: int, color: str) -> str:
    return (
        f'<div style="display:inline-flex;align-items:center;gap:5px;">'
        f'<div style="width:44px;height:5px;background:#2a2f3e;border-radius:3px;overflow:hidden;">'
        f'<div style="width:{pct}%;height:100%;background:{color};border-radius:3px;"></div></div>'
        f'<span style="font-weight:700;font-size:12px;color:{color};">{pct}%</span></div>'
    )

def _skill_tags(skills_str: str, limit: int = 5) -> str:
    tags = [s.strip() for s in (skills_str or "").split(",") if s.strip() and s.strip() != "NA"][:limit]
    if not tags:
        return '<span style="color:#555;font-size:11px;">—</span>'
    colors = ["#0d47a1","#1a237e","#4a148c","#006064","#01579b"]
    html = ""
    for i, tag in enumerate(tags):
        c = colors[i % len(colors)]
        html += (f'<span style="display:inline-block;background:{c};color:white;'
                 f'border-radius:4px;padding:2px 6px;font-size:10px;margin:1px;'
                 f'font-weight:600;">{html_escape(tag)}</span>')
    return html

def _source_dot(source: str) -> str:
    src = source.lower().replace("jobspy-","")
    colors = {"indeed":"#003a9b","linkedin":"#0077b5","google":"#ea4335"}
    c = colors.get(src, "#667eea")
    return f'<span style="display:inline-block;width:8px;height:8px;background:{c};border-radius:50%;margin-right:4px;"></span>'

def _ai_badge(score, reasoning: str = "") -> str:
    if score is None:
        return '<span style="color:#444;font-size:12px;">—</span>'
    c = "#00d4aa" if score >= 75 else "#f5a623" if score >= 50 else "#e05c5c"
    tip = html_escape(reasoning or "")
    return (f'<span title="{tip}" style="display:inline-block;background:rgba(255,255,255,.05);'
            f'border:1px solid {c};color:{c};border-radius:6px;padding:3px 8px;'
            f'font-weight:700;font-size:12px;">🤖 {score}</span>')

def render_email_job_card(r: Dict, idx: int, is_new: bool) -> str:
    tier  = get_tier(r)
    meta  = TIER_META[tier]
    rtype = get_role_type(r)
    rtype_colors = {"wintel":"#1565c0","vmware":"#2e7d32","backup":"#e65100","mixed":"#6a1b9a"}
    rtype_labels = {"wintel":"WIN","vmware":"VMW","backup":"BKUP","mixed":"MIX"}

    match_pct  = int(r.get("match_percent", 0))
    bar_color  = "#00d4aa" if match_pct >= 70 else "#f5a623" if match_pct >= 45 else "#e05c5c"
    link       = r.get("link","")
    posted     = str(r.get("posted_date","") or r.get("first_seen",""))[:10] or "—"
    company    = html_escape(safe_val(r.get("company","")))
    title      = html_escape(safe_val(r.get("title","")))
    ctc        = html_escape(safe_val(r.get("ctc","")))
    loc        = html_escape(safe_val(r.get("location_query","")))
    source     = r.get("source","").replace("JobSpy-","")

    new_badge = (
        '<span style="background:#e05c5c;color:white;border-radius:4px;padding:2px 6px;'
        'font-size:9px;font-weight:700;margin-right:4px;vertical-align:middle;">NEW</span>'
        if is_new else ""
    )
    rtype_badge = (
        f'<span style="background:{rtype_colors.get(rtype,"#555")};color:white;border-radius:4px;'
        f'padding:2px 6px;font-size:9px;font-weight:700;margin-right:4px;">'
        f'{rtype_labels.get(rtype,"MIX")}</span>'
    )
    apply_btn = (
        f'<a href="{html_escape(link)}" target="_blank" '
        f'style="display:inline-block;padding:6px 14px;background:linear-gradient(135deg,#667eea,#764ba2);'
        f'color:white;border-radius:8px;text-decoration:none;font-size:11px;font-weight:700;'
        f'white-space:nowrap;">Apply →</a>'
        if link else '<span style="color:#555;">—</span>'
    )

    row_bg = "#151b2b" if idx % 2 == 0 else "#111827"

    return f"""
    <tr style="background:{row_bg};border-bottom:1px solid #1e2a3e;">
      <td style="padding:10px 8px;text-align:center;vertical-align:middle;">
        {_ai_badge(r.get("claude_score"), r.get("claude_reasoning",""))}
      </td>
      <td style="padding:10px 8px;vertical-align:middle;">
        {_score_bar(match_pct, bar_color)}
      </td>
      <td style="padding:10px 8px;font-size:11px;color:#566;vertical-align:middle;white-space:nowrap;">
        {posted}
      </td>
      <td style="padding:10px 8px;vertical-align:middle;max-width:230px;">
        <div style="font-weight:600;color:#e2e8f0;font-size:13px;line-height:1.4;">
          {new_badge}{rtype_badge}{title}
        </div>
      </td>
      <td style="padding:10px 8px;color:#a0aec0;font-size:12px;vertical-align:middle;">
        {company}
      </td>
      <td style="padding:10px 8px;vertical-align:middle;">
        <span style="display:inline-flex;align-items:center;color:#7c8fa6;font-size:12px;">
          {_source_dot(source)}{loc}
        </span>
      </td>
      <td style="padding:10px 8px;color:#00d4aa;font-size:12px;font-weight:600;vertical-align:middle;">
        {ctc}
      </td>
      <td style="padding:10px 8px;vertical-align:middle;max-width:160px;">
        {_skill_tags(r.get("skills_required",""))}
      </td>
      <td style="padding:10px 8px;vertical-align:middle;">
        {apply_btn}
      </td>
    </tr>"""


def render_email_tier_section(label: str, color: str, glow: str, jobs: List[Dict],
                               new_ids: set, max_per: int) -> str:
    if not jobs:
        return ""
    sorted_jobs = sorted(
        jobs,
        key=lambda x: (int(x.get("claude_score") or x.get("opening_priority", 0)),
                       int(x.get("match_percent", 0))),
        reverse=True
    )[:max_per]

    rows = "".join(render_email_job_card(j, i, j.get("job_id","") in new_ids)
                   for i, j in enumerate(sorted_jobs))

    return f"""
    <div style="margin:28px 0;">
      <!-- Tier Header -->
      <div style="display:flex;align-items:center;gap:12px;padding:14px 20px;
                  background:linear-gradient(90deg,{glow},transparent);
                  border-left:4px solid {color};border-radius:0 10px 10px 0;margin-bottom:2px;">
        <span style="font-size:20px;">{label.split()[0]}</span>
        <div>
          <span style="color:{color};font-size:16px;font-weight:700;">{label[2:]}</span>
          <span style="color:#566;font-size:12px;margin-left:8px;">
            {len(sorted_jobs)} job{"s" if len(sorted_jobs)!=1 else ""}
          </span>
        </div>
      </div>
      <!-- Table -->
      <table cellpadding="0" cellspacing="0"
             style="width:100%;border-collapse:collapse;font-size:13px;border-radius:0 0 10px 10px;overflow:hidden;">
        <thead>
          <tr style="background:#1e2a3e;">
            <th style="padding:10px 8px;color:#7c8fa6;font-size:11px;font-weight:700;text-align:center;white-space:nowrap;">🤖 AI SCORE</th>
            <th style="padding:10px 8px;color:#7c8fa6;font-size:11px;font-weight:700;white-space:nowrap;">📊 MATCH</th>
            <th style="padding:10px 8px;color:#7c8fa6;font-size:11px;font-weight:700;white-space:nowrap;">📅 POSTED</th>
            <th style="padding:10px 8px;color:#7c8fa6;font-size:11px;font-weight:700;">💼 TITLE</th>
            <th style="padding:10px 8px;color:#7c8fa6;font-size:11px;font-weight:700;">🏢 COMPANY</th>
            <th style="padding:10px 8px;color:#7c8fa6;font-size:11px;font-weight:700;">📍 LOCATION</th>
            <th style="padding:10px 8px;color:#7c8fa6;font-size:11px;font-weight:700;white-space:nowrap;">💰 CTC</th>
            <th style="padding:10px 8px;color:#7c8fa6;font-size:11px;font-weight:700;">🛠 SKILLS</th>
            <th style="padding:10px 8px;color:#7c8fa6;font-size:11px;font-weight:700;">🔗</th>
          </tr>
        </thead>
        <tbody>
          {rows}
        </tbody>
      </table>
    </div>"""


def render_email_stats_bar(new_jobs: List[Dict], recent_jobs: List[Dict]) -> str:
    n_top   = sum(1 for j in new_jobs    if get_tier(j) == "top")
    n_good  = sum(1 for j in new_jobs    if get_tier(j) == "good")
    r_top   = sum(1 for j in recent_jobs if get_tier(j) == "top")
    locs    = len({j.get("location_query") for j in recent_jobs if j.get("location_query")})
    cos     = len({j.get("company") for j in recent_jobs if j.get("company")})
    avg_m   = int(sum(j.get("match_percent",0) for j in recent_jobs) / max(len(recent_jobs),1))

    def card(val, label, color):
        return (f'<td style="text-align:center;padding:18px 12px;'
                f'border-right:1px solid rgba(255,255,255,.06);">'
                f'<div style="font-size:30px;font-weight:800;color:{color};'
                f'letter-spacing:-1px;">{val}</div>'
                f'<div style="font-size:10px;color:#566;margin-top:4px;'
                f'text-transform:uppercase;letter-spacing:.5px;">{label}</div>'
                f'</td>')

    return f"""
    <table cellpadding="0" cellspacing="0"
           style="width:100%;background:linear-gradient(135deg,#0f1623,#151b2b);
                  border-radius:14px;margin:20px 0;border:1px solid #1e2a3e;">
      <tr>
        {card(len(new_jobs),    "🆕 New Jobs",     "#e2e8f0")}
        {card(n_top,            "🔥 Top Picks",    "#00d4aa")}
        {card(n_good,           "⭐ Good Match",   "#f5a623")}
        {card(len(recent_jobs), "🕒 Recent 72h",   "#e2e8f0")}
        {card(r_top,            "🎯 Recent Top",   "#00d4aa")}
        {card(locs,             "📍 Locations",    "#e2e8f0")}
        {card(cos,              "🏢 Companies",    "#e2e8f0")}
        {card(f"{avg_m}%",      "📊 Avg Match",    "#667eea")}
      </tr>
    </table>"""


def render_email_section(title: str, icon: str, jobs: List[Dict],
                          new_ids: set, max_per: int) -> str:
    if not jobs:
        return (f'<div style="padding:20px;text-align:center;color:#444;'
                f'background:#0f1623;border-radius:10px;border:1px solid #1e2a3e;margin:16px 0;">'
                f'No jobs in this section yet.</div>')

    by_tier = {"top":[],"good":[],"consider":[]}
    for j in jobs:
        by_tier[get_tier(j)].append(j)

    sections_html = "".join(
        render_email_tier_section(
            TIER_META[t]["label"], TIER_META[t]["color"],
            TIER_META[t]["glow"], by_tier[t], new_ids, max_per
        )
        for t in ["top","good","consider"]
    )

    return f"""
    <div style="margin:32px 0;">
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:6px;">
        <span style="font-size:22px;">{icon}</span>
        <h3 style="color:#e2e8f0;font-size:18px;font-weight:700;margin:0;">{html_escape(title)}</h3>
        <span style="background:#1e2a3e;color:#667eea;border-radius:20px;padding:2px 10px;
                     font-size:11px;font-weight:700;">{len(jobs)}</span>
      </div>
      <div style="height:2px;background:linear-gradient(90deg,#667eea,#764ba2,transparent);
                  margin-bottom:16px;border-radius:1px;"></div>
      {sections_html}
    </div>"""


def build_email_html(new_items, recent_items, last_run, run_now,
                      claude_insights_html, config) -> str:
    max_new    = config.get("email","max_new_per_source",    default=80)
    max_recent = config.get("email","max_recent_per_source", default=100)
    recent_hrs = config.get("email","recent_window_hours",   default=72)
    new_ids    = {j.get("job_id","") for j in new_items}

    stats_bar     = render_email_stats_bar(new_items, recent_items)
    new_section   = render_email_section(
        f"New Jobs — {len(new_items)} since {last_run.strftime('%d %b %I:%M %p')}",
        "🆕", new_items, new_ids, max_new
    )
    recent_section = render_email_section(
        f"Recent Jobs — last {recent_hrs}h ({len(recent_items)} total)",
        "🕒", recent_items, new_ids, max_recent
    )

    # Top companies & skills summary
    top_cos    = Counter(j.get("company","") for j in recent_items if j.get("company","") not in ("","NA")).most_common(8)
    top_skills = Counter()
    for j in recent_items:
        for s in (j.get("skills_required","") or "").split(","):
            s = s.strip()
            if s and s != "NA":
                top_skills[s] += 1
    top_skills_list = top_skills.most_common(10)

    company_pills = "".join(
        f'<span style="display:inline-block;background:#1e2a3e;color:#a0aec0;'
        f'border:1px solid #2d3748;border-radius:20px;padding:4px 12px;'
        f'font-size:11px;margin:3px;">{html_escape(c)} <b style="color:#667eea">({n})</b></span>'
        for c, n in top_cos
    )
    skill_pills = "".join(
        f'<span style="display:inline-block;background:#0d1b35;color:#7dd3fc;'
        f'border:1px solid #1e3a5f;border-radius:4px;padding:3px 10px;'
        f'font-size:11px;margin:2px;font-weight:600;">{html_escape(s)}</span>'
        for s, _ in top_skills_list
    )

    market_section = f"""
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;margin:24px 0;">
      <div style="background:#0f1623;border:1px solid #1e2a3e;border-radius:12px;padding:18px;">
        <div style="font-size:11px;color:#566;font-weight:700;text-transform:uppercase;
                    letter-spacing:.5px;margin-bottom:12px;">🏢 Top Hiring Companies</div>
        <div>{company_pills if company_pills else '<span style="color:#444;">No data</span>'}</div>
      </div>
      <div style="background:#0f1623;border:1px solid #1e2a3e;border-radius:12px;padding:18px;">
        <div style="font-size:11px;color:#566;font-weight:700;text-transform:uppercase;
                    letter-spacing:.5px;margin-bottom:12px;">🛠 Most Demanded Skills</div>
        <div>{skill_pills if skill_pills else '<span style="color:#444;">No data</span>'}</div>
      </div>
    </div>""" if (top_cos or top_skills_list) else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Job Intelligence Report</title>
</head>
<body style="margin:0;padding:0;background:#080e1a;font-family:'Segoe UI',system-ui,sans-serif;">

<!-- Outer wrapper -->
<table cellpadding="0" cellspacing="0" width="100%"
       style="background:#080e1a;padding:20px 0;">
<tr><td align="center">
<table cellpadding="0" cellspacing="0" width="100%"
       style="max-width:1360px;background:#0d1117;border-radius:18px;
              overflow:hidden;border:1px solid #1e2a3e;">

  <!-- ── HEADER ── -->
  <tr>
    <td style="background:linear-gradient(135deg,#0f1e3d 0%,#1a1040 50%,#0f2535 100%);
               padding:36px 40px;position:relative;overflow:hidden;">
      <!-- Decorative grid -->
      <div style="position:absolute;inset:0;opacity:.04;
                  background-image:linear-gradient(#667eea 1px,transparent 1px),
                  linear-gradient(90deg,#667eea 1px,transparent 1px);
                  background-size:40px 40px;"></div>
      <table cellpadding="0" cellspacing="0" width="100%">
        <tr>
          <td>
            <div style="font-size:11px;color:#667eea;font-weight:700;letter-spacing:2px;
                        text-transform:uppercase;margin-bottom:8px;">⚡ JOB INTELLIGENCE v3</div>
            <h1 style="margin:0;font-size:28px;font-weight:800;color:#e2e8f0;
                       letter-spacing:-0.5px;">Daily Opportunities Report</h1>
            <p style="margin:8px 0 0;color:#566;font-size:13px;">
              {run_now.strftime('%A, %d %B %Y  %I:%M %p IST')}
              &nbsp;·&nbsp; {len(new_items)} new &nbsp;·&nbsp; {len(recent_items)} recent
            </p>
          </td>
          <td align="right" style="vertical-align:middle;min-width:160px;">
            <div style="background:rgba(102,126,234,.12);border:1px solid rgba(102,126,234,.3);
                        border-radius:12px;padding:12px 20px;text-align:center;display:inline-block;">
              <div style="font-size:32px;font-weight:800;color:#667eea;">{len(new_items)}</div>
              <div style="font-size:10px;color:#566;text-transform:uppercase;letter-spacing:.5px;">New Today</div>
            </div>
          </td>
        </tr>
      </table>
    </td>
  </tr>

  <!-- ── BODY ── -->
  <tr>
    <td style="padding:28px 40px;">

      {stats_bar}
      {claude_insights_html}
      {market_section}

      <!-- Divider -->
      <div style="height:1px;background:linear-gradient(90deg,transparent,#1e2a3e,transparent);
                  margin:28px 0;"></div>

      {new_section}

      <div style="height:1px;background:linear-gradient(90deg,transparent,#1e2a3e,transparent);
                  margin:28px 0;"></div>

      {recent_section}

      <!-- Footer -->
      <div style="margin-top:36px;padding-top:20px;border-top:1px solid #1e2a3e;
                  text-align:center;">
        <p style="color:#2d3748;font-size:11px;letter-spacing:.5px;">
          JOB INTELLIGENCE v3 · Supabase · GitHub Actions · Better Stack · Claude AI
        </p>
      </div>

    </td>
  </tr>

</table>
</td></tr>
</table>
</body>
</html>"""


# ═══════════════════════════════════════════════════════════════════════════
#  INTERACTIVE HTML REPORT — PREMIUM DARK MISSION CONTROL
# ═══════════════════════════════════════════════════════════════════════════

def generate_interactive_html_report(
    new_jobs: List[Dict],
    recent_jobs: List[Dict],
    run_now: datetime
) -> str:
    """
    Full standalone SPA with live search/filter/sort, dark/light toggle,
    animated stats counters, skill cloud, and company breakdown.
    """
    # Deduplicate, new_jobs take precedence
    all_map = {j.get("job_id", j.get("title","")): j for j in (recent_jobs + new_jobs)}
    all_map.update({j.get("job_id", j.get("title","")): j for j in new_jobs})
    all_jobs_list = list(all_map.values())

    new_ids = {j.get("job_id","") for j in new_jobs}

    jobs_json = json.dumps([
        {
            "id":        j.get("job_id",""),
            "title":     j.get("title",""),
            "company":   j.get("company","") or "NA",
            "location":  j.get("location_query","") or "NA",
            "source":    j.get("source","").replace("JobSpy-",""),
            "match":     int(j.get("match_percent",0)),
            "ai_score":  j.get("claude_score"),
            "ctc":       j.get("ctc","") or "NA",
            "skills":    j.get("skills_required","") or "",
            "link":      j.get("link","") or "",
            "posted":    str(j.get("posted_date","") or j.get("first_seen",""))[:10],
            "tier":      get_tier(j),
            "role_type": get_role_type(j),
            "is_new":    j.get("job_id","") in new_ids,
            "reasoning": j.get("claude_reasoning","") or "",
            "priority":  int(j.get("opening_priority",60)),
        }
        for j in all_jobs_list
    ], ensure_ascii=False)

    locations = sorted({j.get("location_query","") for j in all_jobs_list if j.get("location_query","")})
    sources   = sorted({j.get("source","").replace("JobSpy-","") for j in all_jobs_list if j.get("source","")})
    date_str  = run_now.strftime("%d %b %Y  %I:%M %p IST")

    loc_opts    = "".join(f'<option value="{html_escape(l)}">{html_escape(l)}</option>' for l in locations)
    source_opts = "".join(f'<option value="{html_escape(s)}">{html_escape(s.capitalize())}</option>' for s in sources)

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Job Intelligence — {date_str}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Space+Mono:wght@400;700&family=DM+Sans:wght@300;400;500;600;700;800&display=swap" rel="stylesheet">
<style>
/* ═══ DESIGN TOKENS ═══════════════════════════════════════════════════════ */
:root {{
  --bg:          #070c18;
  --surface:     #0d1117;
  --surface2:    #0f1623;
  --surface3:    #151b2b;
  --border:      #1e2a3e;
  --border2:     #2d3748;
  --text:        #e2e8f0;
  --text2:       #a0aec0;
  --text3:       #566;
  --primary:     #667eea;
  --primary2:    #764ba2;
  --accent-teal: #00d4aa;
  --accent-gold: #f5a623;
  --accent-red:  #e05c5c;
  --win:         #3b82f6;
  --vm:          #ef4444;
  --mix:         #a855f7;
  --top:         #00d4aa;
  --good:        #f5a623;
  --consider:    #8892a4;
  --radius:      12px;
  --font-head:   'Space Mono', monospace;
  --font-body:   'DM Sans', sans-serif;
  --glow-teal:   0 0 20px rgba(0,212,170,.2);
  --glow-blue:   0 0 20px rgba(102,126,234,.2);
}}
[data-theme="light"] {{
  --bg:       #f0f4ff;
  --surface:  #ffffff;
  --surface2: #f8faff;
  --surface3: #eef2ff;
  --border:   #e0e7ff;
  --border2:  #c7d2fe;
  --text:     #1e293b;
  --text2:    #475569;
  --text3:    #94a3b8;
}}

/* ═══ RESET ════════════════════════════════════════════════════════════════ */
*, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
html {{ scroll-behavior: smooth; }}
body {{
  font-family: var(--font-body);
  background: var(--bg);
  color: var(--text);
  min-height: 100vh;
  font-size: 14px;
  line-height: 1.6;
  transition: background .3s, color .3s;
}}

/* ═══ SCROLLBAR ════════════════════════════════════════════════════════════ */
::-webkit-scrollbar {{ width: 6px; height: 6px; }}
::-webkit-scrollbar-track {{ background: var(--surface); }}
::-webkit-scrollbar-thumb {{ background: var(--border2); border-radius: 3px; }}
::-webkit-scrollbar-thumb:hover {{ background: var(--primary); }}

/* ═══ LAYOUT ════════════════════════════════════════════════════════════════ */
.header {{
  background: linear-gradient(135deg, #0a1628 0%, #120d35 50%, #0a1f2e 100%);
  border-bottom: 1px solid var(--border);
  padding: 28px 32px;
  position: relative;
  overflow: hidden;
}}
.header::before {{
  content: '';
  position: absolute;
  inset: 0;
  background-image:
    radial-gradient(circle at 20% 50%, rgba(102,126,234,.08) 0%, transparent 50%),
    radial-gradient(circle at 80% 50%, rgba(0,212,170,.05) 0%, transparent 50%);
  pointer-events: none;
}}
.header-grid {{ display: flex; align-items: center; gap: 24px; position: relative; max-width: 1600px; margin: 0 auto; }}
.header-dot {{
  width: 10px; height: 10px; border-radius: 50%;
  background: var(--accent-teal);
  box-shadow: 0 0 12px rgba(0,212,170,.6);
  animation: pulse 2s ease-in-out infinite;
}}
@keyframes pulse {{ 0%,100%{{opacity:1;transform:scale(1)}} 50%{{opacity:.5;transform:scale(.8)}} }}
.header-title {{ font-family: var(--font-head); font-size: 22px; font-weight: 700; letter-spacing: -.5px; }}
.header-sub {{ color: var(--text3); font-size: 12px; margin-top: 3px; letter-spacing: .5px; }}
.header-actions {{ margin-left: auto; display: flex; gap: 10px; align-items: center; }}

.container {{ max-width: 1600px; margin: 0 auto; padding: 24px 32px; }}

/* ═══ STATS GRID ═══════════════════════════════════════════════════════════ */
.stats-grid {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 14px;
  margin-bottom: 24px;
}}
.stat-card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 18px 16px;
  text-align: center;
  position: relative;
  overflow: hidden;
  transition: transform .2s, box-shadow .2s;
  cursor: default;
}}
.stat-card:hover {{ transform: translateY(-2px); box-shadow: var(--glow-blue); }}
.stat-card::before {{
  content: '';
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 2px;
  background: linear-gradient(90deg, var(--primary), var(--primary2));
}}
.stat-card.teal::before  {{ background: linear-gradient(90deg, var(--accent-teal), #00b894); }}
.stat-card.gold::before  {{ background: linear-gradient(90deg, var(--accent-gold), #e67e22); }}
.stat-card.red::before   {{ background: linear-gradient(90deg, var(--accent-red), #c0392b); }}
.stat-val  {{ font-family: var(--font-head); font-size: 30px; font-weight: 700; line-height: 1; }}
.stat-lbl  {{ font-size: 10px; color: var(--text3); text-transform: uppercase; letter-spacing: .6px; margin-top: 6px; }}

/* ═══ FILTER PANEL ═══════════════════════════════════════════════════════ */
.filter-panel {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 20px 24px;
  margin-bottom: 18px;
}}
.filter-top {{
  display: grid;
  grid-template-columns: 2.5fr 1fr 1fr 1fr 1fr 1fr 80px;
  gap: 12px;
  align-items: end;
}}
@media (max-width: 900px) {{
  .filter-top {{ grid-template-columns: 1fr 1fr; }}
  .filter-panel .reset-btn {{ grid-column: span 2; }}
}}
.filter-label {{
  font-size: 10px; font-weight: 700; color: var(--text3);
  text-transform: uppercase; letter-spacing: .5px;
  margin-bottom: 6px;
}}
.filter-input, .filter-select {{
  width: 100%;
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 9px 12px;
  color: var(--text);
  font-size: 13px;
  font-family: var(--font-body);
  outline: none;
  transition: border .2s, box-shadow .2s;
}}
.filter-input:focus, .filter-select:focus {{
  border-color: var(--primary);
  box-shadow: 0 0 0 3px rgba(102,126,234,.15);
}}
.filter-select option {{ background: var(--surface2); color: var(--text); }}

/* Tier toggles */
.tier-row {{ display: flex; align-items: center; gap: 10px; margin-top: 14px; flex-wrap: wrap; }}
.tier-lbl {{ font-size: 10px; font-weight: 700; color: var(--text3); text-transform: uppercase; letter-spacing: .5px; }}
.tier-btn {{
  padding: 7px 18px; border-radius: 20px;
  border: 1.5px solid; cursor: pointer;
  font-weight: 700; font-size: 12px;
  font-family: var(--font-body);
  transition: all .2s; background: transparent;
}}
.tier-btn.top     {{ border-color: var(--top);     color: var(--top);     }}
.tier-btn.good    {{ border-color: var(--good);    color: var(--good);    }}
.tier-btn.consider{{ border-color: var(--consider);color: var(--consider);}}
.tier-btn.active.top     {{ background: var(--top);     color: #000; box-shadow: 0 0 14px rgba(0,212,170,.35); }}
.tier-btn.active.good    {{ background: var(--good);    color: #000; box-shadow: 0 0 14px rgba(245,166,35,.35); }}
.tier-btn.active.consider{{ background: var(--consider);color: #fff; }}

/* ═══ RESULT BAR ══════════════════════════════════════════════════════════ */
.result-bar {{
  display: flex; align-items: center; justify-content: space-between;
  padding: 10px 16px;
  background: var(--surface2);
  border-radius: 8px;
  margin-bottom: 14px;
  font-size: 12px; color: var(--text3);
}}
.result-bar b {{ color: var(--text); }}

/* ═══ TABLE ══════════════════════════════════════════════════════════════ */
.table-wrap {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
}}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
thead tr {{ background: var(--surface3); }}
thead th {{
  padding: 11px 10px; color: var(--text3);
  font-size: 10px; font-weight: 700; text-align: left;
  text-transform: uppercase; letter-spacing: .5px;
  cursor: pointer; user-select: none;
  white-space: nowrap;
  border-bottom: 1px solid var(--border);
  transition: color .15s;
}}
thead th:hover {{ color: var(--primary); }}
thead th.sort-asc::after  {{ content: ' ▲'; font-size: 8px; color: var(--primary); }}
thead th.sort-desc::after {{ content: ' ▼'; font-size: 8px; color: var(--primary); }}
tbody tr {{ border-bottom: 1px solid var(--border); transition: background .15s; }}
tbody tr:nth-child(even) {{ background: var(--surface2); }}
tbody tr:hover {{ background: var(--surface3) !important; }}
tbody tr.hidden {{ display: none; }}
tbody td {{ padding: 10px 10px; vertical-align: middle; }}

/* ═══ BADGES ══════════════════════════════════════════════════════════════ */
.badge {{
  display: inline-block; padding: 2px 7px; border-radius: 4px;
  font-size: 9px; font-weight: 700; text-transform: uppercase;
  letter-spacing: .3px; margin-right: 3px;
}}
.badge-wintel  {{ background: rgba(59,130,246,.15); color: #60a5fa; border: 1px solid rgba(59,130,246,.3); }}
.badge-vmware  {{ background: rgba(34,197,94,.15);  color: #4ade80; border: 1px solid rgba(34,197,94,.3); }}
.badge-backup  {{ background: rgba(249,115,22,.15);  color: #fb923c; border: 1px solid rgba(249,115,22,.3); }}
.badge-mixed   {{ background: rgba(168,85,247,.15); color: #c084fc; border: 1px solid rgba(168,85,247,.3); }}
.badge-new     {{ background: rgba(224,92,92,.2);   color: #fca5a5; border: 1px solid rgba(224,92,92,.4); }}
.badge-top     {{ background: rgba(0,212,170,.15);  color: #5eead4; border: 1px solid rgba(0,212,170,.3); }}
.badge-good    {{ background: rgba(245,166,35,.15); color: #fcd34d; border: 1px solid rgba(245,166,35,.3); }}
.badge-consider{{ background: rgba(136,146,164,.1); color: #94a3b8; border: 1px solid rgba(136,146,164,.2); }}

/* ═══ MATCH BAR ═══════════════════════════════════════════════════════════ */
.match-bar {{ display: flex; align-items: center; gap: 7px; }}
.bar-outer {{ width: 52px; height: 5px; background: var(--border2); border-radius: 3px; overflow: hidden; }}
.bar-inner {{ height: 100%; border-radius: 3px; }}

/* ═══ BUTTONS ══════════════════════════════════════════════════════════════ */
.btn {{
  padding: 9px 18px; border-radius: 8px; border: none;
  cursor: pointer; font-weight: 700; font-size: 12px;
  font-family: var(--font-body); letter-spacing: .3px;
  transition: all .2s;
}}
.btn-primary {{ background: linear-gradient(135deg, var(--primary), var(--primary2)); color: white; }}
.btn-primary:hover {{ transform: translateY(-1px); box-shadow: var(--glow-blue); }}
.btn-ghost {{
  background: var(--surface2); color: var(--text2);
  border: 1px solid var(--border);
}}
.btn-ghost:hover {{ border-color: var(--primary); color: var(--primary); }}
.btn-icon {{
  width: 36px; height: 36px; border-radius: 8px; border: 1px solid var(--border);
  background: var(--surface2); cursor: pointer;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 15px; transition: all .2s; color: var(--text2);
}}
.btn-icon:hover {{ border-color: var(--primary); color: var(--primary); }}

.apply-btn {{
  display: inline-block; padding: 6px 14px;
  background: linear-gradient(135deg, var(--primary), var(--primary2));
  color: white; border-radius: 8px; text-decoration: none;
  font-size: 11px; font-weight: 700; white-space: nowrap;
  transition: all .2s;
}}
.apply-btn:hover {{ transform: translateY(-1px); box-shadow: var(--glow-blue); }}

/* ═══ SKILL TAGS ═══════════════════════════════════════════════════════════ */
.skill-tag {{
  display: inline-block; padding: 2px 7px;
  background: rgba(102,126,234,.1); color: #818cf8;
  border: 1px solid rgba(102,126,234,.2);
  border-radius: 4px; font-size: 10px; font-weight: 600;
  margin: 1px;
}}

/* ═══ AI SCORE ══════════════════════════════════════════════════════════════ */
.ai-score {{
  display: inline-block; padding: 3px 10px;
  border-radius: 6px; font-weight: 700; font-size: 12px;
  border: 1px solid; cursor: help;
  font-family: var(--font-head);
}}

/* ═══ NO DATA ═══════════════════════════════════════════════════════════════ */
.no-data {{
  text-align: center; padding: 60px 20px;
  color: var(--text3); font-size: 15px;
}}
.no-data .icon {{ font-size: 40px; margin-bottom: 12px; }}

/* ═══ TABS ══════════════════════════════════════════════════════════════════ */
.tabs {{ display: flex; gap: 4px; margin-bottom: 16px; }}
.tab {{
  padding: 8px 20px; border-radius: 8px; cursor: pointer;
  font-size: 13px; font-weight: 600; transition: all .2s;
  background: var(--surface); border: 1px solid var(--border);
  color: var(--text3);
}}
.tab.active {{
  background: var(--primary); color: white;
  border-color: var(--primary);
}}

/* ═══ INSIGHTS ══════════════════════════════════════════════════════════════ */
.insight-grid {{
  display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 14px; margin-bottom: 24px;
}}
.insight-card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 20px;
  position: relative; overflow: hidden;
}}
.insight-card::before {{
  content: '';
  position: absolute; top: 0; left: 0; width: 3px; height: 100%;
}}
.insight-card.teal::before  {{ background: var(--top); }}
.insight-card.gold::before  {{ background: var(--good); }}
.insight-card.blue::before  {{ background: var(--primary); }}

/* ═══ THEME ANIMATION ═══════════════════════════════════════════════════════ */
* {{ transition: background-color .3s, border-color .3s, color .3s; }}
/* but not these: */
.tier-btn, .apply-btn, .btn {{ transition: all .2s; }}
</style>
</head>
<body>

<!-- ── HEADER ─────────────────────────────────────────────────────────── -->
<div class="header">
  <div class="header-grid">
    <div class="header-dot"></div>
    <div>
      <div class="header-title">JOB INTELLIGENCE</div>
      <div class="header-sub">Mission Control · {date_str} · {len(all_jobs_list)} jobs indexed</div>
    </div>
    <div class="header-actions">
      <button class="btn-icon" onclick="toggleTheme()" title="Toggle theme" id="themeBtn">🌙</button>
      <button class="btn btn-ghost" onclick="exportCSV()">⬇ Export CSV</button>
      <button class="btn btn-primary" onclick="resetFilters()">↺ Reset</button>
    </div>
  </div>
</div>

<div class="container">

  <!-- ── STATS ──────────────────────────────────────────────────────────── -->
  <div class="stats-grid" id="statsGrid"></div>

  <!-- ── TABS ───────────────────────────────────────────────────────────── -->
  <div class="tabs">
    <div class="tab active" onclick="switchTab('all',this)">🗂 All Jobs</div>
    <div class="tab" onclick="switchTab('new',this)">🆕 New Only</div>
    <div class="tab" onclick="switchTab('top',this)">🔥 Top Picks</div>
    <div class="tab" onclick="switchTab('insights',this)">📊 Insights</div>
  </div>

  <!-- ── FILTER PANEL ───────────────────────────────────────────────────── -->
  <div class="filter-panel" id="filterPanel">
    <div class="filter-top">
      <div>
        <div class="filter-label">🔍 Search title · company · skills</div>
        <input class="filter-input" id="searchInput" type="text"
               placeholder="e.g. VMware Administrator, Infosys, PowerShell…"
               oninput="applyFilters()">
      </div>
      <div>
        <div class="filter-label">📍 Location</div>
        <select class="filter-select" id="locationSelect" onchange="applyFilters()">
          <option value="">All Locations</option>
          {loc_opts}
        </select>
      </div>
      <div>
        <div class="filter-label">📊 Source</div>
        <select class="filter-select" id="sourceSelect" onchange="applyFilters()">
          <option value="">All Sources</option>
          {source_opts}
        </select>
      </div>
      <div>
        <div class="filter-label">🖥 Role Type</div>
        <select class="filter-select" id="roleSelect" onchange="applyFilters()">
          <option value="">All Types</option>
          <option value="wintel">Wintel / O365</option>
          <option value="vmware">VMware</option>
          <option value="backup">NetApp / Backup</option>
          <option value="mixed">Mixed</option>
        </select>
      </div>
      <div>
        <div class="filter-label">📈 Min Match %</div>
        <input class="filter-input" id="matchInput" type="number"
               min="0" max="100" value="0" oninput="applyFilters()">
      </div>
      <div>
        <div class="filter-label">🤖 Min AI Score</div>
        <input class="filter-input" id="aiInput" type="number"
               min="0" max="100" value="0" oninput="applyFilters()">
      </div>
      <div style="display:flex;flex-direction:column;justify-content:flex-end;">
        <div class="filter-label">&nbsp;</div>
        <button class="btn btn-ghost" onclick="resetFilters()">Reset</button>
      </div>
    </div>

    <!-- Tier buttons -->
    <div class="tier-row">
      <span class="tier-lbl">Tier:</span>
      <button class="tier-btn top active"      data-tier="top"     onclick="toggleTier(this)">🔥 Top Picks</button>
      <button class="tier-btn good active"     data-tier="good"    onclick="toggleTier(this)">⭐ Good Match</button>
      <button class="tier-btn consider active" data-tier="consider" onclick="toggleTier(this)">📋 Consider</button>
    </div>
  </div>

  <!-- ── RESULT BAR ──────────────────────────────────────────────────────── -->
  <div class="result-bar" id="resultBar">Loading…</div>

  <!-- ── MAIN TABLE ─────────────────────────────────────────────────────── -->
  <div id="tableView">
    <div class="table-wrap">
      <table id="jobTable">
        <thead>
          <tr>
            <th onclick="sortTable(0)" data-col="0">🤖 AI Score</th>
            <th onclick="sortTable(1)" data-col="1">📊 Match</th>
            <th onclick="sortTable(2)" data-col="2">📅 Posted</th>
            <th onclick="sortTable(3)" data-col="3">💼 Title</th>
            <th onclick="sortTable(4)" data-col="4">🏢 Company</th>
            <th onclick="sortTable(5)" data-col="5">📍 Location</th>
            <th onclick="sortTable(6)" data-col="6">💰 CTC</th>
            <th>🛠 Skills</th>
            <th>🔗 Apply</th>
          </tr>
        </thead>
        <tbody id="jobBody"></tbody>
      </table>
      <div class="no-data" id="noData" style="display:none;">
        <div class="icon">🔭</div>
        No jobs match your filters — try broadening the search.
      </div>
    </div>
  </div>

  <!-- ── INSIGHTS VIEW ──────────────────────────────────────────────────── -->
  <div id="insightsView" style="display:none;">
    <div class="insight-grid" id="insightGrid"></div>
  </div>

</div>

<script>
// ═══════════════════════════════════════════════════════════════════════════
//  DATA & STATE
// ═══════════════════════════════════════════════════════════════════════════
const RAW = {jobs_json};
let activeTiers = new Set(['top','good','consider']);
let sortCol = 0, sortAsc = false;
let currentTab = 'all';

// Colour helpers
const tierColor  = {{top:'#00d4aa', good:'#f5a623', consider:'#8892a4'}};
const roleColor  = {{windows:'#3b82f6', vmware:'#ef4444', mixed:'#a855f7'}};
const srcColors  = {{indeed:'#003a9b', linkedin:'#0077b5', google:'#ea4335'}};

function barColor(p) {{ return p>=70?'#00d4aa':p>=45?'#f5a623':'#e05c5c'; }}
function aiColor(s)  {{ return s>=75?'#00d4aa':s>=50?'#f5a623':'#e05c5c'; }}

// ═══════════════════════════════════════════════════════════════════════════
//  STATS
// ═══════════════════════════════════════════════════════════════════════════
function renderStats(jobs) {{
  const total  = jobs.length;
  const top    = jobs.filter(j=>j.tier==='top').length;
  const good   = jobs.filter(j=>j.tier==='good').length;
  const isNew  = jobs.filter(j=>j.is_new).length;
  const locs   = new Set(jobs.map(j=>j.location)).size;
  const cos    = new Set(jobs.map(j=>j.company)).size;
  const avgM   = total ? Math.round(jobs.reduce((s,j)=>s+j.match,0)/total) : 0;
  const avgAI  = (() => {{
    const scored = jobs.filter(j=>j.ai_score!=null);
    return scored.length ? Math.round(scored.reduce((s,j)=>s+j.ai_score,0)/scored.length) : null;
  }})();

  const cards = [
    {{v:total,  l:'Total Jobs',   cls:'', col:'var(--primary)'}},
    {{v:top,    l:'🔥 Top Picks', cls:'teal', col:'var(--top)'}},
    {{v:good,   l:'⭐ Good Match',cls:'gold', col:'var(--good)'}},
    {{v:isNew,  l:'🆕 New Jobs',  cls:'red',  col:'var(--accent-red)'}},
    {{v:locs,   l:'📍 Locations', cls:'', col:'var(--primary)'}},
    {{v:cos,    l:'🏢 Companies', cls:'', col:'var(--primary)'}},
    {{v:avgM+'%',l:'Avg Match',   cls:'', col:'var(--primary)'}},
    {{v:avgAI!=null?avgAI:'—', l:'Avg AI Score', cls:'teal', col:'var(--top)'}},
  ];

  document.getElementById('statsGrid').innerHTML = cards.map(c=>
    `<div class="stat-card ${{c.cls}}">
       <div class="stat-val" style="color:${{c.col}}">${{c.v}}</div>
       <div class="stat-lbl">${{c.l}}</div>
     </div>`
  ).join('');
}}

// ═══════════════════════════════════════════════════════════════════════════
//  ROW BUILDER
// ═══════════════════════════════════════════════════════════════════════════
function buildRow(j) {{
  const aiHtml = j.ai_score != null
    ? `<span class="ai-score" title="${{j.reasoning.replace(/"/g,'&quot;')}}"
            style="color:${{aiColor(j.ai_score)}};border-color:${{aiColor(j.ai_score)}}20;">
        🤖 ${{j.ai_score}}</span>`
    : `<span style="color:var(--text3)">—</span>`;

  const barHtml = `<div class="match-bar">
    <div class="bar-outer"><div class="bar-inner"
      style="width:${{j.match}}%;background:${{barColor(j.match)}}"></div></div>
    <span style="font-weight:700;font-size:12px;color:${{barColor(j.match)}}">${{j.match}}%</span>
  </div>`;

  const rBadge = `<span class="badge badge-${{j.role_type}}">${{j.role_type.toUpperCase()}}</span>`;
  const nBadge = j.is_new ? `<span class="badge badge-new">NEW</span>` : '';
  const tBadge = `<span class="badge badge-${{j.tier}}">${{j.tier.toUpperCase()}}</span>`;

  const skills = j.skills
    ? j.skills.split(',').slice(0,4).map(s=>s.trim()).filter(Boolean)
              .map(s=>`<span class="skill-tag">${{s}}</span>`).join('')
    : '<span style="color:var(--text3);font-size:11px;">—</span>';

  const dot = j.source
    ? `<span style="display:inline-block;width:7px;height:7px;border-radius:50%;
         background:${{srcColors[j.source.toLowerCase()]||'#667eea'}};margin-right:5px;vertical-align:middle;"></span>`
    : '';

  const applyBtn = j.link
    ? `<a class="apply-btn" href="${{j.link}}" target="_blank" rel="noopener">Apply →</a>`
    : '<span style="color:var(--text3)">—</span>';

  const tr = document.createElement('tr');
  tr.dataset.tier     = j.tier;
  tr.dataset.location = j.location;
  tr.dataset.source   = (j.source||'').toLowerCase();
  tr.dataset.roleType = j.role_type;
  tr.dataset.isNew    = j.is_new;
  tr.dataset.match    = j.match;
  tr.dataset.aiScore  = j.ai_score ?? -1;
  tr.dataset.posted   = j.posted || '';
  tr.dataset.title    = (j.title||'').toLowerCase();
  tr.dataset.company  = (j.company||'').toLowerCase();
  tr.dataset.skills   = (j.skills||'').toLowerCase();
  tr.dataset.ctc      = (j.ctc||'').toLowerCase();

  tr.innerHTML = `
    <td style="text-align:center">${{aiHtml}}</td>
    <td>${{barHtml}}</td>
    <td style="font-size:11px;color:var(--text3);white-space:nowrap">${{j.posted||'—'}}</td>
    <td style="max-width:240px">
      <div style="font-weight:600;color:var(--text);line-height:1.4">
        ${{rBadge}}${{nBadge}}${{tBadge}} ${{j.title}}
      </div>
    </td>
    <td style="color:var(--text2)">${{j.company}}</td>
    <td style="font-size:12px">${{dot}}${{j.location}}</td>
    <td style="color:var(--accent-teal);font-weight:600;font-size:12px">${{j.ctc||'—'}}</td>
    <td style="max-width:180px">${{skills}}</td>
    <td>${{applyBtn}}</td>`;
  return tr;
}}

// Initial render
const tbody = document.getElementById('jobBody');
const domRows = RAW.map(buildRow);
domRows.forEach(r => tbody.appendChild(r));
renderStats(RAW);
applyFilters();

// ═══════════════════════════════════════════════════════════════════════════
//  FILTER ENGINE
// ═══════════════════════════════════════════════════════════════════════════
function applyFilters() {{
  const q     = (document.getElementById('searchInput').value||'').toLowerCase().trim();
  const loc   = document.getElementById('locationSelect').value;
  const src   = (document.getElementById('sourceSelect').value||'').toLowerCase();
  const role  = document.getElementById('roleSelect').value;
  const minM  = parseInt(document.getElementById('matchInput').value)||0;
  const minAI = parseInt(document.getElementById('aiInput').value)||0;

  // tab overrides
  const forceNew = currentTab === 'new';
  const forceTop = currentTab === 'top';

  let visible = 0;
  const visibleJobs = [];

  domRows.forEach((tr, i) => {{
    const d = tr.dataset;
    let show = true;
    if (!activeTiers.has(d.tier))                 show = false;
    if (loc  && d.location !== loc)               show = false;
    if (src  && d.source   !== src)               show = false;
    if (role && d.roleType !== role)               show = false;
    if (parseInt(d.match) < minM)                  show = false;
    if (minAI > 0 && parseInt(d.aiScore) < minAI)  show = false;
    if (forceNew && d.isNew !== 'true')             show = false;
    if (forceTop && d.tier  !== 'top')              show = false;
    if (q) {{
      if (!(d.title+d.company+d.skills+d.ctc).includes(q)) show = false;
    }}
    tr.classList.toggle('hidden', !show);
    if (show) {{ visible++; visibleJobs.push(RAW[i]); }}
  }});

  document.getElementById('resultBar').innerHTML =
    `Showing <b>${{visible}}</b> of <b>${{RAW.length}}</b> jobs`;
  document.getElementById('noData').style.display = visible === 0 ? 'block' : 'none';
  renderStats(visibleJobs);
}}

// ═══════════════════════════════════════════════════════════════════════════
//  TIER TOGGLE
// ═══════════════════════════════════════════════════════════════════════════
function toggleTier(btn) {{
  const tier = btn.dataset.tier;
  if (activeTiers.has(tier)) {{
    if (activeTiers.size > 1) {{
      activeTiers.delete(tier);
      btn.classList.remove('active');
    }}
  }} else {{
    activeTiers.add(tier);
    btn.classList.add('active');
  }}
  applyFilters();
}}

// ═══════════════════════════════════════════════════════════════════════════
//  SORT
// ═══════════════════════════════════════════════════════════════════════════
function sortTable(col) {{
  if (sortCol === col) {{ sortAsc = !sortAsc; }} else {{ sortCol = col; sortAsc = false; }}
  document.querySelectorAll('thead th').forEach((th,i) => {{
    th.classList.remove('sort-asc','sort-desc');
    if (i === col) th.classList.add(sortAsc ? 'sort-asc' : 'sort-desc');
  }});
  const keys = ['aiScore','match','posted','title','company','location','ctc'];
  const allRows = Array.from(tbody.querySelectorAll('tr'));
  allRows.sort((a,b) => {{
    const av = a.dataset[keys[col]] || '';
    const bv = b.dataset[keys[col]] || '';
    const an = parseFloat(av), bn = parseFloat(bv);
    let cmp = (!isNaN(an) && !isNaN(bn)) ? an - bn : av.localeCompare(bv);
    return sortAsc ? cmp : -cmp;
  }});
  allRows.forEach(r => tbody.appendChild(r));
}}

// Default sort: AI score desc
sortTable(0);

// ═══════════════════════════════════════════════════════════════════════════
//  RESET
// ═══════════════════════════════════════════════════════════════════════════
function resetFilters() {{
  ['searchInput','locationSelect','sourceSelect','roleSelect'].forEach(id =>
    document.getElementById(id).value = '');
  document.getElementById('matchInput').value = '0';
  document.getElementById('aiInput').value = '0';
  activeTiers = new Set(['top','good','consider']);
  document.querySelectorAll('.tier-btn').forEach(b => b.classList.add('active'));
  currentTab = 'all';
  document.querySelectorAll('.tab').forEach((t,i) => t.classList.toggle('active', i===0));
  applyFilters();
}}

// ═══════════════════════════════════════════════════════════════════════════
//  TABS
// ═══════════════════════════════════════════════════════════════════════════
function switchTab(tab, el) {{
  currentTab = tab;
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  el.classList.add('active');

  const showInsights = tab === 'insights';
  document.getElementById('tableView').style.display    = showInsights ? 'none' : 'block';
  document.getElementById('filterPanel').style.display  = showInsights ? 'none' : 'block';
  document.getElementById('resultBar').style.display    = showInsights ? 'none' : 'flex';
  document.getElementById('insightsView').style.display = showInsights ? 'block' : 'none';

  if (showInsights) {{ renderInsights(); }} else {{ applyFilters(); }}
}}

// ═══════════════════════════════════════════════════════════════════════════
//  INSIGHTS PANEL
// ═══════════════════════════════════════════════════════════════════════════
function renderInsights() {{
  const topCos = Object.entries(
    RAW.reduce((a,j)=>{{a[j.company]=(a[j.company]||0)+1;return a;}},{{}})
  ).sort((a,b)=>b[1]-a[1]).slice(0,10);

  const skillMap = {{}};
  RAW.forEach(j => j.skills.split(',').forEach(s => {{
    s = s.trim();
    if (s && s!=='NA') skillMap[s] = (skillMap[s]||0)+1;
  }}));
  const topSkills = Object.entries(skillMap).sort((a,b)=>b[1]-a[1]).slice(0,15);

  const locMap = {{}};
  RAW.forEach(j => locMap[j.location] = (locMap[j.location]||0)+1);
  const topLocs = Object.entries(locMap).sort((a,b)=>b[1]-a[1]).slice(0,8);

  const tierDist = {{top:0,good:0,consider:0}};
  RAW.forEach(j => tierDist[j.tier]++);

  const srcMap = {{}};
  RAW.forEach(j => srcMap[j.source] = (srcMap[j.source]||0)+1);

  const grid = document.getElementById('insightGrid');
  grid.innerHTML = `
    <!-- Company breakdown -->
    <div class="insight-card teal">
      <div style="font-size:11px;color:var(--text3);font-weight:700;text-transform:uppercase;
                  letter-spacing:.5px;margin-bottom:14px;">🏢 Top Hiring Companies</div>
      ${{topCos.map(([c,n]) => `
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;">
          <div style="flex:1;font-size:13px;color:var(--text2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${{c}}">${{c}}</div>
          <div style="width:${{Math.round(n/topCos[0][1]*80)}}px;height:5px;
                      background:linear-gradient(90deg,var(--top),var(--primary));
                      border-radius:3px;flex-shrink:0;"></div>
          <div style="font-size:11px;font-weight:700;color:var(--top);min-width:20px;text-align:right;">${{n}}</div>
        </div>`).join('')}}
    </div>

    <!-- Skills cloud -->
    <div class="insight-card blue">
      <div style="font-size:11px;color:var(--text3);font-weight:700;text-transform:uppercase;
                  letter-spacing:.5px;margin-bottom:14px;">🛠 In-Demand Skills</div>
      <div>
        ${{topSkills.map(([s,n]) =>
          `<span class="skill-tag" style="font-size:${{10 + Math.min(n*1.5,8)}}px;margin:3px;
            opacity:${{0.5 + n/topSkills[0][1]*0.5}}">${{s}} (${{n}})</span>`
        ).join('')}}
      </div>
    </div>

    <!-- Tier distribution -->
    <div class="insight-card gold">
      <div style="font-size:11px;color:var(--text3);font-weight:700;text-transform:uppercase;
                  letter-spacing:.5px;margin-bottom:14px;">📊 Tier Distribution</div>
      ${{Object.entries(tierDist).map(([t,n]) => {{
        const pct = RAW.length ? Math.round(n/RAW.length*100) : 0;
        const c = tierColor[t];
        return `<div style="margin-bottom:12px;">
          <div style="display:flex;justify-content:space-between;margin-bottom:4px;">
            <span style="font-size:12px;color:var(--text2)">${{t.toUpperCase()}}</span>
            <span style="font-size:12px;font-weight:700;color:${{c}}">${{n}} (${{pct}}%)</span>
          </div>
          <div style="height:8px;background:var(--border);border-radius:4px;overflow:hidden;">
            <div style="width:${{pct}}%;height:100%;background:${{c}};border-radius:4px;
                        transition:width .8s ease;"></div>
          </div></div>`;
      }}).join('')}}

      <!-- Source breakdown -->
      <div style="font-size:11px;color:var(--text3);font-weight:700;text-transform:uppercase;
                  letter-spacing:.5px;margin:18px 0 10px;">📡 By Source</div>
      ${{Object.entries(srcMap).map(([s,n]) => {{
        const c = srcColors[s.toLowerCase()] || 'var(--primary)';
        const pct = RAW.length ? Math.round(n/RAW.length*100) : 0;
        return `<div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;">
          <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${{c}};flex-shrink:0;"></span>
          <span style="font-size:12px;color:var(--text2);flex:1">${{s}}</span>
          <span style="font-size:11px;font-weight:700;color:${{c}}">${{n}}</span>
        </div>`;
      }}).join('')}}
    </div>

    <!-- Location breakdown -->
    <div class="insight-card blue">
      <div style="font-size:11px;color:var(--text3);font-weight:700;text-transform:uppercase;
                  letter-spacing:.5px;margin-bottom:14px;">📍 Jobs by Location</div>
      ${{topLocs.map(([l,n]) => `
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;">
          <div style="flex:1;font-size:12px;color:var(--text2);">${{l}}</div>
          <div style="width:${{Math.round(n/topLocs[0][1]*80)}}px;height:5px;
                      background:linear-gradient(90deg,var(--primary),var(--primary2));
                      border-radius:3px;flex-shrink:0;"></div>
          <div style="font-size:11px;font-weight:700;color:var(--primary);min-width:20px;text-align:right;">${{n}}</div>
        </div>`).join('')}}
    </div>`;
}}

// ═══════════════════════════════════════════════════════════════════════════
//  THEME TOGGLE
// ═══════════════════════════════════════════════════════════════════════════
function toggleTheme() {{
  const html = document.documentElement;
  const isDark = html.getAttribute('data-theme') === 'dark';
  html.setAttribute('data-theme', isDark ? 'light' : 'dark');
  document.getElementById('themeBtn').textContent = isDark ? '🌞' : '🌙';
}}

// ═══════════════════════════════════════════════════════════════════════════
//  CSV EXPORT
// ═══════════════════════════════════════════════════════════════════════════
function exportCSV() {{
  const visible = RAW.filter((_, i) => !domRows[i].classList.contains('hidden'));
  const headers = ['AI Score','Match%','Tier','Posted','Title','Company','Location',
                   'Source','CTC','Skills','Link','New?'];
  const rows = visible.map(j => [
    j.ai_score??'',j.match,j.tier,j.posted,
    `"${{j.title.replace(/"/g,'""')}}"`,
    `"${{j.company.replace(/"/g,'""')}}"`,
    j.location, j.source, j.ctc,
    `"${{j.skills.replace(/"/g,'""')}}"`,
    j.link, j.is_new?'Yes':'No'
  ].join(','));
  const csv = [headers.join(','), ...rows].join('\\n');
  const a = document.createElement('a');
  a.href = 'data:text/csv;charset=utf-8,' + encodeURIComponent(csv);
  a.download = `jobs_${{new Date().toISOString().slice(0,10)}}.csv`;
  a.click();
}}
</script>
</body>
</html>"""


# ═══════════════════════════════════════════════════════════════════════════
#  MAIN ENTRY POINT
# ═══════════════════════════════════════════════════════════════════════════

def send_email_report(
    new_items: List[Dict],
    recent_items: List[Dict],
    last_run: datetime,
    run_now: datetime,
    log_file: str,
    config,
    logger: logging.Logger,
    claude_insights_html: str = "",
):
    """
    Drop-in replacement for send_email_report in search_jobs_v3.py.
    Sends a premium dark-mode email + saves an interactive HTML report.
    """
    EMAIL_USER  = os.getenv("EMAIL_USER", "")
    EMAIL_PASS  = os.getenv("EMAIL_PASS", "")
    EMAIL_TO    = os.getenv("EMAIL_TO", "")
    SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    SMTP_PORT   = int(os.getenv("SMTP_PORT", "587"))

    # ── Save interactive HTML companion ───────────────────────────────────
    data_dir    = "job_data"
    report_path = os.path.join(data_dir, f"report_{run_now.strftime('%Y%m%d_%H%M')}.html")
    try:
        Path(data_dir).mkdir(exist_ok=True)
        html_report = generate_interactive_html_report(new_items, recent_items, run_now)
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(html_report)
        logger.info(f"Interactive HTML report saved: {report_path}")
    except Exception as e:
        logger.warning(f"Could not save HTML report: {e}")
        report_path = None

    # ── Build email ────────────────────────────────────────────────────────
    html = build_email_html(new_items, recent_items, last_run, run_now,
                             claude_insights_html, config)

    # Add HTML report link to email if saved
    if report_path:
        report_note = f"""
        <div style="text-align:center;margin:20px 0;">
          <p style="color:#566;font-size:12px;background:#0f1623;border:1px solid #1e2a3e;
                    border-radius:8px;padding:12px;display:inline-block;">
            📁 Interactive report saved at:<br>
            <code style="color:#667eea;font-size:11px;">{os.path.abspath(report_path)}</code><br>
            <span style="font-size:10px;color:#444;">Open in browser for live search + sort + dark/light toggle</span>
          </p>
        </div>"""
        html = html.replace(
            "<!-- Footer -->",
            report_note + "\n      <!-- Footer -->"
        )

    n_top  = sum(1 for j in new_items if get_tier(j) == "top")
    n_good = sum(1 for j in new_items if get_tier(j) == "good")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = (
        f"🎯 Jobs: {len(new_items)} New | "
        f"🔥{n_top} Top  ⭐{n_good} Good "
        f"— {run_now.strftime('%d %b %Y')}"
    )
    msg["From"] = EMAIL_USER
    msg["To"]   = EMAIL_TO
    msg.attach(MIMEText(html, "html"))

    with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
        server.starttls()
        server.login(EMAIL_USER, EMAIL_PASS)
        server.send_message(msg)

    logger.info(f"Email sent to {sanitize_for_logging(EMAIL_TO)}")
