# Atlanta Construction Tracker

Live interactive map and permit/development tracker for **Metro Atlanta**, pulling directly from official public municipal and county ArcGIS REST APIs — no API keys or paywalls required.

## Live Data Sources (~9,700+ Projects)
- **City of Atlanta Building Permits & Tax Parcels** — recent filings + all \$500K+ commercial/multifamily/residential permits, with Parcel IDs, valuations, Accela links, Street View, and Tax Parcel ownership.
- **DeKalb County Building Permits & Applications** — updated daily with contractor/architect names, direct phone numbers, email addresses, square footage, and project scope descriptions.
- **City of Marietta (Cobb County) Developments** — planned, under-construction, and completed multifamily, townhome, and commercial developments with unit counts.
- **City of Atlanta 2026 NPU Planning/Zoning Applications** — neighborhood planning & zoning filings with application PDFs.
- **Alpharetta Commercial & Land Disturbance Permits** — updated daily.
- **Johns Creek Land Disturbance Permits** — applicant, owner, acres disturbed, and zoning cases.
- **Sandy Springs Use Permits** — conditional use permits with approval PDFs.

## Features
- **Stage & Recency Tabs:** Recent Filings (`7d`, `14d`, `30d`, `60d`, `90d`, `180d`, `1 yr`, `All time`, or custom days), Under Construction, Planning & Zoning, All Projects, and ★ Tracked.
- **Interactive Map:** Clustered color-coded pins, Streets / Satellite switcher, and **`⌖ Search this map area`** bounding-box filter.
- **Direct Contacts & Lead Tracking:** **`📞 Has Contact`** filter, clickable `tel:` / `mailto:` contact cards, CRM pipeline tags (`Watching`, `Contacted`, `Bidding`, `Site Visited`, `Passed`), personal tracking notes, and **CSV Export**.
- **Automated Daily Sync on GitHub Pages:** `.github/workflows/daily-sync.yml` runs every morning at 7:00 AM EST to pull fresh permits and update `docs/data/`.

## Run Locally
```bash
python3 scripts/sync_data.py
PORT=8787 python3 server.py
# Open http://127.0.0.1:8787
```
