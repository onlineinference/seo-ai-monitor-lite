from __future__ import annotations

import asyncio
import hmac
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.bridge import (
    compute_opportunities,
    ensure_semantic_embeddings,
    get_keyword_bridge,
    get_prompt_detail,
    list_prompts_matrix,
    synthesize_prompts_from_gsc,
)
from app.config import get_settings, redact_secrets
from app.db import get_brand_profile, get_conn, init_db, save_brand_profile
from app.demo_seed import load_demo_project
from app.gsc import (
    MAX_UPLOAD_BYTES,
    get_gsc_data_mode,
    ingest_gsc_upload,
    list_gsc_sites,
    sync_gsc_api,
)
from app.surfaces import (
    SURFACE_RUNNERS,
    available_surfaces,
    enrich_query_serp_signals,
    run_and_save_prompt_surfaces,
)

AUTH_MAX_FAILURES_PER_MINUTE = 10
_auth_failures_by_ip: dict[str, deque[float]] = {}

_scan_lock = asyncio.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_current_job_id: str | None = None
_active_tasks: set[asyncio.Task[Any]] = set()


def _find_static_dist() -> Path | None:
    """Finds built Vite SPA assets in Docker (/app/static) or monorepo (../frontend/dist)."""
    repo_root = Path(__file__).resolve().parents[2]
    for path in (Path("/app/static"), repo_root / "frontend" / "dist"):
        if (path / "index.html").is_file():
            return path.resolve()
    return None


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_auth_rate_limit(ip: str) -> None:
    now = time.monotonic()
    bucket = _auth_failures_by_ip.get(ip)
    if not bucket:
        return
    while bucket and (now - bucket[0]) > 60.0:
        bucket.popleft()
    if len(bucket) >= AUTH_MAX_FAILURES_PER_MINUTE:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed passcode attempts. Wait 60 seconds and try again.",
        )


def _record_auth_failure(ip: str) -> None:
    now = time.monotonic()
    bucket = _auth_failures_by_ip.setdefault(ip, deque())
    while bucket and (now - bucket[0]) > 60.0:
        bucket.popleft()
    bucket.append(now)


def _extract_token(x_app_password: str | None, authorization: str | None) -> str:
    if x_app_password:
        return x_app_password.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _safe_passcode_match(provided: str, expected: str) -> bool:
    """UTF-8 byte digest comparison (never raises TypeError on non-ASCII characters)."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


async def verify_passcode(
    request: Request,
    x_app_password: Annotated[str | None, Header()] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    s = get_settings()
    if s.cloud_missing_password:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Cloud deployment detected without APP_PASSWORD. Set APP_PASSWORD in your "
                "service environment variables to unlock this instance and protect your API credits."
            ),
        )
    expected = s.app_password.strip()
    if not expected:
        return

    ip = _client_ip(request)
    _check_auth_rate_limit(ip)

    provided = _extract_token(x_app_password, authorization)
    if not _safe_passcode_match(provided, expected):
        _record_auth_failure(ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Passcode required. Enter APP_PASSWORD to access this cloud instance.",
        )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


app = FastAPI(
    title="SEO + AI Prompt Monitor (Lite)",
    version="0.2.0",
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

    ip = _client_ip(request)
    _check_auth_rate_limit(ip)
    provided = _extract_token(x_app_password, authorization)
    if not provided:
        return {"auth_required": True, "authenticated": False, "cloud_misconfigured": False}

    ok = _safe_passcode_match(provided, expected)
    if not ok:
        _record_auth_failure(ip)
    return {"auth_required": True, "authenticated": ok, "cloud_misconfigured": False}


@app.get("/api/status", dependencies=[Depends(verify_passcode)])
async def api_status() -> dict[str, Any]:
    s = get_settings()
    gsc_configured = s.get_google_service_account_info() is not None
    with get_conn() as conn:
        gsc_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM gsc_rows").fetchone()["cnt"]
        snap_p_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM gsc_page_snapshots").fetchone()["cnt"]
        prompt_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM prompts").fetchone()["cnt"]
    return {
        "openai_configured": bool(s.openai_api_key),
        "serpapi_configured": bool(s.serpapi_key),
        "gsc_api_configured": gsc_configured,
        "available_surfaces": available_surfaces(),
        "openai_model": s.openai_model,
        "gsc_row_count": int(gsc_cnt) + int(snap_p_cnt),
        "gsc_data_mode": get_gsc_data_mode(),
        "prompt_count": int(prompt_cnt),
        "persistent_volume": s.using_persistent_volume,
        "auth_enabled": bool(s.app_password.strip()),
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
async def load_demo() -> dict[str, Any]:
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


@app.post("/api/gsc/upload", dependencies=[Depends(verify_passcode)])
async def upload_gsc_file(file: Annotated[UploadFile, File(...)]) -> dict[str, Any]:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="File exceeds the 25 MB upload limit.",
            )
        chunks.append(chunk)

    try:
        res = ingest_gsc_upload(b"".join(chunks), file.filename or "upload.csv")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(exc)) from exc
    await ensure_semantic_embeddings()
    return res


@app.post("/api/gsc/sync", dependencies=[Depends(verify_passcode)])
async def trigger_gsc_sync(days: int = 28) -> dict[str, Any]:
    try:
        res = await sync_gsc_api(days=days)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(exc)) from exc
    await ensure_semantic_embeddings()
    return res


@app.get("/api/bridge", dependencies=[Depends(verify_passcode)])
async def bridge_view(search: str | None = None) -> dict[str, Any]:
    return get_keyword_bridge(search=search)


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


# Serve compiled React SPA in production/Docker so 1 cloud container hosts both UI + API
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
