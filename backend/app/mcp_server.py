from __future__ import annotations

import asyncio
from typing import Any

from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth import (
    check_auth_rate_limit,
    client_ip,
    extract_token,
    record_auth_failure,
    safe_passcode_match,
)
from app.bridge import (
    bulk_upsert_prompts,
    compute_opportunities,
    ensure_semantic_embeddings,
    get_keyword_bridge,
    get_prompt_detail,
    list_prompts_matrix,
    parse_bulk_prompts_text,
    synthesize_prompts_from_gsc,
)
from app.config import get_settings, redact_secrets
from app.db import get_brand_profile, get_conn, save_brand_profile
from app.gsc import get_gsc_data_mode, list_gsc_sites, sync_gsc_api
from app.surfaces import (
    SURFACE_RUNNERS,
    available_surfaces,
    enrich_query_serp_signals,
    run_and_save_prompt_surfaces,
)
from app.weave_ops import (
    activate_calibration_version,
    get_weave_calibration_state,
    list_weave_disagreements,
    record_human_feedback,
    run_calibration_cycle,
)


class MCPPasscodeMiddleware:
    """Guards /mcp with fail-closed cloud checks, per-IP rate limiting, and Bearer/X-App-Password verification."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        if request.method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        s = get_settings()
        if s.cloud_missing_password:
            resp = JSONResponse(
                {"error": "Cloud deployment detected without APP_PASSWORD configured."},
                status_code=503,
            )
            await resp(scope, receive, send)
            return

        expected = s.app_password.strip()
        if expected:
            ip = client_ip(request)
            if not check_auth_rate_limit(ip):
                resp = JSONResponse(
                    {"error": "Too many failed passcode attempts. Wait 60 seconds."},
                    status_code=429,
                )
                await resp(scope, receive, send)
                return

            provided = extract_token(
                request.headers.get("x-app-password"),
                request.headers.get("authorization"),
            )
            if not safe_passcode_match(provided, expected):
                record_auth_failure(ip)
                resp = JSONResponse(
                    {"error": "Unauthorized: valid Authorization: Bearer <APP_PASSWORD> required"},
                    status_code=401,
                )
                await resp(scope, receive, send)
                return

        await self.app(scope, receive, send)


mcp = FastMCP(
    "SEO-AI-Monitor-Lite",
    instructions=(
        "SEO + AI Search Monitor connecting Google AI Overviews, Google AI Mode, and OpenAI Web Search "
        "directly to the Google Search Console API (date × query × page) and SERP keyword signals."
    ),
)


@mcp.tool()
async def get_brand_and_status() -> dict[str, Any]:
    """Return configured brand profile, accessible Search Console properties, row counts, and API readiness."""
    s = get_settings()
    brand = get_brand_profile()
    sites = await list_gsc_sites()
    with get_conn() as conn:
        gsc_cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM gsc_rows").fetchone()["cnt"])
        prompt_cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM prompts").fetchone()["cnt"])
    return {
        "brand": brand,
        "accessible_gsc_sites": sites,
        "gsc_api_configured": s.get_google_service_account_info() is not None,
        "openai_configured": bool(s.openai_api_key),
        "serpapi_configured": bool(s.serpapi_key),
        "available_surfaces": available_surfaces(),
        "gsc_row_count": gsc_cnt,
        "gsc_data_mode": get_gsc_data_mode(),
        "prompt_count": prompt_cnt,
    }


@mcp.tool()
async def configure_brand(
    name: str,
    domain: str,
    gsc_site_url: str = "",
    aliases: list[str] | None = None,
    competitors: list[dict[str, str]] | None = None,
    location: str = "United States",
    gl: str = "us",
) -> dict[str, Any]:
    """Update the tracked brand, primary domain, Google Search Console property URL, aliases, and competitors."""
    current = get_brand_profile()
    return save_brand_profile(
        {
            "name": name,
            "domain": domain,
            "gsc_site_url": gsc_site_url or current["gsc_site_url"],
            "aliases": aliases if aliases is not None else current["aliases"],
            "competitors": competitors if competitors is not None else current["competitors"],
            "location": location,
            "gl": gl,
            "hl": current["hl"],
        }
    )


@mcp.tool()
async def sync_search_console(days: int = 28) -> dict[str, Any]:
    """Pull fresh daily date × query × page rows from the Google Search Console API (25k/page via startRow)."""
    res = await sync_gsc_api(days=days)
    await ensure_semantic_embeddings()
    return res


@mcp.tool()
async def get_search_console_bridge(
    search: str | None = None,
    only_connected: bool = True,
    limit: int = 50,
) -> dict[str, Any]:
    """Query Search Console keywords & pages tied to monitored prompts (with mapped prompts, fan-out queries, and page-level query rollups)."""
    return get_keyword_bridge(
        search=search,
        only_connected=only_connected,
        limit=max(1, min(limit, 250)),
    )


@mcp.tool()
async def enrich_gsc_keyword_signals(query: str) -> dict[str, Any]:
    """Fetch live SERP AI Overview presence, Organic Top-10 rank, People Also Ask, and free Google Autocomplete signals for a query."""
    return await enrich_query_serp_signals(query)


@mcp.tool()
async def get_seo_ai_opportunities() -> dict[str, Any]:
    """Return prioritized position-controlled AIO CTR cannibalization, striking-distance fan-out queries, and zero-AI-citation pages."""
    return {"opportunities": compute_opportunities()}


@mcp.tool()
async def list_tracked_prompts(prompt_id: int | None = None) -> dict[str, Any]:
    """List the 3-surface visibility matrix (AI Overviews, AI Mode, OpenAI Web Search), or full run details when prompt_id is given."""
    if prompt_id is not None:
        return get_prompt_detail(prompt_id)
    return list_prompts_matrix()


@mcp.tool()
async def bulk_add_prompts(
    prompts: list[str] | None = None,
    raw_text: str = "",
    default_intent: str = "evaluation",
) -> dict[str, Any]:
    """Bulk import multiple prompts (either a list of prompt strings or newline/CSV raw_text) with automatic deduplication and GSC semantic matching."""
    merged: list[dict[str, Any]] = [{"prompt_text": p} for p in (prompts or []) if p.strip()]
    if raw_text.strip():
        merged.extend(parse_bulk_prompts_text(raw_text, default_intent=default_intent))
    return await bulk_upsert_prompts(merged, default_intent=default_intent, source="mcp")


@mcp.tool()
async def generate_prompts_from_gsc(
    count: int = 5,
    seed_query: str | None = None,
    auto_save: bool = True,
) -> dict[str, Any]:
    """Synthesize conversational buyer prompts from top/cannibalized Google Search Console queries and PAA signals."""
    return await synthesize_prompts_from_gsc(
        count=max(1, min(count, 15)),
        seed_query=seed_query,
        auto_save=auto_save,
    )


@mcp.tool()
async def run_live_prompt_check(
    prompt_text: str,
    surfaces: list[str] | None = None,
    save_to_tracked: bool = False,
    seed_query: str = "",
) -> dict[str, Any]:
    """Run a live prompt check across AI Overviews, AI Mode, and/or OpenAI Web Search (optionally saving to SQLite)."""
    text = prompt_text.strip()
    if not text:
        raise ValueError("prompt_text is required")
    chosen = [s for s in (surfaces or available_surfaces()) if s in SURFACE_RUNNERS]
    if not chosen:
        raise RuntimeError("Configure OPENAI_API_KEY and/or SERPAPI_KEY to run live surface checks.")

    if save_to_tracked:
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO prompts (prompt_text, intent_type, seed_query, source)
                VALUES (?, 'evaluation', ?, 'mcp')
                ON CONFLICT(prompt_text) DO UPDATE SET
                    seed_query = CASE WHEN excluded.seed_query != '' THEN excluded.seed_query ELSE prompts.seed_query END
                """,
                (text, seed_query.strip()),
            )
            row = conn.execute("SELECT id FROM prompts WHERE prompt_text = ?", (text,)).fetchone()
        assert row is not None
        res = await run_and_save_prompt_surfaces(int(row["id"]), chosen)
        await ensure_semantic_embeddings()
        return res

    brand = get_brand_profile()
    raw = await asyncio.gather(
        *[
            (
                SURFACE_RUNNERS[s](text, brand, seed_query=seed_query.strip())
                if s == "ai_overview"
                else SURFACE_RUNNERS[s](text, brand)
            )
            for s in chosen
        ],
        return_exceptions=True,
    )
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for s_name, item in zip(chosen, raw):
        if isinstance(item, Exception):
            errors.append(redact_secrets(f"{s_name}: {item}"))
        else:
            results.append(item)
    return {"prompt_text": text, "results": results, "errors": errors}


@mcp.tool()
async def get_weave_state() -> dict[str, Any]:
    """Return W&B Weave trace/eval status, active calibration version, bridge thresholds, domain overrides, Canary slice, and recent human grades."""
    return get_weave_calibration_state()


@mcp.tool()
async def get_weave_disagreements() -> dict[str, Any]:
    """List human-graded surface runs and Search Console bridge matches where human reviewers disagreed with the system scorer."""
    return {"disagreements": list_weave_disagreements()}


@mcp.tool()
async def submit_weave_feedback(
    target_type: str,
    prompt_run_id: int | None = None,
    mention_rank_ok: bool | None = None,
    citation_bucket_ok: bool | None = None,
    human_framing: str | None = None,
    domain_override_domain: str = "",
    domain_override_category: str = "",
    source_text: str = "",
    matched_gsc_query: str = "",
    bridge_verdict: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Suggest a grade for a surface_run or bridge_match. It is stored as an agent suggestion (source 'mcp'): it does not change what the app shows, is not used for calibration, and cannot replace a grade a person has made. A person confirms it by grading the same item in the app or in W&B Weave."""
    dom_ov: dict[str, str] = {}
    if domain_override_domain.strip() and domain_override_category.strip():
        dom_ov[domain_override_domain.strip()] = domain_override_category.strip()
    return await record_human_feedback(
        {
            "target_type": target_type,
            "prompt_run_id": prompt_run_id,
            "mention_rank_ok": mention_rank_ok,
            "citation_bucket_ok": citation_bucket_ok,
            "human_framing": human_framing,
            "domain_override": dom_ov,
            "source_text": source_text,
            "candidate_query": matched_gsc_query,
            "bridge_verdict": bridge_verdict,
            "note": note,
            "source": "mcp",
        }
    )


@mcp.tool()
async def run_weave_calibration() -> dict[str, Any]:
    """Sync human grades from W&B Weave, score the active judge and matcher against them, and adopt new judge examples or bridge thresholds only where they measurably agree with people more on held-out grades. Overriding the gate is left to a person in the app."""
    return await run_calibration_cycle()


@mcp.tool()
async def rollback_weave_calibration(version_id: int) -> dict[str, Any]:
    """Instantly roll back the learned settings (bridge thresholds and framing few-shot rubric) to a previous calibration version (e.g. 0 for factory baseline). Individual human corrections such as blocked matches and domain categories stay until that grade is undone."""
    return activate_calibration_version(version_id)


def build_mcp_http_app() -> Any:
    return mcp.http_app(
        path="/",
        middleware=[Middleware(MCPPasscodeMiddleware)],
        stateless_http=True,
        json_response=True,
    )
