from __future__ import annotations

import csv
import io
import urllib.parse
import zipfile
from datetime import date, timedelta
from typing import Any

import google.auth.transport.requests
import httpx
from google.oauth2 import service_account

from app.config import get_settings
from app.db import get_brand_profile, get_conn
from app.scorer import canonicalize_url

GSC_SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]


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


def _parse_csv_text(csv_text: str, default_domain: str) -> list[tuple[Any, ...]]:
    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames:
        return []
    headers = list(reader.fieldnames)

    q_col = _pick_col(headers, ("query", "top queries", "queries", "keyword", "search query"))
    p_col = _pick_col(headers, ("page", "top pages", "pages", "url", "landing page", "page_url"))
    d_col = _pick_col(headers, ("date", "day"))
    clicks_col = _pick_col(headers, ("clicks",))
    imps_col = _pick_col(headers, ("impressions", "impr.", "impr"))
    ctr_col = _pick_col(headers, ("ctr", "click-through rate"))
    pos_col = _pick_col(headers, ("position", "avg. position", "average position", "pos"))

    if not q_col and not p_col:
        return []

    today_str = (date.today() - timedelta(days=3)).isoformat()
    fallback_page = f"https://{default_domain.strip().removeprefix('https://').removeprefix('http://').strip('/') or 'example.com'}/"

    rows: list[tuple[Any, ...]] = []
    for raw in reader:
        query_val = str(raw.get(q_col, "") if q_col else "(page-level aggregate)").strip()
        page_val = str(raw.get(p_col, "") if p_col else fallback_page).strip() or fallback_page
        date_val = str(raw.get(d_col, "") if d_col else today_str).strip() or today_str
        if not query_val:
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
                date_val,
                query_val,
                query_val.lower(),
                page_val,
                canonicalize_url(page_val),
                clicks,
                imps,
                round(ctr, 6),
                round(pos, 2),
            )
        )
    return rows


def ingest_gsc_upload(raw_bytes: bytes, filename: str) -> dict[str, Any]:
    """Ingests either a combined GSC query+page+date CSV or a native Search Console .zip export."""
    brand = get_brand_profile()
    domain = brand.get("domain", "example.com")
    parsed_rows: list[tuple[Any, ...]] = []

    if filename.lower().endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            # Prefer combined export or Queries.csv first
            csv_names.sort(key=lambda n: (0 if "quer" in n.lower() else 1, n))
            for name in csv_names:
                text = zf.read(name).decode("utf-8-sig", errors="replace")
                # Skip Dates.csv / Countries.csv / Devices.csv that lack query or page columns
                parsed_rows.extend(_parse_csv_text(text, domain))
    else:
        text = raw_bytes.decode("utf-8-sig", errors="replace")
        parsed_rows.extend(_parse_csv_text(text, domain))

    if not parsed_rows:
        raise ValueError(
            "No valid Search Console rows found. Expected columns like query/Top queries, page/Top pages, clicks, impressions, ctr, position."
        )

    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO gsc_rows (
                date, query, normalized_query, page_url, canonical_url,
                clicks, impressions, ctr, position
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, query, page_url) DO UPDATE SET
                clicks = excluded.clicks,
                impressions = excluded.impressions,
                ctr = excluded.ctr,
                position = excluded.position
            """,
            parsed_rows,
        )

    distinct_queries = len({r[2] for r in parsed_rows if r[1] != "(page-level aggregate)"})
    distinct_pages = len({r[4] for r in parsed_rows})
    return {
        "filename": filename,
        "rows_ingested": len(parsed_rows),
        "distinct_queries": distinct_queries,
        "distinct_pages": distinct_pages,
    }


def _get_gsc_bearer_token() -> str:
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


async def list_gsc_sites() -> list[str]:
    try:
        token = _get_gsc_bearer_token()
    except Exception:
        return []
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            "https://www.googleapis.com/webmasters/v3/sites",
            headers={"Authorization": f"Bearer {token}"},
        )
        if resp.status_code != 200:
            return []
        entries = resp.json().get("siteEntry") or []
    return [str(e["siteUrl"]) for e in entries if e.get("siteUrl")]


async def sync_gsc_api(*, days: int = 28, row_limit: int = 1000) -> dict[str, Any]:
    brand = get_brand_profile()
    site_url = str(brand.get("gsc_site_url") or "").strip()
    if not site_url:
        raise ValueError("Set a GSC Property URL (e.g., sc-domain:example.com) in Brand Settings first, or upload a GSC CSV.")

    token = _get_gsc_bearer_token()
    end_dt = date.today() - timedelta(days=3)
    start_dt = end_dt - timedelta(days=days)

    encoded = urllib.parse.quote(site_url, safe="")
    endpoint = f"https://www.googleapis.com/webmasters/v3/sites/{encoded}/searchAnalytics/query"

    async with httpx.AsyncClient(timeout=40.0) as client:
        resp = await client.post(
            endpoint,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={
                "startDate": start_dt.isoformat(),
                "endDate": end_dt.isoformat(),
                "dimensions": ["date", "query", "page"],
                "rowLimit": row_limit,
            },
        )
        resp.raise_for_status()
        raw_rows = resp.json().get("rows") or []

    params: list[tuple[Any, ...]] = []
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
            )
        )

    if params:
        with get_conn() as conn:
            conn.executemany(
                """
                INSERT INTO gsc_rows (
                    date, query, normalized_query, page_url, canonical_url,
                    clicks, impressions, ctr, position
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date, query, page_url) DO UPDATE SET
                    clicks = excluded.clicks,
                    impressions = excluded.impressions,
                    ctr = excluded.ctr,
                    position = excluded.position
                """,
                params,
            )

    return {
        "site_url": site_url,
        "rows_ingested": len(params),
        "start_date": start_dt.isoformat(),
        "end_date": end_dt.isoformat(),
    }
