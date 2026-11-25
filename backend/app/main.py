from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.bridge import (
    compute_opportunities,
    ensure_gsc_embeddings,
    get_keyword_bridge,
    get_prompt_detail,
    list_prompts_matrix,
    synthesize_prompts_from_gsc,
)
from app.config import get_settings
from app.db import get_brand_profile, get_conn, init_db, save_brand_profile
from app.demo_seed import load_demo_project
from app.gsc import ingest_gsc_upload, list_gsc_sites, sync_gsc_api
from app.surfaces import (
    SURFACE_RUNNERS,
    available_surfaces,
    enrich_query_serp_signals,
    run_and_save_prompt_surfaces,
)


def _find_static_dist() -> Path | None:
    """Finds built Vite SPA assets in Docker (/app/static) or monorepo (../frontend/dist)."""
    repo_root = Path(__file__).resolve().parents[2]
    candidates = [
        Path("/app/static"),
        repo_root / "frontend" / "dist",
    ]
    for path in candidates:
        if (path / "index.html").is_file():
            return path
    return None


def _extract_token(
    x_app_password: str | None,
    authorization: str | None,
) -> str:
    if x_app_password:
        return x_app_password.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


async def verify_passcode(
    x_app_password: Annotated[str | None, Header()] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    expected = get_settings().app_password.strip()
    if not expected:
        return
    provided = _extract_token(x_app_password, authorization)
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=401,
            detail="Passcode required. Enter APP_PASSWORD to access this cloud instance.",
        )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


app = FastAPI(
    title="SEO + AI Prompt Monitor (Lite)",
    version="0.1.0",
    lifespan=lifespan,
)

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


class RunPromptsPayload(BaseModel):
    prompt_ids: list[int] | None = None
    surfaces: list[str] | None = None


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
    x_app_password: Annotated[str | None, Header()] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, bool]:
    expected = get_settings().app_password.strip()
    if not expected:
        return {"auth_required": False, "authenticated": True}
    provided = _extract_token(x_app_password, authorization)
    ok = bool(provided and secrets.compare_digest(provided, expected))
    return {"auth_required": True, "authenticated": ok}


@app.get("/api/status", dependencies=[Depends(verify_passcode)])
async def api_status() -> dict[str, Any]:
    s = get_settings()
    gsc_configured = s.get_google_service_account_info() is not None
    gsc_sites = await list_gsc_sites() if gsc_configured else []
    with get_conn() as conn:
        gsc_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM gsc_rows").fetchone()["cnt"]
        prompt_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM prompts").fetchone()["cnt"]
    return {
        "openai_configured": bool(s.openai_api_key),
        "serpapi_configured": bool(s.serpapi_key),
        "gsc_api_configured": gsc_configured,
        "gsc_accessible_sites": gsc_sites,
        "available_surfaces": available_surfaces(),
        "openai_model": s.openai_model,
        "gsc_row_count": int(gsc_cnt),
        "prompt_count": int(prompt_cnt),
        "persistent_volume": s.using_persistent_volume,
        "auth_enabled": bool(s.app_password.strip()),
    }


@app.get("/api/brand", dependencies=[Depends(verify_passcode)])
async def get_brand() -> dict[str, Any]:
    return get_brand_profile()


@app.put("/api/brand", dependencies=[Depends(verify_passcode)])
async def update_brand(payload: BrandPayload) -> dict[str, Any]:
    return save_brand_profile(payload.model_dump())


@app.post("/api/demo/load", dependencies=[Depends(verify_passcode)])
async def load_demo() -> dict[str, Any]:
    return load_demo_project()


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
    return dict(row) if row else {}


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


async def _execute_prompt_batch(
    prompt_ids: list[int] | None,
    surfaces: list[str] | None,
) -> dict[str, Any]:
    chosen = surfaces or available_surfaces()
    if not chosen:
        raise HTTPException(
            status_code=400,
            detail="Add OPENAI_API_KEY and/or SERPAPI_KEY to run live AI surface checks.",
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
    sem = asyncio.Semaphore(3)

    async def _one(pid: int) -> dict[str, Any]:
        async with sem:
            return await run_and_save_prompt_surfaces(pid, chosen)

    batch = await asyncio.gather(*[_one(pid) for pid in ids], return_exceptions=True)
    errors: list[str] = []
    completed = 0
    for item in batch:
        if isinstance(item, Exception):
            errors.append(str(item))
        else:
            completed += 1
            errors.extend(item.get("errors") or [])

    await ensure_gsc_embeddings(max_queries=150)
    return {"prompts_checked": completed, "surfaces": chosen, "errors": errors}


@app.post("/api/prompts/run", dependencies=[Depends(verify_passcode)])
async def run_prompts(payload: RunPromptsPayload) -> dict[str, Any]:
    return await _execute_prompt_batch(payload.prompt_ids, payload.surfaces)


@app.post("/api/prompts/adhoc", dependencies=[Depends(verify_passcode)])
async def adhoc_check(payload: AdhocCheckPayload) -> dict[str, Any]:
    text = payload.prompt_text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="prompt_text is required")
    chosen = payload.surfaces or available_surfaces()
    if not chosen:
        raise HTTPException(
            status_code=400,
            detail="Add OPENAI_API_KEY and/or SERPAPI_KEY to run live checks.",
        )
    brand = get_brand_profile()
    valid = [s for s in chosen if s in SURFACE_RUNNERS]
    raw = await asyncio.gather(
        *[SURFACE_RUNNERS[s](text, brand) for s in valid], return_exceptions=True
    )
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for s_name, item in zip(valid, raw):
        if isinstance(item, Exception):
            errors.append(f"{s_name}: {item}")
        else:
            results.append(item)
    return {"prompt_text": text, "results": results, "errors": errors}


@app.post("/api/gsc/upload", dependencies=[Depends(verify_passcode)])
async def upload_gsc_file(file: Annotated[UploadFile, File(...)]) -> dict[str, Any]:
    raw = await file.read()
    try:
        res = ingest_gsc_upload(raw, file.filename or "upload.csv")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await ensure_gsc_embeddings(max_queries=150)
    return res


@app.post("/api/gsc/sync", dependencies=[Depends(verify_passcode)])
async def trigger_gsc_sync(days: int = 28) -> dict[str, Any]:
    try:
        res = await sync_gsc_api(days=days)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await ensure_gsc_embeddings(max_queries=150)
    return res


@app.get("/api/bridge", dependencies=[Depends(verify_passcode)])
async def bridge_view(search: str | None = None) -> dict[str, Any]:
    return get_keyword_bridge(search=search)


@app.post("/api/keywords/enrich", dependencies=[Depends(verify_passcode)])
async def enrich_keyword(payload: EnrichQueryPayload) -> dict[str, Any]:
    try:
        return await enrich_query_serp_signals(payload.query)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/prompts/synthesize", dependencies=[Depends(verify_passcode)])
async def synthesize_prompts(payload: SynthesizePayload) -> dict[str, Any]:
    return await synthesize_prompts_from_gsc(
        count=payload.count,
        seed_query=payload.seed_query,
        auto_save=payload.auto_save,
    )


@app.get("/api/opportunities", dependencies=[Depends(verify_passcode)])
async def list_opportunities() -> dict[str, Any]:
    return {"opportunities": compute_opportunities()}


@app.post("/api/cron/run", dependencies=[Depends(verify_passcode)])
async def scheduled_cron_run(payload: CronRunPayload | None = None) -> dict[str, Any]:
    """Webhook endpoint for GitHub Actions / Railway Cron to sync GSC and run all tracked prompts."""
    opts = payload or CronRunPayload()
    s = get_settings()
    brand = get_brand_profile()

    gsc_result: dict[str, Any] | None = None
    if opts.sync_gsc and s.get_google_service_account_info() and brand.get("gsc_site_url"):
        try:
            gsc_result = await sync_gsc_api(days=opts.gsc_days)
        except Exception as exc:
            gsc_result = {"error": str(exc)}

    scan_result = await _execute_prompt_batch(None, opts.surfaces)
    return {"gsc_sync": gsc_result, "prompt_scan": scan_result}


# Serve compiled React SPA in production/Docker so 1 cloud container hosts both UI + API (zero CORS setup)
_static_dir = _find_static_dist()
if _static_dir is not None:
    _assets_dir = _static_dir / "assets"
    if _assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> FileResponse:
        candidate = (_static_dir / full_path).resolve()
        if full_path and candidate.is_file() and str(candidate).startswith(str(_static_dir.resolve())):
            return FileResponse(str(candidate))
        return FileResponse(str(_static_dir / "index.html"))
