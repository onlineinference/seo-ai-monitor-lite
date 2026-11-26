from __future__ import annotations

import asyncio
import csv
import io
import time
import urllib.parse
import zipfile
from datetime import date, timedelta
from typing import Any

import google.auth.transport.requests
import httpx
from google.oauth2 import service_account

from app.config import get_settings, redact_secrets
from app.db import get_brand_profile, get_conn
from app.scorer import canonicalize_url

GSC_SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
MAX_UNCOMPRESSED_ZIP_BYTES = 50 * 1024 * 1024  # 50 MB
GSC_PAGE_SIZE = 25_000
GSC_MAX_SYNC_ROWS = 100_000

_token_cache: tuple[str, float] | None = None
_sites_cache: tuple[list[str], float] | None = None


def _parse_int(val: Any) -> int:
    s = str(val or "").strip().replace(",", "")
    if not s:
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def _parse_float(val: Any, *, is_ctr: bool = False) -> float:
    s = str(val or "").strip().replace(",", "")
    if not s:
        return 0.0
    if s.endswith("%"):
        try:
            return float(s[:-1].strip()) / 100.0
        except ValueError:
            return 0.0
    try:
        num = float(s)
        if is_ctr and num > 1.0:
            return num / 100.0
        return num
    except ValueError:
        return 0.0


def _pick_col(headers: list[str], candidates: tuple[str, ...]) -> str | None:
    lower_map = {h.strip().lower().lstrip("\ufeff"): h for h in headers}
    for c in candidates:
        if c in lower_map:
            return lower_map[c]
    return None


def _classify_and_parse_csv(csv_text: str) -> dict[str, Any]:
    """Parses a CSV and classifies it as 'granular' (query+page), 'query_only', 'page_only', or 'unsupported'."""
    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames:
        return {"kind": "unsupported", "rows": []}
    headers = list(reader.fieldnames)

    q_col = _pick_col(headers, ("query", "top queries", "queries", "keyword", "search query"))
    p_col = _pick_col(headers, ("page", "top pages", "pages", "url", "landing page", "page_url"))
    d_col = _pick_col(headers, ("date", "day"))
    clicks_col = _pick_col(headers, ("clicks",))
    imps_col = _pick_col(headers, ("impressions", "impr.", "impr"))
    ctr_col = _pick_col(headers, ("ctr", "click-through rate"))
    pos_col = _pick_col(headers, ("position", "avg. position", "average position", "pos"))

    if not q_col and not p_col:
        return {"kind": "unsupported", "rows": []}

    default_date = (date.today() - timedelta(days=3)).isoformat()
    rows: list[tuple[Any, ...]] = []

    if q_col and p_col:
        for raw in reader:
            q_val = str(raw.get(q_col) or "").strip()
            p_val = str(raw.get(p_col) or "").strip()
            if not q_val or not p_val:
                continue
            dt_val = str(raw.get(d_col) or "").strip() if d_col else default_date
            clicks = _parse_int(raw.get(clicks_col)) if clicks_col else 0
            imps = _parse_int(raw.get(imps_col)) if imps_col else 0
            ctr = (
                _parse_float(raw.get(ctr_col), is_ctr=True)
                if ctr_col and raw.get(ctr_col) not in (None, "")
                else (clicks / imps if imps > 0 else 0.0)
            )
            pos = _parse_float(raw.get(pos_col)) if pos_col else 0.0
            rows.append(
                (
                    dt_val or default_date,
                    q_val,
                    q_val.lower(),
                    p_val,
                    canonicalize_url(p_val),
                    clicks,
                    imps,
                    round(ctr, 6),
                    round(pos, 2),
                    "granular",
                )
            )
        return {"kind": "granular", "rows": rows}

    if q_col:
        for raw in reader:
            q_val = str(raw.get(q_col) or "").strip()
            if not q_val:
                continue
            clicks = _parse_int(raw.get(clicks_col)) if clicks_col else 0
            imps = _parse_int(raw.get(imps_col)) if imps_col else 0
            ctr = (
                _parse_float(raw.get(ctr_col), is_ctr=True)
                if ctr_col and raw.get(ctr_col) not in (None, "")
                else (clicks / imps if imps > 0 else 0.0)
            )
            pos = _parse_float(raw.get(pos_col)) if pos_col else 0.0
            # Snapshot query rows have empty page_url so they never inflate the homepage
            rows.append(
                (
                    "SNAPSHOT",
                    q_val,
                    q_val.lower(),
                    "",
                    "",
                    clicks,
                    imps,
                    round(ctr, 6),
                    round(pos, 2),
                    "zip_snapshot",
                )
            )
        return {"kind": "query_only", "rows": rows}

    # p_col only (e.g., Pages.csv inside a native GSC UI ZIP)
    for raw in reader:
        p_val = str(raw.get(p_col) or "").strip()  # type: ignore[arg-type]
        if not p_val:
            continue
        clicks = _parse_int(raw.get(clicks_col)) if clicks_col else 0
        imps = _parse_int(raw.get(imps_col)) if imps_col else 0
        ctr = (
            _parse_float(raw.get(ctr_col), is_ctr=True)
            if ctr_col and raw.get(ctr_col) not in (None, "")
            else (clicks / imps if imps > 0 else 0.0)
        )
        pos = _parse_float(raw.get(pos_col)) if pos_col else 0.0
        rows.append(
            (
                canonicalize_url(p_val),
                p_val,
                clicks,
                imps,
                round(ctr, 6),
                round(pos, 2),
            )
        )
    return {"kind": "page_only", "rows": rows}


def _read_zip_csvs_bounded(raw_bytes: bytes) -> list[str]:
    texts: list[str] = []
    total_read = 0
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        infos = [info for info in zf.infolist() if not info.is_dir() and info.filename.lower().endswith(".csv")]
        if len(infos) > 25:
            raise ValueError("ZIP archive contains too many CSV files (max 25).")
        for info in infos:
            with zf.open(info, "r") as fp:
                chunks: list[bytes] = []
                while True:
                    chunk = fp.read(65536)
                    if not chunk:
                        break
                    total_read += len(chunk)
                    if total_read > MAX_UNCOMPRESSED_ZIP_BYTES:
                        raise ValueError("Uncompressed ZIP contents exceed the 50 MB safety limit.")
                    chunks.append(chunk)
                texts.append(b"".join(chunks).decode("utf-8-sig", errors="replace"))
    return texts


def get_gsc_data_mode() -> str:
    """Returns 'empty' | 'zip_aggregate_snapshot' | 'granular_single_period' | 'granular_time_series'."""
    with get_conn() as conn:
        granular = conn.execute(
            "SELECT COUNT(*) AS cnt, COUNT(DISTINCT date) AS d_cnt FROM gsc_rows WHERE source_mode = 'granular'"
        ).fetchone()
        if granular and int(granular["cnt"] or 0) > 0:
            return "granular_time_series" if int(granular["d_cnt"] or 0) >= 2 else "granular_single_period"

        snap_q = conn.execute(
            "SELECT COUNT(*) AS cnt FROM gsc_rows WHERE source_mode = 'zip_snapshot'"
        ).fetchone()["cnt"]
        snap_p = conn.execute("SELECT COUNT(*) AS cnt FROM gsc_page_snapshots").fetchone()["cnt"]
        if int(snap_q or 0) > 0 or int(snap_p or 0) > 0:
            return "zip_aggregate_snapshot"
    return "empty"


def ingest_gsc_upload(raw_bytes: bytes, filename: str) -> dict[str, Any]:
    """Ingests either a combined GSC query+page(+date) CSV or a native Search Console .zip snapshot."""
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError("Upload exceeds the 25 MB maximum file size.")

    csv_Payloads = (
        _read_zip_csvs_bounded(raw_bytes)
        if filename.lower().endswith(".zip")
        else [raw_bytes.decode("utf-8-sig", errors="replace")]
    )

    granular_rows: list[tuple[Any, ...]] = []
    query_snap_rows: list[tuple[Any, ...]] = []
    page_snap_rows: list[tuple[Any, ...]] = []

    for text in csv_Payloads:
        parsed = _classify_and_parse_csv(text)
        if parsed["kind"] == "granular":
            granular_rows.extend(parsed["rows"])
        elif parsed["kind"] == "query_only":
            query_snap_rows.extend(parsed["rows"])
        elif parsed["kind"] == "page_only":
            page_snap_rows.extend(parsed["rows"])

    if not granular_rows and not query_snap_rows and not page_snap_rows:
        raise ValueError(
            "No valid Search Console rows found. Expected columns like query/Top queries, page/Top pages, clicks, impressions, ctr, position."
        )

    with get_conn() as conn:
        if granular_rows:
            # Combined granular CSV supersedes any aggregate snapshot
            conn.execute("DELETE FROM gsc_rows WHERE source_mode = 'zip_snapshot'")
            conn.execute("DELETE FROM gsc_page_snapshots")
            conn.executemany(
                """
                INSERT INTO gsc_rows (
                    date, query, normalized_query, page_url, canonical_url,
                    clicks, impressions, ctr, position, source_mode
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date, query, page_url) DO UPDATE SET
                    clicks = excluded.clicks,
                    impressions = excluded.impressions,
                    ctr = excluded.ctr,
                    position = excluded.position,
                    source_mode = 'granular'
                """,
                granular_rows,
            )
            mode = get_gsc_data_mode()
            return {
                "filename": filename,
                "data_mode": mode,
                "rows_ingested": len(granular_rows),
                "distinct_queries": len({r[2] for r in granular_rows}),
                "distinct_pages": len({r[4] for r in granular_rows}),
            }

        # Aggregate snapshot mode (native GSC UI ZIP / Queries.csv / Pages.csv):
        # Replace previous snapshot cleanly so re-uploads never sum overlapping periods.
        conn.execute("DELETE FROM gsc_rows")
        if query_snap_rows:
            conn.executemany(
                """
                INSERT INTO gsc_rows (
                    date, query, normalized_query, page_url, canonical_url,
                    clicks, impressions, ctr, position, source_mode
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date, query, page_url) DO UPDATE SET
                    clicks = excluded.clicks,
                    impressions = excluded.impressions,
                    ctr = excluded.ctr,
                    position = excluded.position
                """,
                query_snap_rows,
            )
        if page_snap_rows or filename.lower().endswith(".zip"):
            conn.execute("DELETE FROM gsc_page_snapshots")
        if page_snap_rows:
            conn.executemany(
                """
                INSERT INTO gsc_page_snapshots (
                    canonical_url, page_url, clicks, impressions, ctr, position, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(canonical_url) DO UPDATE SET
                    clicks = excluded.clicks,
                    impressions = excluded.impressions,
                    ctr = excluded.ctr,
                    position = excluded.position,
                    updated_at = datetime('now')
                """,
                page_snap_rows,
            )

    return {
        "filename": filename,
        "data_mode": "zip_aggregate_snapshot",
        "rows_ingested": len(query_snap_rows) + len(page_snap_rows),
        "distinct_queries": len({r[2] for r in query_snap_rows}),
        "distinct_pages": len({r[0] for r in page_snap_rows}),
    }


def _mint_gsc_bearer_token_sync() -> str:
    sa_info = get_settings().get_google_service_account_info()
    if not sa_info:
        raise RuntimeError(
            "Google Search Console API credentials are not configured. Upload a CSV or set GOOGLE_APPLICATION_CREDENTIALS / GOOGLE_SERVICE_ACCOUNT_JSON."
        )
    creds = service_account.Credentials.from_service_account_info(sa_info, scopes=GSC_SCOPES)
    creds.refresh(google.auth.transport.requests.Request())
    if not creds.token:
        raise RuntimeError("Failed to obtain Google Search Console access token.")
    return str(creds.token)


async def get_gsc_bearer_token() -> str:
    """Returns a cached GSC OAuth token, refreshing off the event loop only when expired."""
    global _token_cache
    now = time.monotonic()
    if _token_cache is not None and now < _token_cache[1]:
        return _token_cache[0]
    token = await asyncio.to_thread(_mint_gsc_bearer_token_sync)
    _token_cache = (token, now + 2700.0)  # 45 minutes
    return token


async def list_gsc_sites(*, force_refresh: bool = False) -> list[str]:
    global _sites_cache
    if get_settings().get_google_service_account_info() is None:
        return []
    now = time.monotonic()
    if not force_refresh and _sites_cache is not None and now < _sites_cache[1]:
        return _sites_cache[0]
    try:
        token = await get_gsc_bearer_token()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                "https://www.googleapis.com/webmasters/v3/sites",
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code != 200:
                return []
            entries = resp.json().get("siteEntry") or []
        sites = [str(e["siteUrl"]) for e in entries if e.get("siteUrl")]
        _sites_cache = (sites, now + 600.0)
        return sites
    except Exception:
        return []


async def sync_gsc_api(*, days: int = 28, max_rows: int = GSC_MAX_SYNC_ROWS) -> dict[str, Any]:
    """Paginates Search Console searchAnalytics/query in 25,000-row pages via startRow."""
    brand = get_brand_profile()
    site_url = str(brand.get("gsc_site_url") or "").strip()
    if not site_url:
        raise ValueError(
            "Set a GSC Property URL (e.g., sc-domain:example.com) in Brand Settings first, or upload a GSC CSV."
        )

    token = await get_gsc_bearer_token()
    end_dt = date.today() - timedelta(days=3)
    start_dt = end_dt - timedelta(days=days)

    encoded = urllib.parse.quote(site_url, safe="")
    endpoint = f"https://www.googleapis.com/webmasters/v3/sites/{encoded}/searchAnalytics/query"

    params: list[tuple[Any, ...]] = []
    start_row = 0
    pages_fetched = 0

    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            while start_row < max_rows:
                batch_limit = min(GSC_PAGE_SIZE, max_rows - start_row)
                resp = await client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json={
                        "startDate": start_dt.isoformat(),
                        "endDate": end_dt.isoformat(),
                        "dimensions": ["date", "query", "page"],
                        "rowLimit": batch_limit,
                        "startRow": start_row,
                    },
                )
                resp.raise_for_status()
                raw_rows = resp.json().get("rows") or []
                pages_fetched += 1
                if not raw_rows:
                    break

                for r in raw_rows:
                    keys = r.get("keys") or []
                    if len(keys) < 3:
                        continue
                    dt_str, q_str, page_url = keys[0], keys[1].strip(), keys[2].strip()
                    params.append(
                        (
                            dt_str,
                            q_str,
                            q_str.lower(),
                            page_url,
                            canonicalize_url(page_url),
                            int(r.get("clicks", 0)),
                            int(r.get("impressions", 0)),
                            round(float(r.get("ctr", 0.0)), 6),
                            round(float(r.get("position", 0.0)), 2),
                            "granular",
                        )
                    )

                if len(raw_rows) < batch_limit:
                    break
                start_row += len(raw_rows)
    except Exception as exc:
        raise RuntimeError(redact_secrets(f"GSC API sync failed: {exc}")) from None

    if params:
        with get_conn() as conn:
            conn.execute("DELETE FROM gsc_rows WHERE source_mode = 'zip_snapshot'")
            conn.execute("DELETE FROM gsc_page_snapshots")
            conn.executemany(
                """
                INSERT INTO gsc_rows (
                    date, query, normalized_query, page_url, canonical_url,
                    clicks, impressions, ctr, position, source_mode
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date, query, page_url) DO UPDATE SET
                    clicks = excluded.clicks,
                    impressions = excluded.impressions,
                    ctr = excluded.ctr,
                    position = excluded.position,
                    source_mode = 'granular'
                """,
                params,
            )

    return {
        "site_url": site_url,
        "data_mode": get_gsc_data_mode(),
        "rows_ingested": len(params),
        "pages_fetched": pages_fetched,
        "truncated": len(params) >= max_rows,
        "start_date": start_dt.isoformat(),
        "end_date": end_dt.isoformat(),
    }
