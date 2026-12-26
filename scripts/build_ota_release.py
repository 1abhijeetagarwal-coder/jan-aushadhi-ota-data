#!/usr/bin/env python3
"""
Builds monthly Over-the-Air (OTA) artifacts for Jan Aushadhi Finder:
  - indian_brands.db.z (gzipped SQLite FTS4 database of Indian branded medicines)
  - jan_aushadhi_products.csv (validated PMBI catalog CSV)
  - manifest.json (version metadata, SHA-256 checksums, sizes, and row counts)

Uses Python 3 standard library only so it runs in minimal CI containers with zero pip installs.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import urllib.request

DEFAULT_PRIMARY_BRAND_URL = (
    "https://raw.githubusercontent.com/junioralive/Indian-Medicine-Dataset/main/DATA/updated_indian_medicine_data.csv"
)
DEFAULT_FALLBACK_BRAND_URL = (
    "https://raw.githubusercontent.com/junioralive/Indian-Medicine-Dataset/main/DATA/indian_medicine_data.csv"
)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def download_file(url: str, dest_path: str) -> None:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "JanAushadhiFinder-OTA-Builder/1.0"},
    )
    with urllib.request.urlopen(req, timeout=180) as resp, open(dest_path, "wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)


def clean_salt(row: dict[str, str]) -> str:
    direct = (row.get("salt_composition") or "").strip()
    if direct:
        return " ".join(direct.split())
    parts = [
        (row.get("short_composition1") or "").strip(),
        (row.get("short_composition2") or "").strip(),
    ]
    parts = [" ".join(p.split()) for p in parts if p]
    return " + ".join(parts)


def parse_price(raw: str | None) -> float | None:
    if not raw:
        return None
    cleaned = raw.strip().replace(",", "").replace("₹", "").replace("Rs.", "").strip()
    if not cleaned:
        return None
    try:
        val = float(cleaned)
        if val > 0 and val == val:  # exclude <= 0 or NaN
            return round(val, 2)
    except ValueError:
        pass
    return None


def build_brands_sqlite(csv_path: str, db_path: str) -> int:
    if os.path.exists(db_path):
        os.remove(db_path)

    # Allow large medicine_desc fields without crashing csv.DictReader
    csv.field_size_limit(min(sys.maxsize, 32 * 1024 * 1024))

    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode = DELETE;")
        cur.execute("PRAGMA synchronous = OFF;")
        cur.execute("PRAGMA user_version = 2;")
        cur.execute("CREATE TABLE android_metadata (locale TEXT DEFAULT 'en_US');")
        cur.execute("INSERT INTO android_metadata (locale) VALUES ('en_US');")
        cur.execute(
            """
            CREATE TABLE brands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                name_lower TEXT NOT NULL,
                salt TEXT NOT NULL,
                price REAL,
                pack TEXT NOT NULL,
                manufacturer TEXT NOT NULL
            );
            """
        )

        batch: list[tuple[str, str, str, float | None, str, str]] = []
        row_count = 0

        with open(csv_path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                discontinued = (row.get("Is_discontinued") or "").strip().lower()
                if discontinued == "true":
                    continue

                name = " ".join((row.get("name") or "").split())
                if not name:
                    continue

                salt = clean_salt(row)
                if not salt:
                    continue

                price = parse_price(row.get("price"))
                pack = " ".join((row.get("pack_size_label") or "").split())
                manufacturer = " ".join((row.get("manufacturer_name") or "").split())

                batch.append((name, name.lower(), salt, price, pack, manufacturer))
                row_count += 1

                if len(batch) >= 10_000:
                    cur.executemany(
                        "INSERT INTO brands (name, name_lower, salt, price, pack, manufacturer) VALUES (?, ?, ?, ?, ?, ?)",
                        batch,
                    )
                    batch.clear()

        if batch:
            cur.executemany(
                "INSERT INTO brands (name, name_lower, salt, price, pack, manufacturer) VALUES (?, ?, ?, ?, ?, ?)",
                batch,
            )
            batch.clear()

        if row_count < 200_000:
            raise RuntimeError(f"Expected >= 200,000 brand rows, got only {row_count}")

        cur.execute("CREATE INDEX idx_brands_name_lower ON brands(name_lower);")
        cur.execute('CREATE VIRTUAL TABLE brands_fts USING fts4(name, salt, content="brands");')
        cur.execute("INSERT INTO brands_fts(brands_fts) VALUES('rebuild');")
        conn.commit()
        cur.execute("PRAGMA synchronous = NORMAL;")
        cur.execute("VACUUM;")
        conn.commit()
        return row_count
    finally:
        conn.close()


def inspect_brands_sqlite_gz(gz_path: str) -> int:
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        tmp_db = tmp.name
    try:
        with gzip.open(gz_path, "rb") as gz, open(tmp_db, "wb") as out:
            shutil.copyfileobj(gz, out, length=1024 * 1024)
        conn = sqlite3.connect(f"file:{tmp_db}?mode=ro", uri=True)
        try:
            count = conn.execute("SELECT COUNT(*) FROM brands").fetchone()[0]
            return int(count)
        finally:
            conn.close()
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)


def validate_and_count_jan_aushadhi_csv(csv_path: str) -> int:
    valid_rows = 0
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.reader(f)
        for idx, cols in enumerate(reader):
            if idx == 0 and any("drug code" in c.lower() for c in cols):
                continue
            if len(cols) >= 6 and cols[1].strip() and cols[2].strip():
                valid_rows += 1
    if valid_rows < 2_000:
        raise RuntimeError(f"Jan Aushadhi CSV validation failed: only {valid_rows} valid rows (< 2,000)")
    return valid_rows


def compress_gzip(src_path: str, dst_path: str) -> None:
    with open(src_path, "rb") as src, gzip.open(dst_path, "wb", compresslevel=9) as dst:
        shutil.copyfileobj(src, dst, length=1024 * 1024)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Jan Aushadhi Finder OTA database & manifest.")
    parser.add_argument("--base-url", required=True, help="Public HTTPS base URL without trailing slash.")
    parser.add_argument("--brand-csv-url", default=DEFAULT_PRIMARY_BRAND_URL, help="Primary Indian medicine CSV URL.")
    parser.add_argument("--jan-aushadhi-csv", default="data/jan_aushadhi_products.csv", help="Local Jan Aushadhi CSV path.")
    parser.add_argument("--jan-aushadhi-csv-url", default="", help="Optional HTTPS URL override for Jan Aushadhi CSV.")
    parser.add_argument("--out-dir", default="dist", help="Output directory for release artifacts.")
    parser.add_argument("--manifest-only", action="store_true", help="Regenerate manifest.json from existing dist files.")
    args = parser.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    base_url = args.base_url.rstrip("/")
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    release_date = now_utc.strftime("%Y-%m-%d")
    generated_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    brands_gz_out = os.path.join(args.out_dir, "indian_brands.db.z")
    catalog_csv_out = os.path.join(args.out_dir, "jan_aushadhi_products.csv")
    manifest_out = os.path.join(args.out_dir, "manifest.json")

    if args.manifest_only:
        brands_rows = inspect_brands_sqlite_gz(brands_gz_out)
        catalog_rows = validate_and_count_jan_aushadhi_csv(catalog_csv_out)
    else:
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_brand_csv = os.path.join(tmpdir, "indian_brands_source.csv")
            try:
                print(f"Downloading Indian brands CSV from {args.brand_csv_url}...")
                download_file(args.brand_csv_url, raw_brand_csv)
            except Exception as primary_err:
                if args.brand_csv_url != DEFAULT_FALLBACK_BRAND_URL:
                    print(f"Primary URL failed ({primary_err}); trying fallback {DEFAULT_FALLBACK_BRAND_URL}...")
                    download_file(DEFAULT_FALLBACK_BRAND_URL, raw_brand_csv)
                else:
                    raise

            raw_db = os.path.join(tmpdir, "indian_brands.db")
            print("Building SQLite FTS4 database...")
            brands_rows = build_brands_sqlite(raw_brand_csv, raw_db)
            print(f"Built SQLite DB with {brands_rows:,} active Indian brands. Compressing...")
            compress_gzip(raw_db, brands_gz_out)

            if args.jan_aushadhi_csv_url.strip():
                print(f"Downloading Jan Aushadhi catalog CSV from {args.jan_aushadhi_csv_url}...")
                download_file(args.jan_aushadhi_csv_url.strip(), catalog_csv_out)
            else:
                if not os.path.exists(args.jan_aushadhi_csv):
                    raise FileNotFoundError(f"Missing local catalog CSV: {args.jan_aushadhi_csv}")
                shutil.copy2(args.jan_aushadhi_csv, catalog_csv_out)

            catalog_rows = validate_and_count_jan_aushadhi_csv(catalog_csv_out)
            print(f"Validated Jan Aushadhi catalog CSV with {catalog_rows:,} rows.")

    manifest = {
        "schemaVersion": 1,
        "releaseDate": release_date,
        "generatedAtUtc": generated_at,
        "brandsDb": {
            "version": release_date,
            "url": f"{base_url}/indian_brands.db.z",
            "sha256": sha256_file(brands_gz_out),
            "sizeBytes": os.path.getsize(brands_gz_out),
            "rowCount": brands_rows,
        },
        "janAushadhiCatalog": {
            "version": release_date,
            "url": f"{base_url}/jan_aushadhi_products.csv",
            "sha256": sha256_file(catalog_csv_out),
            "sizeBytes": os.path.getsize(catalog_csv_out),
            "rowCount": catalog_rows,
        },
    }

    with open(manifest_out, "w", encoding="utf-8") as mf:
        json.dump(manifest, mf, indent=2)
        mf.write("\n")

    print(f"Wrote {manifest_out}:")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
