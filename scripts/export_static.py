#!/usr/bin/env python3
"""
Export SQLite Atlanta Construction Tracker database to static JSON files in docs/
so the interactive app runs 100% free on GitHub Pages with zero backend required.
"""

import datetime
import json
import os
import shutil
import sqlite3

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "data", "atlanta.db")
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
DOCS_DIR = os.path.join(BASE_DIR, "docs")
DOCS_DATA_DIR = os.path.join(DOCS_DIR, "data")


def export_static():
    if not os.path.exists(DB_PATH):
        raise FileNotFoundError(f"Database not found at {DB_PATH}. Run scripts/sync_data.py first.")

    os.makedirs(DOCS_DATA_DIR, exist_ok=True)

    # Copy frontend assets into docs/ with relative paths for GitHub Pages subpath hosting
    for fname in ("styles.css", "app.js"):
        shutil.copy2(os.path.join(PUBLIC_DIR, fname), os.path.join(DOCS_DIR, fname))

    with open(os.path.join(PUBLIC_DIR, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    html = html.replace('href="/styles.css"', 'href="./styles.css"').replace('src="/app.js"', 'src="./app.js"')
    with open(os.path.join(DOCS_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    # Export stats.json
    total = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    cutoff_30 = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    cutoff_60 = (datetime.date.today() - datetime.timedelta(days=60)).isoformat()
    recent_30 = conn.execute(
        "SELECT COUNT(*) FROM projects WHERE COALESCE(opened_date, status_date) >= ?",
        (cutoff_30,),
    ).fetchone()[0]
    recent_60 = conn.execute(
        "SELECT COUNT(*) FROM projects WHERE COALESCE(opened_date, status_date) >= ?",
        (cutoff_60,),
    ).fetchone()[0]
    stages = dict(conn.execute("SELECT stage, COUNT(*) FROM projects GROUP BY stage").fetchall())
    categories = [
        {"name": r[0], "count": r[1]}
        for r in conn.execute("SELECT category, COUNT(*) FROM projects GROUP BY category ORDER BY 2 DESC").fetchall()
    ]
    jurisdictions = [
        {"name": r[0], "count": r[1]}
        for r in conn.execute("SELECT jurisdiction, COUNT(*) FROM projects GROUP BY jurisdiction ORDER BY 2 DESC").fetchall()
    ]
    last_run = conn.execute("SELECT finished_at FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()

    stats = {
        "total": total,
        "recent_30d": recent_30,
        "recent_60d": recent_60,
        "under_construction": stages.get("Under Construction", 0),
        "planning": stages.get("Planning", 0),
        "completed": stages.get("Completed", 0),
        "categories": categories,
        "jurisdictions": jurisdictions,
        "last_sync": last_run["finished_at"] if last_run else datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }

    with open(os.path.join(DOCS_DATA_DIR, "stats.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f, separators=(",", ":"))

    # Export projects.json (compact records, omitting null/empty fields to keep file small & fast)
    rows = conn.execute(
        """
        SELECT id, record_id, source, jurisdiction, title, address, quadrant,
               parcel_id, owner_name, owner_mailing, applicant, category,
               use_type, work_type, stage, raw_status, job_value, acres,
               opened_date, status_date, lat, lng, source_url, street_view_url,
               contact_name, contact_phone, contact_email, sq_ft, units, description
        FROM projects
        ORDER BY COALESCE(opened_date, status_date, '') DESC, job_value DESC
        """
    ).fetchall()

    projects = []
    for r in rows:
        item = {}
        for k in r.keys():
            v = r[k]
            if v is not None and v != "":
                if k in ("lat", "lng"):
                    item[k] = round(float(v), 5)
                elif k == "job_value" and float(v) == 0.0:
                    continue
                else:
                    item[k] = v
        projects.append(item)

    proj_path = os.path.join(DOCS_DATA_DIR, "projects.json")
    with open(proj_path, "w", encoding="utf-8") as f:
        json.dump(projects, f, separators=(",", ":"))

    conn.close()
    size_mb = os.path.getsize(proj_path) / (1024 * 1024)
    print(f"Exported {len(projects)} projects to {proj_path} ({size_mb:.2f} MB)")


if __name__ == "__main__":
    export_static()
