from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Request,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastmcp.utilities.lifespan import combine_lifespans
from pydantic import BaseModel, Field
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth import (
    AUTH_MAX_FAILURES_PER_MINUTE,
    auth_failures_by_ip,
    check_auth_rate_limit,
    client_ip,
    extract_token,
    record_auth_failure,
    safe_passcode_match,
    verify_passcode,
)
from app.bridge import (
    bulk_upsert_prompts,
    compute_opportunities,
    ensure_semantic_embeddings,
    get_comparison_window,
    get_embedding_status,
    get_keyword_bridge,
    get_prompt_detail,
    get_query_metrics_source,
    list_prompts_matrix,
    parse_bulk_prompts_text,
    synthesize_prompts_from_gsc,
)
from app.config import get_settings, redact_secrets
from app.db import (
    get_active_calibration,
    get_app_state,
    get_brand_profile,
    get_conn,
    init_db,
    save_brand_profile,
)
from app.demo_seed import load_demo_project
from app.gsc import (
    get_gsc_data_mode,
    list_gsc_sites,
    sync_gsc_api,
)
from app.mcp_server import build_mcp_http_app
from app.surfaces import (
    SURFACE_RUNNERS,
    available_surfaces,
    enrich_query_serp_signals,
    run_and_save_prompt_surfaces,
)
from app.weave_ops import (
    activate_calibration_version,
    backfill_stored_runs_to_weave,
    ensure_canary_prompt_ids,
    ensure_weave_ready,
    get_weave_calibration_state,
    get_weave_urls,
    list_weave_disagreements,
    log_cohort_weave_evaluation,
    reconcile_weave_project,
    record_human_feedback,
    rejudge_unjudged_framing,
    run_calibration_cycle,
    undo_human_feedback,
)

# Re-export for backwards-compatible test access
_auth_failures_by_ip = auth_failures_by_ip
_safe_passcode_match = safe_passcode_match
_ = AUTH_MAX_FAILURES_PER_MINUTE

_scan_lock = asyncio.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_current_job_id: str | None = None
_active_tasks: set[asyncio.Task[Any]] = set()

mcp_app = build_mcp_http_app()


class _MCPPathNormalizeMiddleware:
    """Rewrites exact '/mcp' to '/mcp/' in-process so reverse proxies never emit a 307 redirect."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == "/mcp":
            scope = {**scope, "path": "/mcp/"}
        await self.app(scope, receive, send)


def _find_static_dist() -> Path | None:
    """Finds built Vite SPA assets in Docker (/app/static) or monorepo (../frontend/dist)."""
    repo_root = Path(__file__).resolve().parents[2]
    for path in (Path("/app/static"), repo_root / "frontend" / "dist"):
        if (path / "index.html").is_file():
            return path.resolve()
    return None


@asynccontextmanager
async def api_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_db()
    # Before anything is logged: a changed WANDB_PROJECT makes stored Weave links stale
    reconcile_weave_project()
    ensure_weave_ready()
    # Fill in vectors missing from an earlier run without delaying startup
    embed_task = asyncio.create_task(ensure_semantic_embeddings())
    _active_tasks.add(embed_task)
    embed_task.add_done_callback(_active_tasks.discard)
    try:
        yield
    finally:
        embed_task.cancel()


lifespan = combine_lifespans(api_lifespan, mcp_app.lifespan)

app = FastAPI(
    title="SEO + AI Prompt Monitor (Lite)",
    version="0.3.0",
    lifespan=lifespan,
)

app.add_middleware(_MCPPathNormalizeMiddleware)

settings = get_settings()
origins = (
    ["*"]
    if settings.cors_origins.strip() == "*"
    else [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class BrandPayload(BaseModel):
    name: str
    domain: str
    aliases: list[str] = Field(default_factory=list)
    competitors: list[dict[str, Any]] = Field(default_factory=list)
    gsc_site_url: str = ""
    location: str = "United States"
    gl: str = "us"
    hl: str = "en"


class CreatePromptPayload(BaseModel):
    prompt_text: str
    intent_type: str = "evaluation"
    seed_query: str = ""


class BulkPromptsPayload(BaseModel):
    raw_text: str = ""
    items: list[CreatePromptPayload] = Field(default_factory=list)
    default_intent: str = "evaluation"


class RunPromptsPayload(BaseModel):
    prompt_ids: list[int] | None = None
    surfaces: list[str] | None = None
    log_weave_eval: bool = False
    eval_tag: str = ""


class WeaveFeedbackPayload(BaseModel):
    target_type: str  # 'surface_run' | 'bridge_match'
    prompt_run_id: int | None = None
    mention_rank_ok: bool | None = None
    citation_bucket_ok: bool | None = None
    human_framing: str | None = None
    domain_override_domain: str = ""
    domain_override_category: str = ""
    source_text: str = ""
    source_kind: str = "prompt"
    matched_gsc_query: str = ""
    matched_top_page: str = ""
    match_method: str = ""
    similarity: float | None = None
    bridge_verdict: str | None = None
    note: str = ""


class WeaveCalibratePayload(BaseModel):
    force_promote: bool = False


class WeaveBackfillPayload(BaseModel):
    limit: int = 36
    snapshot_baseline_eval: bool = True


class AdhocCheckPayload(BaseModel):
    prompt_text: str
    surfaces: list[str] | None = None


class SynthesizePayload(BaseModel):
    count: int = 5
    seed_query: str | None = None
    auto_save: bool = True


class EnrichQueryPayload(BaseModel):
    query: str


class CronRunPayload(BaseModel):
    sync_gsc: bool = True
    gsc_days: int = 28
    surfaces: list[str] | None = None


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "healthy", "service": "seo-ai-monitor-lite"}


@app.get("/api/auth/check")
async def auth_check(
    request: Request,
    x_app_password: Annotated[str | None, Header()] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, bool]:
    s = get_settings()
    if s.cloud_missing_password:
        return {
            "auth_required": True,
            "authenticated": False,
            "cloud_misconfigured": True,
        }
    expected = s.app_password.strip()
    if not expected:
        return {"auth_required": False, "authenticated": True, "cloud_misconfigured": False}

    ip = client_ip(request)
    if not check_auth_rate_limit(ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed passcode attempts. Wait 60 seconds and try again.",
        )
    provided = extract_token(x_app_password, authorization)
    if not provided:
        return {"auth_required": True, "authenticated": False, "cloud_misconfigured": False}

    ok = safe_passcode_match(provided, expected)
    if not ok:
        record_auth_failure(ip)
    return {"auth_required": True, "authenticated": ok, "cloud_misconfigured": False}


@app.get("/api/status", dependencies=[Depends(verify_passcode)])
async def api_status() -> dict[str, Any]:
    s = get_settings()
    gsc_configured = s.get_google_service_account_info() is not None
    cal = get_active_calibration()
    with get_conn() as conn:
        gsc_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM gsc_rows").fetchone()["cnt"]
        prompt_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM prompts").fetchone()["cnt"]
        # Grades made by people; agent suggestions submitted over MCP are not counted
        ann_cnt = conn.execute(
            "SELECT COUNT(*) AS cnt FROM human_annotations WHERE source != 'mcp'"
        ).fetchone()["cnt"]
    return {
        "openai_configured": bool(s.openai_api_key),
        "serpapi_configured": bool(s.serpapi_key),
        "gsc_api_configured": gsc_configured,
        "weave_configured": bool(s.wandb_api_key.strip()),
        "weave_project": s.weave_project_path,
        "weave_urls": get_weave_urls(),
        "weave_project_switch": get_app_state("weave_project_switch"),
        "active_calibration_version": int(cal["version_id"]),
        "active_calibration_label": str(cal["label"]),
        "annotation_count": int(ann_cnt),
        "available_surfaces": available_surfaces(),
        "openai_model": s.openai_model,
        "gsc_row_count": int(gsc_cnt),
        "gsc_data_mode": get_gsc_data_mode(),
        "gsc_comparison_window": get_comparison_window(),
        "gsc_query_metrics_source": get_query_metrics_source(),
        "last_gsc_sync": get_app_state("last_gsc_sync"),
        "embedding_status": get_embedding_status(),
        "prompt_count": int(prompt_cnt),
        "persistent_volume": s.using_persistent_volume,
        "auth_enabled": bool(s.app_password.strip()),
        "mcp_endpoint": "/mcp",
    }


@app.get("/api/gsc/sites", dependencies=[Depends(verify_passcode)])
async def get_gsc_accessible_sites() -> dict[str, list[str]]:
    return {"sites": await list_gsc_sites()}


@app.get("/api/brand", dependencies=[Depends(verify_passcode)])
async def get_brand() -> dict[str, Any]:
    return get_brand_profile()


@app.put("/api/brand", dependencies=[Depends(verify_passcode)])
async def update_brand(payload: BrandPayload) -> dict[str, Any]:
    return save_brand_profile(payload.model_dump())


@app.post("/api/demo/load", dependencies=[Depends(verify_passcode)])
async def load_demo(replace_existing: bool = False) -> dict[str, Any]:
    # Loading the demo deletes every prompt, run, GSC row, grade and calibration version,
    # so an existing project is only overwritten when the caller asks for that explicitly.
    with get_conn() as conn:
        prompt_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM prompts").fetchone()["cnt"]
        gsc_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM gsc_rows").fetchone()["cnt"]
        ann_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM human_annotations").fetchone()["cnt"]
    if (prompt_cnt or gsc_cnt or ann_cnt) and not replace_existing:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This project already has data ({prompt_cnt:,} prompts, {gsc_cnt:,} Search Console rows, "
                f"{ann_cnt:,} human grades). Loading the demo would delete all of it. "
                "Pass replace_existing=true to confirm."
            ),
        )
    res = load_demo_project()
    await ensure_semantic_embeddings()
    return res


@app.get("/api/prompts", dependencies=[Depends(verify_passcode)])
async def get_prompts() -> dict[str, Any]:
    return list_prompts_matrix()


@app.post("/api/prompts", dependencies=[Depends(verify_passcode)])
async def add_prompt(payload: CreatePromptPayload) -> dict[str, Any]:
    text = payload.prompt_text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="prompt_text is required")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO prompts (prompt_text, intent_type, seed_query, source)
            VALUES (?, ?, ?, 'manual')
            ON CONFLICT(prompt_text) DO UPDATE SET
                intent_type = excluded.intent_type,
                seed_query = CASE WHEN excluded.seed_query != '' THEN excluded.seed_query ELSE prompts.seed_query END
            """,
            (text, payload.intent_type, payload.seed_query.strip()),
        )
        row = conn.execute("SELECT * FROM prompts WHERE prompt_text = ?", (text,)).fetchone()
    await ensure_semantic_embeddings()
    return dict(row) if row else {}


@app.post("/api/prompts/bulk", dependencies=[Depends(verify_passcode)])
async def bulk_add_prompts_route(payload: BulkPromptsPayload) -> dict[str, Any]:
    merged: list[dict[str, Any]] = [item.model_dump() for item in payload.items]
    if payload.raw_text.strip():
        merged.extend(parse_bulk_prompts_text(payload.raw_text, default_intent=payload.default_intent))
    try:
        return await bulk_upsert_prompts(merged, default_intent=payload.default_intent, source="bulk")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/prompts/{prompt_id}", dependencies=[Depends(verify_passcode)])
async def delete_prompt(prompt_id: int) -> dict[str, Any]:
    with get_conn() as conn:
        conn.execute("DELETE FROM prompts WHERE id = ?", (prompt_id,))
    return {"deleted": prompt_id}


@app.get("/api/prompts/{prompt_id}", dependencies=[Depends(verify_passcode)])
async def prompt_detail(prompt_id: int) -> dict[str, Any]:
    try:
        return get_prompt_detail(prompt_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def _start_background_scan_job(
    *,
    prompt_ids: list[int] | None,
    surfaces: list[str] | None,
    sync_gsc_first: bool = False,
    gsc_days: int = 28,
    log_weave_eval: bool = False,
    eval_tag: str = "",
) -> dict[str, Any]:
    global _current_job_id
    chosen = [s for s in (surfaces or available_surfaces()) if s in SURFACE_RUNNERS]
    if not chosen:
        raise HTTPException(
            status_code=400,
            detail="Add OPENAI_API_KEY and/or SERPAPI_KEY to run live AI surface checks.",
        )

    if _scan_lock.locked() and _current_job_id and _jobs.get(_current_job_id, {}).get("status") == "running":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A scan job ({_current_job_id}) is already running.",
        )

    with get_conn() as conn:
        if prompt_ids:
            placeholders = ",".join("?" for _ in prompt_ids)
            rows = conn.execute(
                f"SELECT id FROM prompts WHERE id IN ({placeholders})",
                tuple(prompt_ids),
            ).fetchall()
        else:
            rows = conn.execute("SELECT id FROM prompts ORDER BY id ASC").fetchall()

    ids = [int(r["id"]) for r in rows]
    job_id = uuid.uuid4().hex[:12]
    job_state: dict[str, Any] = {
        "job_id": job_id,
        "status": "running",
        "surfaces": chosen,
        "total_prompts": len(ids),
        "completed_prompts": 0,
        "gsc_sync": None,
        "weave_eval": None,
        "errors": [],
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "finished_at": None,
    }
    _jobs[job_id] = job_state
    _current_job_id = job_id

    async def _runner() -> None:
        async with _scan_lock:
            try:
                s = get_settings()
                brand = get_brand_profile()
                if log_weave_eval and ids and bool(s.wandb_api_key.strip()):
                    try:
                        await log_cohort_weave_evaluation(
                            prompt_ids=ids,
                            surfaces=chosen,
                            mode="stored_snapshot",
                            eval_tag=f"Pre-Run ({eval_tag or 'Cohort'})",
                        )
                    except Exception:
                        pass

                if sync_gsc_first and s.get_google_service_account_info() and brand.get("gsc_site_url"):
                    try:
                        job_state["gsc_sync"] = await sync_gsc_api(days=gsc_days)
                    except Exception as exc:
                        job_state["gsc_sync"] = {"error": redact_secrets(exc)}

                sem = asyncio.Semaphore(3)

                async def _one(pid: int) -> None:
                    async with sem:
                        try:
                            res = await run_and_save_prompt_surfaces(pid, chosen)
                            for err in res.get("errors") or []:
                                job_state["errors"].append(redact_secrets(err))
                        except Exception as exc:
                            job_state["errors"].append(redact_secrets(exc))
                        finally:
                            job_state["completed_prompts"] += 1

                await asyncio.gather(*[_one(pid) for pid in ids])
                await ensure_semantic_embeddings()

                if log_weave_eval and ids and bool(s.wandb_api_key.strip()):
                    try:
                        job_state["weave_eval"] = await log_cohort_weave_evaluation(
                            prompt_ids=ids,
                            surfaces=chosen,
                            mode="stored_snapshot",
                            eval_tag=eval_tag or "Post-Run Live",
                        )
                    except Exception as exc:
                        job_state["weave_eval"] = {"error": redact_secrets(exc)}

                job_state["status"] = (
                    "failed"
                    if ids and len(job_state["errors"]) >= len(ids) * len(chosen)
                    else "completed"
                )
            except Exception as exc:
                job_state["errors"].append(redact_secrets(exc))
                job_state["status"] = "failed"
            finally:
                job_state["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    task = asyncio.create_task(_runner())
    _active_tasks.add(task)
    task.add_done_callback(_active_tasks.discard)
    return job_state


@app.post(
    "/api/prompts/run",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_passcode)],
)
async def run_prompts(payload: RunPromptsPayload) -> dict[str, Any]:
    return await _start_background_scan_job(
        prompt_ids=payload.prompt_ids,
        surfaces=payload.surfaces,
        sync_gsc_first=False,
        log_weave_eval=payload.log_weave_eval,
        eval_tag=payload.eval_tag,
    )


@app.get("/api/jobs/current", dependencies=[Depends(verify_passcode)])
async def current_job() -> dict[str, Any]:
    if not _current_job_id or _current_job_id not in _jobs:
        return {"status": "idle"}
    return _jobs[_current_job_id]


@app.get("/api/jobs/{job_id}", dependencies=[Depends(verify_passcode)])
async def get_job(job_id: str) -> dict[str, Any]:
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
    return job


@app.post("/api/prompts/adhoc", dependencies=[Depends(verify_passcode)])
async def adhoc_check(payload: AdhocCheckPayload) -> dict[str, Any]:
    text = payload.prompt_text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="prompt_text is required")
    chosen = [s for s in (payload.surfaces or available_surfaces()) if s in SURFACE_RUNNERS]
    if not chosen:
        raise HTTPException(
            status_code=400,
            detail="Add OPENAI_API_KEY and/or SERPAPI_KEY to run live checks.",
        )
    brand = get_brand_profile()
    raw = await asyncio.gather(
        *[SURFACE_RUNNERS[s](text, brand) for s in chosen], return_exceptions=True
    )
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for s_name, item in zip(chosen, raw):
        if isinstance(item, Exception):
            errors.append(redact_secrets(f"{s_name}: {item}"))
        else:
            results.append(item)
    return {"prompt_text": text, "results": results, "errors": errors}


@app.post("/api/gsc/sync", dependencies=[Depends(verify_passcode)])
async def trigger_gsc_sync(days: int = 28) -> dict[str, Any]:
    try:
        res = await sync_gsc_api(days=days)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(exc)) from exc
    await ensure_semantic_embeddings()
    return res


@app.get("/api/bridge", dependencies=[Depends(verify_passcode)])
async def bridge_view(
    search: str | None = None,
    only_connected: bool = False,
) -> dict[str, Any]:
    return get_keyword_bridge(search=search, only_connected=only_connected)


@app.post("/api/keywords/enrich", dependencies=[Depends(verify_passcode)])
async def enrich_keyword(payload: EnrichQueryPayload) -> dict[str, Any]:
    try:
        return await enrich_query_serp_signals(payload.query)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(exc)) from exc


@app.post("/api/prompts/synthesize", dependencies=[Depends(verify_passcode)])
async def synthesize_prompts(payload: SynthesizePayload) -> dict[str, Any]:
    try:
        return await synthesize_prompts_from_gsc(
            count=payload.count,
            seed_query=payload.seed_query,
            auto_save=payload.auto_save,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(exc)) from exc


@app.get("/api/opportunities", dependencies=[Depends(verify_passcode)])
async def list_opportunities() -> dict[str, Any]:
    return {"opportunities": compute_opportunities()}


@app.get("/api/weave/state", dependencies=[Depends(verify_passcode)])
async def weave_state_route() -> dict[str, Any]:
    return get_weave_calibration_state()


@app.get("/api/weave/disagreements", dependencies=[Depends(verify_passcode)])
async def weave_disagreements_route() -> dict[str, Any]:
    return {"disagreements": list_weave_disagreements()}


@app.post("/api/weave/feedback", dependencies=[Depends(verify_passcode)])
async def weave_feedback_route(payload: WeaveFeedbackPayload) -> dict[str, Any]:
    dom_ov: dict[str, str] = {}
    if payload.domain_override_domain.strip() and payload.domain_override_category.strip():
        dom_ov[payload.domain_override_domain.strip()] = payload.domain_override_category.strip()
    try:
        return await record_human_feedback(
            {
                "target_type": payload.target_type,
                "prompt_run_id": payload.prompt_run_id,
                "mention_rank_ok": payload.mention_rank_ok,
                "citation_bucket_ok": payload.citation_bucket_ok,
                "human_framing": payload.human_framing,
                "domain_override": dom_ov,
                "source_text": payload.source_text,
                "source_kind": payload.source_kind,
                "candidate_query": payload.matched_gsc_query,
                "top_page": payload.matched_top_page,
                "match_method": payload.match_method,
                "similarity": payload.similarity,
                "bridge_verdict": payload.bridge_verdict,
                "note": payload.note,
            }
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/weave/feedback/{annotation_id}", dependencies=[Depends(verify_passcode)])
async def weave_undo_feedback_route(annotation_id: int) -> dict[str, Any]:
    try:
        # Off the event loop: the Weave purge is a network call
        return await asyncio.to_thread(undo_human_feedback, annotation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/weave/calibrate", dependencies=[Depends(verify_passcode)])
async def weave_calibrate_route(payload: WeaveCalibratePayload | None = None) -> dict[str, Any]:
    opts = payload or WeaveCalibratePayload()
    try:
        return await run_calibration_cycle(force_promote=opts.force_promote)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(exc)) from exc


@app.post("/api/weave/rollback/{version_id}", dependencies=[Depends(verify_passcode)])
async def weave_rollback_route(version_id: int) -> dict[str, Any]:
    try:
        return activate_calibration_version(version_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/weave/backfill", dependencies=[Depends(verify_passcode)])
async def weave_backfill_route(payload: WeaveBackfillPayload | None = None) -> dict[str, Any]:
    opts = payload or WeaveBackfillPayload()
    try:
        return await backfill_stored_runs_to_weave(
            limit=max(3, min(opts.limit, 120)),
            snapshot_baseline_eval=opts.snapshot_baseline_eval,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(exc)) from exc


@app.post("/api/runs/rejudge-framing", dependencies=[Depends(verify_passcode)])
async def rejudge_framing_route(limit: int = 60) -> dict[str, Any]:
    """One-off repair for runs stored before the framing judge existed; call until nothing is judged."""
    try:
        return await rejudge_unjudged_framing(limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(
    "/api/weave/run-canary",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_passcode)],
)
async def weave_run_canary_route() -> dict[str, Any]:
    canary_ids = ensure_canary_prompt_ids(size=12)
    if not canary_ids:
        raise HTTPException(status_code=400, detail="Add tracked prompts before running the Canary set.")
    return await _start_background_scan_job(
        prompt_ids=canary_ids,
        surfaces=None,
        sync_gsc_first=False,
        log_weave_eval=True,
        eval_tag="Canary 12-Prompt Live",
    )


@app.post(
    "/api/cron/run",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_passcode)],
)
async def scheduled_cron_run(payload: CronRunPayload | None = None) -> dict[str, Any]:
    """Non-blocking 202 webhook for GitHub Actions / Railway Cron; poll GET /api/jobs/{job_id}."""
    opts = payload or CronRunPayload()
    return await _start_background_scan_job(
        prompt_ids=None,
        surfaces=opts.surfaces,
        sync_gsc_first=opts.sync_gsc,
        gsc_days=opts.gsc_days,
    )


# Mount Streamable HTTP MCP server BEFORE SPA catch-all route
app.mount("/mcp", mcp_app)

# Serve compiled React SPA in production/Docker so 1 cloud container hosts UI + API + /mcp
_static_dir = _find_static_dist()
if _static_dir is not None:
    _assets_dir = _static_dir / "assets"
    if _assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> FileResponse:
        candidate = (_static_dir / full_path).resolve()
        if full_path and candidate.is_relative_to(_static_dir) and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(_static_dir / "index.html"))
