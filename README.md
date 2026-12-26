# Jan Aushadhi Finder — Monthly OTA Data Pipeline

This automated pipeline rebuilds and publishes fresh offline datasets for **Jan Aushadhi Finder** on the 1st of every month (`cron: "30 2 1 * *"`) and on manual dispatch (`workflow_dispatch`).

## Published Artifacts (`ota-latest`)
1. `indian_brands.db.z` — Gzip-compressed SQLite FTS4 index (`user_version = 2`) built from the latest active Indian A–Z medicine catalog.
2. `jan_aushadhi_products.csv` — Validated Jan Aushadhi Product & MRP list (`>= 2,000` active Drug Code items).
3. `manifest.json` — Release metadata, row counts, byte sizes, and exact SHA-256 checksums:

```json
{
  "schemaVersion": 1,
  "releaseDate": "2026-12-27",
  "generatedAtUtc": "2026-12-27T02:30:00Z",
  "brandsDb": {
    "version": "2026-12-27",
    "url": "https://.../indian_brands.db.z",
    "sha256": "...",
    "sizeBytes": 16711219,
    "rowCount": 242362
  },
  "janAushadhiCatalog": {
    "version": "2026-12-27",
    "url": "https://.../jan_aushadhi_products.csv",
    "sha256": "...",
    "sizeBytes": 248000,
    "rowCount": 2453
  }
}
```

## How the Android App Uses It
- `WorkManager` (`MonthlyOtaWorker`) wakes every 30 days **only on Wi-Fi (`NetworkType.UNMETERED`) and when battery is not low**.
- It fetches `manifest.json`, compares SHA-256 digests against installed versions, downloads only changed files, verifies SHA-256 + SQLite FTS4 / CSV integrity in staging storage, and atomically hot-swaps the live database and catalog with zero APK reinstall required.

## Optional Cloudflare R2 Mirror
The workflow publishes to **GitHub Releases (`ota-latest`)** out of the box for $0. To also mirror artifacts to a public Cloudflare R2 bucket, configure these GitHub repository Variables & Secrets:
- **Variables:** `R2_BUCKET`, `R2_PUBLIC_BASE_URL` (e.g. `https://ota.yourdomain.com`)
- **Secrets:** `R2_ENDPOINT`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`
