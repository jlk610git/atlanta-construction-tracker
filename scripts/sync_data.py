#!/usr/bin/env python3
"""
Atlanta Construction Tracker — Live Public Data Sync
Pulls real construction permits, land disturbance permits, zoning/NPU filings,
developments, and parcel ownership from official Metro Atlanta ArcGIS REST APIs into SQLite.
"""

import datetime
import json
import os
import sqlite3
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "data", "atlanta.db")

HEADERS = {"User-Agent": "AtlantaConstructionTracker/1.1"}

# Official public ArcGIS REST endpoints (no API keys required)
COA_PERMITS_URL = "https://services5.arcgis.com/5RxyIIJ9boPdptdo/arcgis/rest/services/building_permit_featureLayer/FeatureServer/0"
COA_PARCELS_URL = "https://services5.arcgis.com/5RxyIIJ9boPdptdo/arcgis/rest/services/coa_tax_parcels/FeatureServer/0"
COA_NPU_URL = "https://services5.arcgis.com/5RxyIIJ9boPdptdo/arcgis/rest/services/2026_NPU_Applications_Survey_3_view/FeatureServer/0"
DEKALB_PERMITS_URL = "https://dcgis.dekalbcountyga.gov/mapping/rest/services/Building_Permit_Applications/FeatureServer/0"
MARIETTA_DEV_URL = "https://services2.arcgis.com/OKqf9cl3ItPM5Rid/arcgis/rest/services/Developments/FeatureServer/30"
ALPHARETTA_COM_URL = "https://alphagis.alpharetta.ga.us/arcgis/rest/services/OpenData/OpenData_PCE_Full/FeatureServer/1"
ALPHARETTA_LDP_URL = "https://alphagis.alpharetta.ga.us/arcgis/rest/services/OpenData/OpenData_PCE_Full/FeatureServer/2"
JOHNS_CREEK_LDP_URL = "https://services1.arcgis.com/bqfNVPUK3HOnCFmA/arcgis/rest/services/Land_Disturbance_Permits/FeatureServer/0"
SANDY_SPRINGS_USE_URL = "https://gis2.sandyspringsga.gov/arcgis/rest/services/CommDev/CommDevApp_Staff/MapServer/314"

NOISE_TYPES = {
    "open record request",
    "short term rental license renewal",
    "short term rental license",
    "business licenses",
    "alcohol license",
}


def init_db(conn: sqlite3.Connection):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            record_id TEXT NOT NULL,
            source TEXT NOT NULL,
            jurisdiction TEXT NOT NULL,
            title TEXT,
            address TEXT,
            quadrant TEXT,
            parcel_id TEXT,
            owner_name TEXT,
            owner_mailing TEXT,
            applicant TEXT,
            category TEXT NOT NULL,
            use_type TEXT,
            work_type TEXT,
            stage TEXT NOT NULL,
            raw_status TEXT,
            job_value REAL DEFAULT 0,
            acres REAL,
            opened_date TEXT,
            status_date TEXT,
            lat REAL,
            lng REAL,
            source_url TEXT,
            street_view_url TEXT,
            extra_info TEXT,
            synced_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_projects_opened ON projects(opened_date DESC);
        CREATE INDEX IF NOT EXISTS idx_projects_stage ON projects(stage);
        CREATE INDEX IF NOT EXISTS idx_projects_category ON projects(category);
        CREATE INDEX IF NOT EXISTS idx_projects_jurisdiction ON projects(jurisdiction);
        CREATE INDEX IF NOT EXISTS idx_projects_value ON projects(job_value DESC);
        CREATE INDEX IF NOT EXISTS idx_projects_parcel ON projects(parcel_id);
        CREATE INDEX IF NOT EXISTS idx_projects_coords ON projects(lat, lng);

        CREATE TABLE IF NOT EXISTS watchlist (
            project_id TEXT PRIMARY KEY,
            note TEXT DEFAULT '',
            status_tag TEXT DEFAULT 'Watching',
            starred_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sync_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            total_records INTEGER DEFAULT 0,
            details_json TEXT
        );
        """
    )

    # Seamless migrations for new enrichment columns
    existing_proj_cols = {r[1] for r in conn.execute("PRAGMA table_info(projects)").fetchall()}
    for col, col_type in [
        ("contact_name", "TEXT"),
        ("contact_phone", "TEXT"),
        ("contact_email", "TEXT"),
        ("sq_ft", "REAL"),
        ("units", "INTEGER"),
        ("description", "TEXT"),
    ]:
        if col not in existing_proj_cols:
            conn.execute(f"ALTER TABLE projects ADD COLUMN {col} {col_type}")

    existing_watch_cols = {r[1] for r in conn.execute("PRAGMA table_info(watchlist)").fetchall()}
    if "status_tag" not in existing_watch_cols:
        conn.execute("ALTER TABLE watchlist ADD COLUMN status_tag TEXT DEFAULT 'Watching'")

    conn.commit()


def fetch_json(url: str, params: dict | None = None, timeout: int = 25) -> dict:
    full_url = url
    if params:
        full_url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(full_url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ms_to_iso(ms) -> str | None:
    if ms is None or ms == "" or ms == 0:
        return None
    try:
        val = float(ms)
        if val > 1e11:
            val /= 1000.0
        dt = datetime.datetime.fromtimestamp(val, tz=datetime.timezone.utc)
        if dt.year < 2001 or dt.year > 2035:
            return None
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return None


def safe_float(val, default=0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(str(val).replace(",", "").replace("$", "").strip())
    except Exception:
        return default


def safe_int(val) -> int | None:
    if val is None or val == "":
        return None
    try:
        n = int(float(str(val).replace(",", "").strip()))
        return n if n > 0 else None
    except Exception:
        return None


def classify_coa_stage(status_p: str | None, status_1: str | None, type_combo: str | None = None) -> str:
    sp = (status_p or "").strip().lower()
    s1 = (status_1 or "").strip().lower()
    tc = (type_combo or "").strip().lower()
    # Approved construction noise variances signal active heavy construction (including state-exempt builds)
    if "noise" in tc and ("approved" in s1 or "issued" in s1):
        return "Under Construction"
    # Check "under review" / "not issued" BEFORE "issued" because "not issued" contains "issued"
    if "under review" in sp or "not issued" in sp:
        return "Planning"
    if "closed" in sp:
        return "Completed"
    if "issued" in sp or "approved for construction" in sp:
        return "Under Construction"

    if any(k in s1 for k in ("co issued", "complete", "closed", "no co required", "terminated")):
        return "Completed"
    if any(k in s1 for k in ("review", "pending", "new", "routed", "zoning", "ready to issue", "invoiced", "accepted")):
        return "Planning"
    if any(k in s1 for k in ("issued", "in progress", "approved", "open")):
        return "Under Construction"
    return "Under Construction"


def classify_coa_category(type_combo: str | None, use_val: str | None, subtype: str | None) -> str:
    tc = (type_combo or "").lower()
    u = (use_val or "").lower()
    st = (subtype or "").lower()

    if "demolition" in tc or "demolition" in st:
        return "Demolition"
    if "land development" in tc or "land disturbance" in tc or "subdivision" in tc:
        return "Land Disturbance"
    if "multi family" in tc or "multifamily" in tc or "multi-family" in tc or "multi family" in u:
        return "Multifamily"
    if "commercial" in tc or "commercial" in u:
        if "new" in tc or "new" in st:
            return "Commercial New"
        return "Commercial Alteration"
    if "residential" in tc or "residential" in u:
        if "new" in tc or "new" in st:
            return "Residential New"
        return "Residential Reno / Add"
    if "zoning" in tc or "variance" in tc or "planning" in tc:
        if "noise" in tc:
            return "Site / Construction Variance"
        return "Planning / Zoning"
    return "Other"


def extract_centroid(geom: dict | None) -> tuple[float | None, float | None]:
    if not geom:
        return None, None
    if "x" in geom and "y" in geom:
        x, y = geom.get("x"), geom.get("y")
        if x is not None and y is not None and -86 < x < -82 and 32 < y < 35.5:
            return float(y), float(x)
        return None, None
    if "rings" in geom and geom["rings"]:
        ring = geom["rings"][0]
        if ring:
            xs = [pt[0] for pt in ring]
            ys = [pt[1] for pt in ring]
            x = sum(xs) / len(xs)
            y = sum(ys) / len(ys)
            if -86 < x < -82 and 32 < y < 35.5:
                return float(y), float(x)
    return None, None


UPSERT_SQL = """
INSERT INTO projects (
    id, record_id, source, jurisdiction, title, address, quadrant,
    parcel_id, owner_name, owner_mailing, applicant, category,
    use_type, work_type, stage, raw_status, job_value, acres,
    opened_date, status_date, lat, lng, source_url, street_view_url,
    extra_info, synced_at, contact_name, contact_phone, contact_email,
    sq_ft, units, description
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(id) DO UPDATE SET
    title=excluded.title,
    address=excluded.address,
    stage=excluded.stage,
    raw_status=excluded.raw_status,
    job_value=CASE WHEN excluded.job_value > 0 THEN excluded.job_value ELSE projects.job_value END,
    status_date=COALESCE(excluded.status_date, projects.status_date),
    lat=COALESCE(excluded.lat, projects.lat),
    lng=COALESCE(excluded.lng, projects.lng),
    source_url=COALESCE(excluded.source_url, projects.source_url),
    street_view_url=COALESCE(excluded.street_view_url, projects.street_view_url),
    contact_name=COALESCE(excluded.contact_name, projects.contact_name),
    contact_phone=COALESCE(excluded.contact_phone, projects.contact_phone),
    contact_email=COALESCE(excluded.contact_email, projects.contact_email),
    sq_ft=COALESCE(excluded.sq_ft, projects.sq_ft),
    units=COALESCE(excluded.units, projects.units),
    description=COALESCE(excluded.description, projects.description),
    synced_at=excluded.synced_at
"""


def sync_coa_permits(conn: sqlite3.Connection, now_iso: str, max_recent: int = 2500) -> tuple[int, set[str]]:
    print("-> Syncing City of Atlanta Building Permits...")
    inserted = 0
    parcels_to_enrich: list[tuple[float, str]] = []
    seen_ids: set[str] = set()

    def process_features(features):
        nonlocal inserted
        rows = []
        for feat in features:
            a = feat.get("attributes") or {}
            rec_id = (a.get("RecordID") or "").strip()
            if not rec_id:
                continue
            pid = f"coa:{rec_id}"
            if pid in seen_ids:
                continue
            tc = (a.get("TypeCombo") or "").strip()
            if tc.lower() in NOISE_TYPES:
                continue
            seen_ids.add(pid)

            lat, lng = extract_centroid(feat.get("geometry"))
            if lat is None and a.get("DisplayY") and a.get("DisplayX"):
                dy, dx = safe_float(a.get("DisplayY"), 0), safe_float(a.get("DisplayX"), 0)
                if 32 < dy < 35.5 and -86 < dx < -82:
                    lat, lng = dy, dx

            job_val = safe_float(a.get("JOB_VALUE"), 0.0)
            if job_val == 0.0 and a.get("JobValue"):
                job_val = safe_float(a.get("JobValue"), 0.0)

            stage = classify_coa_stage(a.get("statusP"), a.get("Status_1"), tc)
            category = classify_coa_category(tc, a.get("Use_"), a.get("Subtype"))
            opened = ms_to_iso(a.get("OrigOpened") or a.get("Opend"))
            sdate = ms_to_iso(a.get("StatusDate") or a.get("R_StatDate"))
            address = (a.get("Address") or "").strip().rstrip(", ").strip()
            name = (a.get("Name") or "").strip() or address or rec_id
            parcel = (a.get("PARCEL") or "").strip()

            if parcel:
                parcels_to_enrich.append((job_val, parcel))

            rows.append(
                (
                    pid, rec_id, "City of Atlanta Permits", "City of Atlanta",
                    name, address, (a.get("QUADRANT") or "").strip(), parcel,
                    None, None, None, category,
                    (a.get("Use_") or "").strip() or category,
                    tc or (a.get("Subtype") or "").strip(),
                    stage, (a.get("Status_1") or a.get("statusP") or "").strip(),
                    job_val, None, opened, sdate, lat, lng,
                    (a.get("ACA_Link") or "").strip() or None,
                    (a.get("StreetView") or "").strip() or None,
                    json.dumps({"group": a.get("Group_"), "statusP": a.get("statusP")}),
                    now_iso, None, None, None, None, None, None,
                )
            )
        if rows:
            conn.executemany(UPSERT_SQL, rows)
            conn.commit()
            inserted += len(rows)

    batch_size = 1000
    for offset in range(0, max_recent, batch_size):
        try:
            data = fetch_json(
                f"{COA_PERMITS_URL}/query",
                {
                    "where": "OrigOpened IS NOT NULL",
                    "outFields": "*",
                    "orderByFields": "OrigOpened DESC",
                    "resultOffset": offset,
                    "resultRecordCount": batch_size,
                    "outSR": "4326",
                    "f": "json",
                },
            )
            feats = data.get("features", [])
            if not feats:
                break
            process_features(feats)
            if len(feats) < batch_size:
                break
        except Exception as e:
            print(f"   Warning: COA batch offset={offset} failed: {e}")
            break

    # 2. Fetch ALL major City of Atlanta permits ($500K+) across all years (paginated)
    # so active multi-year projects (e.g. Northside & I-75, Midtown, Westside) are never missed
    for offset in range(0, 5000, batch_size):
        try:
            hv = fetch_json(
                f"{COA_PERMITS_URL}/query",
                {
                    "where": "JOB_VALUE >= 500000",
                    "outFields": "*",
                    "orderByFields": "OrigOpened DESC",
                    "resultOffset": offset,
                    "resultRecordCount": batch_size,
                    "outSR": "4326",
                    "f": "json",
                },
            )
            hv_feats = hv.get("features", [])
            if not hv_feats:
                break
            process_features(hv_feats)
            if len(hv_feats) < batch_size:
                break
        except Exception as e:
            print(f"   Warning: COA high-value batch offset={offset} failed: {e}")
            break

    parcels_to_enrich.sort(key=lambda x: x[0], reverse=True)
    top_parcels: set[str] = set()
    for _, p in parcels_to_enrich:
        if len(top_parcels) >= 400:
            break
        top_parcels.add(p)

    print(f"   Synced {inserted} City of Atlanta permits.")
    return inserted, top_parcels


def sync_dekalb_permits(conn: sqlite3.Connection, now_iso: str, max_recent: int = 2000) -> int:
    print("-> Syncing DeKalb County Live Building Permits & Applications (with Contacts)...")
    inserted = 0
    seen_ids: set[str] = set()
    batch_size = 1000

    for offset in range(0, max_recent, batch_size):
        try:
            data = fetch_json(
                f"{DEKALB_PERMITS_URL}/query",
                {
                    "where": "addedDateTime IS NOT NULL",
                    "outFields": (
                        "id,applicationNumber,applicationName,locationLine1,location,"
                        "addedDateTime,issuedDateTime,finalizedDateTime,cooIssuedDateTime,"
                        "declaredValuation,calculatedValuation,squareFootage,comments,"
                        "OccupancyTypeDescription,WorkTypeDescription,processState,statusDescription,"
                        "primaryContactName,primaryContactPhone,primaryContactEMailAddress,District"
                    ),
                    "orderByFields": "addedDateTime DESC",
                    "resultOffset": offset,
                    "resultRecordCount": batch_size,
                    "outSR": "4326",
                    "f": "json",
                },
                timeout=25,
            )
            feats = data.get("features", [])
            if not feats:
                break
        except Exception as e:
            print(f"   Warning: DeKalb batch offset={offset} failed: {e}")
            break

        rows = []
        for feat in feats:
            a = feat.get("attributes") or {}
            app_num = str(a.get("applicationNumber") or a.get("id") or "").strip()
            if not app_num:
                continue
            pid = f"dekalb:{app_num}"
            if pid in seen_ids:
                continue
            seen_ids.add(pid)

            lat, lng = extract_centroid(feat.get("geometry"))
            occ = (a.get("OccupancyTypeDescription") or "").strip()
            wt = (a.get("WorkTypeDescription") or "").strip()
            pstate = (a.get("processState") or "").strip()
            sdesc = (a.get("statusDescription") or "").strip()
            combined = f"{occ} {wt}".lower()

            # Stage classification
            if a.get("finalizedDateTime") or a.get("cooIssuedDateTime") or "closed" in sdesc.lower() or "final" in pstate.lower():
                stage = "Completed"
            elif a.get("issuedDateTime") or "issued" in pstate.lower() or "inspection" in pstate.lower():
                stage = "Under Construction"
            else:
                stage = "Planning"

            # Category classification
            if "demo" in combined:
                category = "Demolition"
            elif "land" in combined or "site" in combined or "grading" in combined:
                category = "Land Disturbance"
            elif "multi" in combined or "apartment" in combined or "townhome" in combined:
                category = "Multifamily"
            elif any(k in combined for k in ("commercial", "office", "retail", "industrial", "warehouse", "business", "assembly", "mercantile", "institutional")):
                category = "Commercial New" if "new" in combined else "Commercial Alteration"
            elif any(k in combined for k in ("single family", "residential", "sfd", "dwelling", "house")):
                category = "Residential New" if "new" in combined else "Residential Reno / Add"
            else:
                category = "Commercial Alteration" if "commercial" in (a.get("comments") or "").lower() else "Other"

            val = max(safe_float(a.get("declaredValuation"), 0.0), safe_float(a.get("calculatedValuation"), 0.0))
            sqft = safe_float(a.get("squareFootage"), 0.0) or None
            opened = ms_to_iso(a.get("addedDateTime"))
            sdate = ms_to_iso(a.get("finalizedDateTime") or a.get("issuedDateTime")) or opened

            addr = (a.get("locationLine1") or a.get("location") or "").strip()
            title = (a.get("applicationName") or "").strip() or addr or f"DeKalb Permit #{app_num}"
            cname = (a.get("primaryContactName") or "").strip() or None
            cphone = (a.get("primaryContactPhone") or "").strip() or None
            cemail = (a.get("primaryContactEMailAddress") or "").strip() or None
            comments = (a.get("comments") or "").strip() or None
            dist = (a.get("District") or "").strip()

            rows.append(
                (
                    pid,
                    f"DK-{app_num}",
                    "DeKalb County Permits",
                    "DeKalb County",
                    title,
                    f"{addr}, DeKalb County, GA" if addr else "DeKalb County, GA",
                    f"District {dist}" if dist else "DeKalb",
                    None,
                    None,
                    None,
                    cname,
                    category,
                    occ or category,
                    wt or "Building Permit",
                    stage,
                    pstate or sdesc or "Open",
                    val,
                    None,
                    opened,
                    sdate,
                    lat,
                    lng,
                    None,
                    f"http://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat},{lng}" if lat and lng else None,
                    json.dumps({"district": dist, "status": sdesc}),
                    now_iso,
                    cname,
                    cphone,
                    cemail,
                    sqft,
                    None,
                    comments,
                )
            )
        if rows:
            conn.executemany(UPSERT_SQL, rows)
            conn.commit()
            inserted += len(rows)
        if len(feats) < batch_size:
            break

    print(f"   Synced {inserted} DeKalb County permits & applications.")
    return inserted


def sync_marietta_developments(conn: sqlite3.Connection, now_iso: str) -> int:
    print("-> Syncing City of Marietta (Cobb) Developments...")
    try:
        data = fetch_json(
            f"{MARIETTA_DEV_URL}/query",
            {"where": "1=1", "outFields": "*", "outSR": "4326", "resultRecordCount": 1000, "f": "json"},
        )
    except Exception as e:
        print(f"   Warning: Marietta failed: {e}")
        return 0

    rows = []
    for feat in data.get("features", []):
        a = feat.get("attributes") or {}
        oid = a.get("OBJECTID")
        name = (a.get("Name") or a.get("NewName") or "").strip()
        if not oid or not name:
            continue
        lat, lng = extract_centroid(feat.get("geometry"))
        status = (a.get("Status") or "").strip()
        sl = status.lower()
        if any(k in sl for k in ("future", "plan", "propos", "approv", "zoning", "review")):
            stage = "Planning"
        elif any(k in sl for k in ("under construction", "active", "building", "construction")):
            stage = "Under Construction"
        elif any(k in sl for k in ("complete", "built", "exist")):
            stage = "Completed"
        else:
            stage = "Planning"

        dtype = (a.get("TYPE") or "").strip().upper()
        if dtype in ("APT", "MF", "MULTIFAMILY", "TH", "TOWNHOME", "CONDO"):
            category = "Multifamily"
        elif dtype in ("COM", "COMMERCIAL", "MIXED", "MU", "RET", "OFF", "IND"):
            category = "Commercial New"
        elif dtype in ("SFD", "SF", "RES", "SUB"):
            category = "Residential New"
        else:
            category = "Multifamily" if safe_int(a.get("Apt_units")) else "Commercial New"

        units = safe_int(a.get("UnitCount")) or safe_int(a.get("Apt_units")) or safe_int(a.get("Detached_Units"))
        acres = safe_float(a.get("ACREAGE"), 0.0) or None
        opened = ms_to_iso(a.get("created_date"))
        sdate = ms_to_iso(a.get("last_edited_date")) or opened

        desc_parts = []
        if dtype:
            desc_parts.append(f"Type: {dtype}")
        if units:
            desc_parts.append(f"{units} residential units")
        if a.get("PricePoint"):
            desc_parts.append(f"Price point: {a.get('PricePoint')}")

        rows.append(
            (
                f"marietta:{oid}",
                f"MAR-{oid}",
                "Marietta Developments",
                "Marietta (Cobb)",
                name,
                f"{name}, Marietta, GA",
                "Cobb County",
                None,
                None,
                None,
                None,
                category,
                dtype or "Development",
                f"Marietta Development ({dtype})" if dtype else "Development",
                stage,
                status or "Active",
                0.0,
                acres,
                opened,
                sdate,
                lat,
                lng,
                None,
                f"http://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat},{lng}" if lat and lng else None,
                json.dumps({"price_point": a.get("PricePoint"), "apt_units": a.get("Apt_units")}),
                now_iso,
                None,
                None,
                None,
                None,
                units,
                " · ".join(desc_parts) if desc_parts else None,
            )
        )
    if rows:
        conn.executemany(UPSERT_SQL, rows)
        conn.commit()
    print(f"   Synced {len(rows)} Marietta developments.")
    return len(rows)


def enrich_coa_parcels(conn: sqlite3.Connection, parcel_ids: set[str]) -> int:
    if not parcel_ids:
        return 0
    print(f"-> Enriching owner of record from COA Tax Parcels ({len(parcel_ids)} parcels)...")
    updated = 0
    plist = list(parcel_ids)
    chunk_size = 35
    for i in range(0, len(plist), chunk_size):
        chunk = plist[i : i + chunk_size]
        escaped = ",".join("'" + p.replace("'", "''") + "'" for p in chunk)
        try:
            data = fetch_json(
                f"{COA_PARCELS_URL}/query",
                {
                    "where": f"PARCELID IN ({escaped})",
                    "outFields": "PARCELID,OWNERNME1,OWNERNME2,PSTLADDRESS,TaxYear",
                    "returnGeometry": "false",
                    "f": "json",
                },
            )
            for feat in data.get("features", []):
                a = feat.get("attributes") or {}
                pid = (a.get("PARCELID") or "").strip()
                owner1 = (a.get("OWNERNME1") or "").strip()
                owner2 = (a.get("OWNERNME2") or "").strip()
                owner = " / ".join(x for x in (owner1, owner2) if x)
                mailing = (a.get("PSTLADDRESS") or "").strip()
                if pid and owner:
                    cur = conn.execute(
                        "UPDATE projects SET owner_name = ?, owner_mailing = ? WHERE parcel_id = ? AND (owner_name IS NULL OR owner_name = '')",
                        (owner, mailing, pid),
                    )
                    updated += cur.rowcount
            conn.commit()
        except Exception as e:
            print(f"   Warning: Parcel chunk {i} failed: {e}")
    print(f"   Enriched {updated} projects with Tax Parcel ownership.")
    return updated


def sync_coa_npu(conn: sqlite3.Connection, now_iso: str) -> int:
    print("-> Syncing City of Atlanta 2026 NPU Planning/Zoning Applications...")
    try:
        data = fetch_json(
            f"{COA_NPU_URL}/query",
            {"where": "1=1", "outFields": "*", "outSR": "4326", "resultRecordCount": 500, "f": "json"},
        )
    except Exception as e:
        print(f"   Warning: COA NPU failed: {e}")
        return 0

    rows = []
    for feat in data.get("features", []):
        a = feat.get("attributes") or {}
        oid = a.get("objectid")
        if oid is None:
            continue
        lat, lng = extract_centroid(feat.get("geometry"))
        addr = (a.get("Address") or "").strip()
        name = (a.get("NameNumber") or "").strip() or addr or f"NPU App #{oid}"
        apptype = (a.get("Apptype") or "").strip()
        rec = (a.get("Reccomendation") or a.get("decision_display") or "In Review").strip()
        opened = ms_to_iso(a.get("CreationDate"))
        sdate = ms_to_iso(a.get("EditDate")) or opened
        link = (a.get("ApplicationLink") or "").strip() or None
        rows.append(
            (
                f"coa-npu:{oid}", f"NPU-2026-{oid}", "Atlanta NPU Planning", "City of Atlanta",
                name, addr, (a.get("NPU") or "").strip(), None, None, None, None,
                "Planning / Zoning", "Planning / Zoning",
                f"NPU Application ({apptype})" if apptype else "NPU Planning Application",
                "Planning", rec, 0.0, None, opened, sdate, lat, lng, link, None,
                json.dumps({"npu": a.get("NPU"), "month": a.get("MonthChoice")}),
                now_iso, None, None, None, None, None, None,
            )
        )
    if rows:
        conn.executemany(UPSERT_SQL, rows)
        conn.commit()
    print(f"   Synced {len(rows)} Atlanta NPU planning applications.")
    return len(rows)


def sync_alpharetta(conn: sqlite3.Connection, now_iso: str) -> int:
    print("-> Syncing Alpharetta Commercial & Land Disturbance Permits...")
    total = 0
    for label, url, default_cat in [
        ("Alpharetta Commercial", ALPHARETTA_COM_URL, "Commercial Alteration"),
        ("Alpharetta Land Disturbance", ALPHARETTA_LDP_URL, "Land Disturbance"),
    ]:
        try:
            data = fetch_json(
                f"{url}/query",
                {"where": "1=1", "outFields": "*", "outSR": "4326", "resultRecordCount": 1000, "f": "json"},
            )
        except Exception as e:
            print(f"   Warning: {label} failed: {e}")
            continue

        rows = []
        for feat in data.get("features", []):
            a = feat.get("attributes") or {}
            cnum = (a.get("CASE_NUMBER") or "").strip()
            if not cnum:
                continue
            lat, lng = extract_centroid(feat.get("geometry"))
            ctype = (a.get("CASE_TYPE_DESC") or "").strip()
            cname = (a.get("CASE_NAME") or "").strip() or ctype or cnum
            loc = (a.get("Location") or "").strip()
            status_code = (a.get("RESULT_DISPLAY") or a.get("STATUS_CODE") or "").strip()
            sc_l = status_code.lower()
            if "issue" in sc_l or "approv" in sc_l:
                stage = "Under Construction"
            elif "close" in sc_l or "complete" in sc_l:
                stage = "Completed"
            else:
                stage = "Planning"

            cat = default_cat
            if "new" in ctype.lower() and "commercial" in ctype.lower():
                cat = "Commercial New"
            elif "ldp" in ctype.lower() or "land disturbance" in ctype.lower():
                cat = "Land Disturbance"

            opened = ms_to_iso(a.get("DATE_ENTERED") or a.get("created_date"))
            sdate = ms_to_iso(a.get("ACTUAL_END_DATE") or a.get("last_edited_date")) or opened

            rows.append(
                (
                    f"alpharetta:{cnum}", cnum, label, "Alpharetta",
                    cname, loc, "North Fulton", None, None, None, None,
                    cat, "Commercial" if "Commercial" in cat else "Land Disturbance",
                    ctype or label, stage, status_code or "Active",
                    0.0, None, opened, sdate, lat, lng, None, None,
                    json.dumps({"task": a.get("TASK_DESC"), "department": a.get("DEPARTMENT_NAME")}),
                    now_iso, None, None, None, None, None, a.get("TASK_DESC"),
                )
            )
        if rows:
            conn.executemany(UPSERT_SQL, rows)
            conn.commit()
            total += len(rows)
    print(f"   Synced {total} Alpharetta permits.")
    return total


def sync_johns_creek(conn: sqlite3.Connection, now_iso: str) -> int:
    print("-> Syncing Johns Creek Land Disturbance Permits...")
    try:
        data = fetch_json(
            f"{JOHNS_CREEK_LDP_URL}/query",
            {"where": "1=1", "outFields": "*", "outSR": "4326", "resultRecordCount": 500, "f": "json"},
        )
    except Exception as e:
        print(f"   Warning: Johns Creek failed: {e}")
        return 0

    rows = []
    for feat in data.get("features", []):
        a = feat.get("attributes") or {}
        fid = (a.get("FeatureID") or "").strip() or f"JC-{a.get('OBJECTID')}"
        lat, lng = extract_centroid(feat.get("geometry"))
        status = (a.get("Status") or "").strip()
        sl = status.lower()
        if any(k in sl for k in ("issued", "active", "under construction", "approved")):
            stage = "Under Construction"
        elif any(k in sl for k in ("review", "pending", "submitted", "applied")):
            stage = "Planning"
        elif any(k in sl for k in ("complete", "closed", "expired", "final")):
            stage = "Completed"
        else:
            stage = "Planning"

        opened = ms_to_iso(a.get("DateReceived"))
        sdate = ms_to_iso(a.get("DateIssued")) or opened
        acres = safe_float(a.get("AcresDisturbed") or a.get("AcresTotal"), 0.0) or None

        rows.append(
            (
                f"johnscreek:{fid}", fid, "Johns Creek LDP", "Johns Creek",
                (a.get("ProjectSiteName") or "").strip() or (a.get("Address") or "").strip() or fid,
                (a.get("Address") or "").strip(), "North Fulton", None,
                (a.get("Owner") or "").strip() or None, None,
                (a.get("ApplicantName") or "").strip() or None,
                "Land Disturbance", "Land Disturbance", "Land Disturbance Permit",
                stage, status or "Active", 0.0, acres, opened, sdate, lat, lng, None, None,
                json.dumps({"zoning_cases": a.get("RelatedZoningCases")}),
                now_iso, (a.get("ApplicantName") or "").strip() or None, None, None, None, None,
                f"Related zoning: {a.get('RelatedZoningCases')}" if a.get("RelatedZoningCases") else None,
            )
        )
    if rows:
        conn.executemany(UPSERT_SQL, rows)
        conn.commit()
    print(f"   Synced {len(rows)} Johns Creek land disturbance permits.")
    return len(rows)


def sync_sandy_springs(conn: sqlite3.Connection, now_iso: str) -> int:
    print("-> Syncing Sandy Springs Use Permits...")
    try:
        data = fetch_json(
            f"{SANDY_SPRINGS_USE_URL}/query",
            {"where": "1=1", "outFields": "*", "outSR": "4326", "resultRecordCount": 300, "f": "json"},
        )
    except Exception as e:
        print(f"   Warning: Sandy Springs failed: {e}")
        return 0

    rows = []
    for feat in data.get("features", []):
        a = feat.get("attributes") or {}
        cnum = (a.get("CASENUMBER") or "").strip() or f"SS-{a.get('OBJECTID')}"
        lat, lng = extract_centroid(feat.get("geometry"))
        addr = (a.get("ADDRESS") or "").strip()
        decision = (a.get("DECISION") or "Pending").strip()
        opened = ms_to_iso(a.get("DATEAPPROVED") or a.get("created_date"))
        sdate = ms_to_iso(a.get("UpdatedDate")) or opened
        link = (a.get("Web_Link") or "").strip() or None

        rows.append(
            (
                f"sandysprings:{cnum}", cnum, "Sandy Springs Use Permits", "Sandy Springs",
                f"Use Permit {cnum} — {addr}" if addr else f"Use Permit {cnum}",
                addr, "North Fulton", None, None, None, None,
                "Planning / Zoning", "Planning / Zoning",
                (a.get("TYPE") or "Conditional Use Permit").strip(),
                "Planning", decision, 0.0, None, opened, sdate, lat, lng, link, None,
                json.dumps({"cv_number": a.get("CVNUMBER")}),
                now_iso, None, None, None, None, None, None,
            )
        )
    if rows:
        conn.executemany(UPSERT_SQL, rows)
        conn.commit()
    print(f"   Synced {len(rows)} Sandy Springs use permits.")
    return len(rows)


def run_sync() -> dict:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    init_db(conn)

    started_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    cur = conn.execute("INSERT INTO sync_runs (started_at) VALUES (?)", (started_at,))
    run_id = cur.lastrowid
    conn.commit()

    counts = {}
    coa_count, top_parcels = sync_coa_permits(conn, started_at)
    counts["City of Atlanta Permits"] = coa_count
    counts["COA Parcel Owners Enriched"] = enrich_coa_parcels(conn, top_parcels)
    counts["DeKalb County Permits"] = sync_dekalb_permits(conn, started_at)
    counts["Marietta Developments"] = sync_marietta_developments(conn, started_at)
    counts["Atlanta NPU Planning"] = sync_coa_npu(conn, started_at)
    counts["Alpharetta Permits"] = sync_alpharetta(conn, started_at)
    counts["Johns Creek LDP"] = sync_johns_creek(conn, started_at)
    counts["Sandy Springs Use Permits"] = sync_sandy_springs(conn, started_at)

    total = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    finished_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    conn.execute(
        "UPDATE sync_runs SET finished_at=?, total_records=?, details_json=? WHERE id=?",
        (finished_at, total, json.dumps(counts), run_id),
    )
    conn.commit()
    conn.close()

    summary = {"total_in_db": total, "synced": counts, "finished_at": finished_at}
    print(f"\nSync complete! Total projects in DB: {total}")
    return summary


if __name__ == "__main__":
    run_sync()
