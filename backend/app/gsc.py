from __future__ import annotations

import asyncio
import time
import urllib.parse
from datetime import date, timedelta
from typing import Any

import google.auth.transport.requests
import httpx
from google.oauth2 import service_account

from app.config import get_settings, redact_secrets
from app.db import get_brand_profile, get_conn, set_app_state
from app.scorer import canonicalize_url

GSC_SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]
GSC_PAGE_SIZE = 25_000
GSC_MAX_SYNC_ROWS = 100_000

_token_cache: tuple[str, float] | None = None
_sites_cache: tuple[list[str], float] | None = None


def get_gsc_data_mode() -> str:
    """Returns 'empty' | 'single_day' | 'time_series'."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt, COUNT(DISTINCT date) AS d_cnt FROM gsc_rows"
        ).fetchone()
        if row and int(row["cnt"] or 0) > 0:
            return "time_series" if int(row["d_cnt"] or 0) >= 2 else "single_day"
    return "empty"


def _mint_gsc_bearer_token_sync() -> str:
    sa_info = get_settings().get_google_service_account_info()
    if not sa_info:
        raise RuntimeError(
            "Google Search Console API credentials are not configured. Set GOOGLE_APPLICATION_CREDENTIALS locally or GOOGLE_SERVICE_ACCOUNT_JSON in the cloud."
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
            "Set a GSC Property URL (e.g., sc-domain:example.com) in Brand Settings before syncing."
        )

    days = max(1, min(days, 480))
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
                    if not q_str or not page_url:
                        continue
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

                if len(raw_rows) < batch_limit:
                    break
                start_row += len(raw_rows)
    except Exception as exc:
        raise RuntimeError(redact_secrets(f"GSC API sync failed: {exc}")) from None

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

    result = {
        "site_url": site_url,
        "data_mode": get_gsc_data_mode(),
        "rows_ingested": len(params),
        "distinct_queries": len({r[2] for r in params}),
        "distinct_pages": len({r[4] for r in params}),
        "pages_fetched": pages_fetched,
        "truncated": len(params) >= max_rows,
        "row_limit": max_rows,
        "start_date": start_dt.isoformat(),
        "end_date": end_dt.isoformat(),
    }
    # Kept so the UI can keep saying the stored data is partial after the sync message is gone
    set_app_state("last_gsc_sync", result)
    return result
