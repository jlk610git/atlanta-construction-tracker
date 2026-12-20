#!/usr/bin/env python3
"""
Atlanta Construction Tracker — Local Web Server & JSON API
Zero external dependencies (Python stdlib + SQLite).
"""

import csv
import datetime
import io
import json
import mimetypes
import os
import sqlite3
import sys
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
DB_PATH = os.path.join(BASE_DIR, "data", "atlanta.db")
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

import sync_data  # noqa: E402

SYNC_LOCK = threading.Lock()
SYNC_IN_PROGRESS = False


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def build_filter_clause(params: dict) -> tuple[str, list]:
    clauses = ["1=1"]
    args: list = []

    tab = (params.get("tab") or "recent").strip().lower()
    days_raw = params.get("days", "")

    if tab == "under_construction":
        clauses.append("p.stage = 'Under Construction'")
    elif tab == "planning":
        clauses.append("p.stage = 'Planning'")
    elif tab == "watched":
        clauses.append("w.project_id IS NOT NULL")

    # Apply date window if on 'recent' tab or if explicitly provided (>0)
    days = 0
    if days_raw != "":
        try:
            days = int(days_raw)
        except ValueError:
            days = 0
    elif tab == "recent":
        days = 60

    if days > 0:
        cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
        clauses.append("COALESCE(p.opened_date, p.status_date) >= ?")
        args.append(cutoff)

    category = (params.get("category") or "").strip()
    if category and category.lower() != "all":
        clauses.append("p.category = ?")
        args.append(category)

    jurisdiction = (params.get("jurisdiction") or "").strip()
    if jurisdiction and jurisdiction.lower() != "all":
        clauses.append("p.jurisdiction = ?")
        args.append(jurisdiction)

    min_val_raw = (params.get("min_value") or "").strip()
    if min_val_raw:
        try:
            mv = float(min_val_raw)
            if mv > 0:
                clauses.append("p.job_value >= ?")
                args.append(mv)
        except ValueError:
            pass

    search = (params.get("search") or "").strip()
    if search:
        like = f"%{search}%"
        clauses.append(
            "(p.title LIKE ? OR p.address LIKE ? OR p.record_id LIKE ? "
            "OR p.owner_name LIKE ? OR p.applicant LIKE ? OR p.parcel_id LIKE ? "
            "OR p.work_type LIKE ? OR p.contact_name LIKE ? OR p.description LIKE ?)"
        )
        args.extend([like] * 9)

    if (params.get("has_contact") or "").strip() in ("1", "true", "yes"):
        clauses.append("((p.contact_phone IS NOT NULL AND p.contact_phone != '') OR (p.contact_email IS NOT NULL AND p.contact_email != ''))")

    bbox_raw = (params.get("bbox") or "").strip()
    if bbox_raw:
        parts = bbox_raw.split(",")
        if len(parts) == 4:
            try:
                south, west, north, east = [float(x) for x in parts]
                clauses.append("p.lat BETWEEN ? AND ? AND p.lng BETWEEN ? AND ?")
                args.extend([south, north, west, east])
            except ValueError:
                pass

    return " AND ".join(clauses), args


def get_order_by(sort_key: str) -> str:
    mapping = {
        "date_desc": "COALESCE(p.opened_date, p.status_date, '') DESC, p.job_value DESC",
        "date_asc": "COALESCE(p.opened_date, p.status_date, '9999-99-99') ASC",
        "value_desc": "p.job_value DESC, COALESCE(p.opened_date, '') DESC",
        "status_date_desc": "COALESCE(p.status_date, p.opened_date, '') DESC",
        "category_asc": "p.category ASC, COALESCE(p.opened_date, '') DESC",
        "category_desc": "p.category DESC, COALESCE(p.opened_date, '') DESC",
        "jurisdiction_asc": "p.jurisdiction ASC, COALESCE(p.opened_date, '') DESC",
        "title_asc": "LOWER(COALESCE(p.title, '')) ASC",
    }
    return mapping.get(sort_key, mapping["date_desc"])


def lookup_single_parcel_owner(parcel_id: str) -> tuple[str | None, str | None]:
    if not parcel_id:
        return None, None
    try:
        escaped = parcel_id.replace("'", "''")
        data = sync_data.fetch_json(
            f"{sync_data.COA_PARCELS_URL}/query",
            {
                "where": f"PARCELID = '{escaped}'",
                "outFields": "PARCELID,OWNERNME1,OWNERNME2,PSTLADDRESS",
                "returnGeometry": "false",
                "f": "json",
            },
            timeout=6,
        )
        feats = data.get("features", [])
        if feats:
            a = feats[0].get("attributes") or {}
            o1 = (a.get("OWNERNME1") or "").strip()
            o2 = (a.get("OWNERNME2") or "").strip()
            owner = " / ".join(x for x in (o1, o2) if x) or None
            mailing = (a.get("PSTLADDRESS") or "").strip() or None
            return owner, mailing
    except Exception:
        pass
    return None, None


class TrackerHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Quiet clean request logging
        sys.stderr.write(f"[{self.log_date_time_string()}] {format % args}\n")

    def send_json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if path == "/api/stats":
            return self.handle_stats()
        if path == "/api/projects":
            return self.handle_projects(qs)
        if path.startswith("/api/projects/"):
            pid = urllib.parse.unquote(path[len("/api/projects/") :])
            return self.handle_project_detail(pid)
        if path == "/api/export.csv":
            return self.handle_export_csv(qs)

        # Static file serving
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        safe_path = os.path.normpath(os.path.join(PUBLIC_DIR, rel))
        if not safe_path.startswith(PUBLIC_DIR) or not os.path.isfile(safe_path):
            self.send_error(404, "Not Found")
            return

        ctype, _ = mimetypes.guess_type(safe_path)
        with open(safe_path, "rb") as f:
            content = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return self.send_json({"error": "Invalid JSON"}, 400)

        if parsed.path == "/api/watchlist":
            return self.handle_watchlist(body)
        if parsed.path == "/api/sync":
            return self.handle_sync()
        return self.send_json({"error": "Not found"}, 404)

    def handle_stats(self):
        conn = get_db()
        try:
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
            stages = dict(
                conn.execute("SELECT stage, COUNT(*) FROM projects GROUP BY stage").fetchall()
            )
            categories = [
                {"name": r[0], "count": r[1]}
                for r in conn.execute(
                    "SELECT category, COUNT(*) FROM projects GROUP BY category ORDER BY 2 DESC"
                ).fetchall()
            ]
            jurisdictions = [
                {"name": r[0], "count": r[1]}
                for r in conn.execute(
                    "SELECT jurisdiction, COUNT(*) FROM projects GROUP BY jurisdiction ORDER BY 2 DESC"
                ).fetchall()
            ]
            watched = conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0]
            last_run = conn.execute(
                "SELECT finished_at, details_json FROM sync_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            self.send_json(
                {
                    "total": total,
                    "recent_30d": recent_30,
                    "recent_60d": recent_60,
                    "under_construction": stages.get("Under Construction", 0),
                    "planning": stages.get("Planning", 0),
                    "completed": stages.get("Completed", 0),
                    "watched": watched,
                    "categories": categories,
                    "jurisdictions": jurisdictions,
                    "last_sync": last_run["finished_at"] if last_run else None,
                    "sync_in_progress": SYNC_IN_PROGRESS,
                }
            )
        finally:
            conn.close()

    def handle_projects(self, qs: dict):
        conn = get_db()
        try:
            where_sql, args = build_filter_clause(qs)
            order_sql = get_order_by(qs.get("sort") or "date_desc")
            limit = min(int(qs.get("limit") or 200), 500)
            offset = max(int(qs.get("offset") or 0), 0)

            summary_row = conn.execute(
                f"""
                SELECT COUNT(*) AS cnt, COALESCE(SUM(p.job_value), 0) AS total_val,
                       SUM(CASE WHEN p.stage = 'Under Construction' THEN 1 ELSE 0 END) AS uc_cnt,
                       SUM(CASE WHEN p.stage = 'Planning' THEN 1 ELSE 0 END) AS pl_cnt
                FROM projects p
                LEFT JOIN watchlist w ON w.project_id = p.id
                WHERE {where_sql}
                """,
                args,
            ).fetchone()

            rows = conn.execute(
                f"""
                SELECT p.id, p.record_id, p.source, p.jurisdiction, p.title, p.address,
                       p.quadrant, p.parcel_id, p.owner_name, p.applicant, p.category,
                       p.use_type, p.work_type, p.stage, p.raw_status, p.job_value,
                       p.acres, p.opened_date, p.status_date, p.lat, p.lng,
                       p.source_url, p.street_view_url,
                       p.contact_name, p.contact_phone, p.contact_email,
                       p.sq_ft, p.units, p.description,
                       CASE WHEN w.project_id IS NOT NULL THEN 1 ELSE 0 END AS is_watched,
                       COALESCE(w.note, '') AS note,
                       COALESCE(w.status_tag, 'Watching') AS status_tag
                FROM projects p
                LEFT JOIN watchlist w ON w.project_id = p.id
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                args + [limit, offset],
            ).fetchall()

            # Lightweight map points (up to 4,000) so zooming anywhere in Metro Atlanta shows full coverage
            map_rows = conn.execute(
                f"""
                SELECT p.id, p.record_id, p.title, p.address, p.category, p.stage,
                       p.job_value, p.opened_date, p.jurisdiction, p.lat, p.lng,
                       CASE WHEN w.project_id IS NOT NULL THEN 1 ELSE 0 END AS is_watched
                FROM projects p
                LEFT JOIN watchlist w ON w.project_id = p.id
                WHERE {where_sql} AND p.lat IS NOT NULL AND p.lng IS NOT NULL
                ORDER BY {order_sql}
                LIMIT 15000
                """,
                args,
            ).fetchall()

            self.send_json(
                {
                    "total": summary_row["cnt"],
                    "total_value": summary_row["total_val"],
                    "under_construction_count": summary_row["uc_cnt"] or 0,
                    "planning_count": summary_row["pl_cnt"] or 0,
                    "items": [dict(r) for r in rows],
                    "map_points": [dict(r) for r in map_rows],
                }
            )
        finally:
            conn.close()

    def handle_project_detail(self, pid: str):
        conn = get_db()
        try:
            row = conn.execute(
                """
                SELECT p.*,
                       CASE WHEN w.project_id IS NOT NULL THEN 1 ELSE 0 END AS is_watched,
                       COALESCE(w.note, '') AS note,
                       COALESCE(w.status_tag, 'Watching') AS status_tag,
                       w.starred_at
                FROM projects p
                LEFT JOIN watchlist w ON w.project_id = p.id
                WHERE p.id = ?
                """,
                (pid,),
            ).fetchone()
            if not row:
                return self.send_json({"error": "Project not found"}, 404)
            data = dict(row)

            # On-demand parcel owner enrichment for City of Atlanta permits
            if data.get("parcel_id") and not data.get("owner_name"):
                owner, mailing = lookup_single_parcel_owner(data["parcel_id"])
                if owner:
                    conn.execute(
                        "UPDATE projects SET owner_name = ?, owner_mailing = ? WHERE id = ?",
                        (owner, mailing, pid),
                    )
                    conn.commit()
                    data["owner_name"] = owner
                    data["owner_mailing"] = mailing

            self.send_json(data)
        finally:
            conn.close()

    def handle_watchlist(self, body: dict):
        pid = (body.get("project_id") or "").strip()
        if not pid:
            return self.send_json({"error": "project_id required"}, 400)
        starred = bool(body.get("starred", True))
        note = str(body.get("note") or "")
        status_tag = str(body.get("status_tag") or "Watching").strip() or "Watching"
        conn = get_db()
        try:
            if starred:
                now = datetime.datetime.now(datetime.timezone.utc).isoformat()
                conn.execute(
                    """
                    INSERT INTO watchlist (project_id, note, status_tag, starred_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(project_id) DO UPDATE SET note = excluded.note, status_tag = excluded.status_tag
                    """,
                    (pid, note, status_tag, now),
                )
            else:
                conn.execute("DELETE FROM watchlist WHERE project_id = ?", (pid,))
            conn.commit()
            watched_count = conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0]
            self.send_json({"ok": True, "project_id": pid, "starred": starred, "note": note, "status_tag": status_tag, "watched": watched_count})
        finally:
            conn.close()

    def handle_sync(self):
        global SYNC_IN_PROGRESS
        if not SYNC_LOCK.acquire(blocking=False):
            return self.send_json({"status": "already_running"}, 202)
        SYNC_IN_PROGRESS = True
        try:
            summary = sync_data.run_sync()
            return self.send_json({"status": "completed", **summary})
        except Exception as e:
            return self.send_json({"status": "error", "error": str(e)}, 500)
        finally:
            SYNC_IN_PROGRESS = False
            SYNC_LOCK.release()

    def handle_export_csv(self, qs: dict):
        conn = get_db()
        try:
            where_sql, args = build_filter_clause(qs)
            order_sql = get_order_by(qs.get("sort") or "date_desc")
            rows = conn.execute(
                f"""
                SELECT p.record_id, p.title, p.stage, p.category, p.work_type,
                       p.job_value, p.sq_ft, p.units, p.opened_date, p.status_date, p.raw_status,
                       p.address, p.jurisdiction, p.parcel_id, p.owner_name,
                       p.contact_name, p.contact_phone, p.contact_email,
                       p.acres, p.lat, p.lng, p.source_url,
                       COALESCE(w.status_tag, '') AS pipeline_status,
                       COALESCE(w.note, '') AS tracking_note
                FROM projects p
                LEFT JOIN watchlist w ON w.project_id = p.id
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT 5000
                """,
                args,
            ).fetchall()

            buf = io.StringIO()
            writer = csv.writer(buf)
            headers = [
                "Record ID", "Title", "Stage", "Category", "Work Type",
                "Valuation ($)", "Sq Ft", "Units", "Filed Date", "Status Date", "Raw Status",
                "Address", "Jurisdiction", "Parcel ID", "Owner of Record",
                "Contact / Contractor", "Phone", "Email",
                "Acres", "Lat", "Lng", "Source URL", "Pipeline Status", "Tracking Note",
            ]
            writer.writerow(headers)
            for r in rows:
                writer.writerow([r[i] for i in range(len(headers))])

            payload = buf.getvalue().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="atlanta-construction-projects.csv"')
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        finally:
            conn.close()


def main():
    port = int(os.environ.get("PORT", "8765"))
    if not os.path.exists(DB_PATH):
        print("Database not found — running initial live sync...")
        sync_data.run_sync()
    server = ThreadingHTTPServer(("127.0.0.1", port), TrackerHandler)
    print(f"Atlanta Construction Tracker running at http://127.0.0.1:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
