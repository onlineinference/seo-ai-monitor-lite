from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from app import gsc as gsc_mod
from app import main as main_mod
from app.bridge import _load_embedding_vectors, match_text_to_gsc
from app.config import Settings, get_settings, redact_secrets
from app.db import get_conn, save_brand_profile
from app.main import app, lifespan
from app.scorer import canonicalize_url, score_surface_response
from app.surfaces import resolve_google_redirect_url


def test_secret_redaction_strips_query_keys_and_configured_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "serpapi_key", "serp_SUPER_SECRET_999")
    monkeypatch.setattr(s, "openai_api_key", "sk-proj-TOPSECRET123")
    raw_err = (
        "Client error '401 Unauthorized' for url "
        "'https://serpapi.com/search.json?engine=google&q=seo&api_key=serp_SUPER_SECRET_999' "
        "and Bearer sk-proj-TOPSECRET123"
    )
    cleaned = redact_secrets(raw_err)
    assert "serp_SUPER_SECRET_999" not in cleaned
    assert "sk-proj-TOPSECRET123" not in cleaned
    assert "[REDACTED]" in cleaned


def test_scorer_distinguishes_explicit_list_rank_vs_mention_order() -> None:
    brand = {
        "name": "Acme SEO Cloud",
        "domain": "acme-seo.io",
        "aliases": ["Acme SEO"],
        "competitors": [{"name": "Screaming Frog", "domain": "screamingfrog.co.uk"}],
    }
    # Numbered list -> explicit_list_rank = 2, rank_display = 'List #2'
    res_list = score_surface_response(
        raw_markdown="1. Screaming Frog - desktop crawler.\n2. Acme SEO - cloud crawler.",
        citations=[
            {"url": "https://www.acme-seo.io/guides/audit?utm_source=openai", "title": "Acme Guide"},
            {"url": "https://www.reddit.com/r/TechSEO/comments/xyz", "title": "Reddit Thread"},
        ],
        organic_top10=[
            {"position": 1, "link": "https://www.screamingfrog.co.uk/seo-spider/"},
            {"position": 4, "link": "https://acme-seo.io/guides/audit"},
        ],
        brand=brand,
    )
    assert res_list["brand_mentioned"] is True
    assert res_list["explicit_list_rank"] == 2
    assert res_list["rank_display"] == "List #2"
    assert res_list["brand_cited"] is True
    assert res_list["brand_organic_position"] == 4

    # Prose mention with 0 competitors -> NO fake '#1' rank_display!
    res_prose = score_surface_response(
        raw_markdown="Acme SEO recommends checking canonical tags regularly.",
        citations=[],
        organic_top10=[],
        brand=brand,
    )
    assert res_prose["brand_mentioned"] is True
    assert res_prose["explicit_list_rank"] is None
    assert res_prose["rank_display"] is None
    assert res_prose["brand_cited"] is False


def test_railway_volume_and_fail_closed_cloud_detection() -> None:
    s_vol = Settings(railway_volume_mount_path="/data", railway_environment="production")
    assert s_vol.using_persistent_volume is True
    assert str(s_vol.resolved_sqlite_path()) == "/data/monitor.db"
    assert s_vol.is_cloud_environment is True
    assert s_vol.cloud_missing_password is True

    s_secured = Settings(railway_environment="production", app_password="strong-pass")
    assert s_secured.cloud_missing_password is False


@pytest.mark.asyncio
async def test_embedding_table_vectors_drive_semantic_matching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "emb.db"))

    async with lifespan(app):
        # Store two unit-close vectors for phrases with ZERO token overlap
        v1 = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        v2 = np.array([0.96, 0.28, 0.0, 0.0], dtype=np.float32)
        with get_conn() as conn:
            conn.executemany(
                "INSERT INTO text_embeddings (normalized_text, vector_blob) VALUES (?, ?)",
                [
                    ("crawl budget wastage", v1.tobytes()),
                    ("bot hit efficiency", v2.tobytes()),
                ],
            )

        vec_map = _load_embedding_vectors()
        gsc_queries = [
            {
                "query": "crawl budget wastage",
                "normalized_query": "crawl budget wastage",
                "clicks": 40,
                "impressions": 900,
                "avg_position": 4.2,
            }
        ]
        matched = match_text_to_gsc("bot hit efficiency", gsc_queries, vec_map)
        assert matched is not None
        assert matched["match_method"] == "embedding"
        assert matched["similarity"] >= 0.95


@pytest.mark.asyncio
async def test_gsc_api_startrow_pagination_and_bridge_attribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "gsc_api.db"))
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(gsc_mod, "GSC_PAGE_SIZE", 2)

    async def fake_token() -> str:
        return "ya29.fake-token"

    monkeypatch.setattr(gsc_mod, "get_gsc_bearer_token", fake_token)

    page_payloads = [
        [
            {"keys": ["2026-11-01", "seo audit tool", "https://example.com/guide"], "clicks": 30, "impressions": 600, "ctr": 0.05, "position": 3.0},
            {"keys": ["2026-11-18", "seo audit tool", "https://example.com/guide"], "clicks": 20, "impressions": 400, "ctr": 0.05, "position": 5.0},
        ],
        [
            {"keys": ["2026-11-18", "brand home", "https://example.com/"], "clicks": 40, "impressions": 400, "ctr": 0.1, "position": 1.2},
        ],
    ]
    # The same two days as Search Console reports them for the property (no page dimension).
    # A search that showed two of the site's URLs is one impression here but one per URL in
    # the page-level rows above, so these totals are lower: 800 impressions against 1,000.
    query_payloads = [
        [
            {"keys": ["2026-11-01", "seo audit tool"], "clicks": 30, "impressions": 600, "ctr": 0.05, "position": 3.0},
            {"keys": ["2026-11-18", "seo audit tool"], "clicks": 20, "impressions": 200, "ctr": 0.1, "position": 5.0},
        ],
        [
            {"keys": ["2026-11-18", "brand home"], "clicks": 40, "impressions": 400, "ctr": 0.1, "position": 1.2},
        ],
    ]
    seen_requests: list[tuple[int, int]] = []  # (number of dimensions, startRow)
    real_async_client = httpx.AsyncClient

    def handler(req: httpx.Request) -> httpx.Response:
        import json as _json

        body = _json.loads(req.content.decode())
        dims = body["dimensions"]
        sr = int(body["startRow"])
        seen_requests.append((len(dims), sr))
        payloads = page_payloads if "page" in dims else query_payloads
        return httpx.Response(200, json={"rows": payloads[0 if sr == 0 else 1]})

    monkeypatch.setattr(
        gsc_mod.httpx,
        "AsyncClient",
        lambda **kw: real_async_client(**{"transport": httpx.MockTransport(handler), **kw}),
    )

    async with lifespan(app):
        save_brand_profile({"name": "Example", "domain": "example.com", "gsc_site_url": "sc-domain:example.com"})
        res = await gsc_mod.sync_gsc_api(days=28, max_rows=10)
        # Page-level rows first, then the property-level query rows, each paged by startRow
        assert seen_requests == [(3, 0), (3, 2), (2, 0), (2, 2)]
        assert (res["pages_fetched"], res["query_pages_fetched"]) == (2, 2)
        assert (res["rows_ingested"], res["query_rows_ingested"]) == (3, 3)
        assert res["data_mode"] == "time_series"

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bridge = (await client.get("/api/bridge")).json()
            assert bridge["data_mode"] == "time_series"
            audit_q = next(q for q in bridge["queries"] if q["query"] == "seo audit tool")
            # Query totals are the property-level ones, not the by-page rows added up
            assert bridge["query_metrics_source"] == "property"
            assert audit_q["impressions"] == 800
            assert audit_q["gsc_pages"][0]["impressions"] == 1000
            assert audit_q["top_page"] == "https://example.com/guide"
            # Impression-weighted position: (3.0*600 + 5.0*200) / 800 = 3.5 (NOT unweighted 4.0)
            assert audit_q["avg_position"] == 3.5
            # 18 days of data: the last 9 days are compared with the 9 before them
            assert bridge["comparison_window"] == {
                "start": "2026-11-01",
                "prev_end": "2026-11-09",
                "curr_start": "2026-11-10",
                "end": "2026-11-18",
                "days_per_period": 9,
            }
            assert (audit_q["prev_impressions"], audit_q["curr_impressions"]) == (600, 200)

            # A sync that fits under the row limit is reported as complete, and stays reported
            assert res["truncated"] is False
            assert (await client.get("/api/status")).json()["last_gsc_sync"]["truncated"] is False

            # Hitting the row limit means rows were left behind; the status keeps saying so
            capped = await gsc_mod.sync_gsc_api(days=28, max_rows=2)
            assert (capped["rows_ingested"], capped["truncated"], capped["row_limit"]) == (2, True, 2)
            last_sync = (await client.get("/api/status")).json()["last_gsc_sync"]
            assert (last_sync["truncated"], last_sync["row_limit"]) == (True, 2)


@pytest.mark.asyncio
async def test_cloud_fail_closed_unicode_passcode_and_rate_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "cloud_auth.db"))
    main_mod._auth_failures_by_ip.clear()

    # 1. Cloud env WITHOUT APP_PASSWORD fails closed with 503
    monkeypatch.setattr(settings, "railway_environment", "production")
    monkeypatch.setattr(settings, "app_password", "")

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/health")).status_code == 200
            chk_mis = (await client.get("/api/auth/check")).json()
            assert chk_mis["cloud_misconfigured"] is True
            assert (await client.get("/api/status")).status_code == 503

            # 2. Cloud env WITH APP_PASSWORD handles non-ASCII (>127 Latin-1 header + full Unicode) cleanly + throttles brute force
            assert main_mod._safe_passcode_match("密码🚀", "vibe-secret-123") is False
            monkeypatch.setattr(settings, "app_password", "café-secret-123")
            non_ascii = await client.get(
                "/api/auth/check",
                headers={"X-App-Password": "café-wrong".encode("latin-1")},
            )
            assert non_ascii.status_code == 200
            assert non_ascii.json()["authenticated"] is False

            for _ in range(main_mod.AUTH_MAX_FAILURES_PER_MINUTE):
                await client.get("/api/status", headers={"X-App-Password": "wrong"})

            throttled = await client.get(
                "/api/status",
                headers={"X-App-Password": "café-secret-123".encode("latin-1")},
            )
            assert throttled.status_code == 429
            main_mod._auth_failures_by_ip.clear()

            ok = await client.get(
                "/api/status",
                headers={"X-App-Password": "café-secret-123".encode("latin-1")},
            )
            assert ok.status_code == 200


@pytest.mark.asyncio
async def test_async_202_cron_job_and_seed_query_aio_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "jobs.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "serpapi_key", "fake-serp")
    monkeypatch.setattr(settings, "openai_api_key", "")

    captured_queries: list[str] = []

    async def fake_aio(prompt_text: str, brand: dict, *, seed_query: str = "") -> dict:
        used = seed_query or prompt_text
        captured_queries.append(used)
        return {
            "surface": "ai_overview",
            "model_version": "serpapi-google-aio",
            "queried_text": used,
            "raw_markdown": "Sample AIO",
            "has_surface_answer": True,
            "brand_mentioned": False,
            "brand_rank": None,
            "explicit_list_rank": None,
            "mention_order": None,
            "competitor_mention_count": 0,
            "rank_display": None,
            "brand_cited": False,
            "brand_organic_position": 3,
            "citations": [],
            "fanout_queries": [],
            "organic_top10": [],
            "paa_questions": [],
            "serp_features": ["ai_overview"],
            "latency_ms": 10,
        }

    monkeypatch.setitem(main_mod.SURFACE_RUNNERS, "ai_overview", fake_aio)

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/api/prompts",
                json={
                    "prompt_text": "What is the most reliable enterprise crawler for huge JS sites?",
                    "intent_type": "best_for",
                    "seed_query": "enterprise seo crawler",
                },
            )
            resp = await client.post("/api/cron/run", json={"sync_gsc": False, "surfaces": ["ai_overview"]})
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]

            for _ in range(20):
                st = (await client.get(f"/api/jobs/{job_id}")).json()
                if st["status"] == "completed":
                    break
                await asyncio.sleep(0.05)

            assert st["status"] == "completed"
            assert captured_queries == ["enterprise seo crawler"]


@pytest.mark.asyncio
async def test_google_goto_redirect_unwrap() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.startswith("/goto"):
            return httpx.Response(302, headers={"Location": "https://acme-seo.io/blog/aio"})
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        out = await resolve_google_redirect_url(client, "https://www.google.com/goto?url=abc")
        assert out == "https://acme-seo.io/blog/aio"


@pytest.mark.asyncio
async def test_end_to_end_demo_weighted_position_and_cannibalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "demo.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "serpapi_key", "")

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            demo = await client.post("/api/demo/load")
            assert demo.status_code == 200

            opps = (await client.get("/api/opportunities")).json()["opportunities"]
            opp_types = {o["type"] for o in opps}
            # 'how to track ai overviews in search console' has confirmed AIO -> aio_ctr_cannibalization
            assert "aio_ctr_cannibalization" in opp_types
            # 'programmatic seo internal linking' has CTR drop at stable pos but unverified SERP -> suspected_zero_click_drop
            assert "suspected_zero_click_drop" in opp_types
            assert "striking_distance_fanout" in opp_types
            assert canonicalize_url("http://www.Example.com/test/?utm_medium=cpc") == "https://example.com/test"


@pytest.mark.asyncio
async def test_demo_load_refuses_to_overwrite_an_existing_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "demo_guard.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "serpapi_key", "")

    def _prompt_texts() -> list[str]:
        with get_conn() as conn:
            return [str(r["prompt_text"]) for r in conn.execute("SELECT prompt_text FROM prompts")]

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            with get_conn() as conn:
                conn.execute("INSERT INTO prompts (prompt_text) VALUES ('my real tracked prompt')")

            blocked = await client.post("/api/demo/load")
            assert blocked.status_code == 409
            assert "1 prompts" in blocked.json()["detail"]
            assert _prompt_texts() == ["my real tracked prompt"]

            replaced = await client.post("/api/demo/load?replace_existing=true")
            assert replaced.status_code == 200
            assert "my real tracked prompt" not in _prompt_texts()


@pytest.mark.asyncio
async def test_mcp_streamable_http_auth_and_tool_calls_without_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "mcp.db"))
    monkeypatch.setattr(settings, "railway_environment", "production")
    monkeypatch.setattr(settings, "app_password", "mcp-secret-token")
    main_mod._auth_failures_by_ip.clear()

    mcp_headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": "Bearer mcp-secret-token",
    }

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://app.example.com", follow_redirects=False
        ) as client:
            # 1. Missing token rejected with 401 (no 307 redirect)
            unauth = await client.post(
                "/mcp",
                headers={"Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            )
            assert unauth.status_code == 401

            # 2. Seed demo data and list MCP tools directly on /mcp (200 OK, zero redirect)
            await client.post("/api/demo/load", headers={"Authorization": "Bearer mcp-secret-token"})
            tools_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            assert tools_resp.status_code == 200
            tool_names = {t["name"] for t in tools_resp.json()["result"]["tools"]}
            assert "sync_search_console" in tool_names
            assert "get_search_console_bridge" in tool_names
            assert "get_seo_ai_opportunities" in tool_names

            # 3. Call get_search_console_bridge over MCP JSON-RPC
            call_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "get_search_console_bridge", "arguments": {"limit": 5}},
                },
            )
            assert call_resp.status_code == 200
            assert call_resp.json()["result"]["isError"] is False
            assert "technical seo audit checklist" in str(call_resp.json()["result"])


@pytest.mark.asyncio
async def test_bulk_prompt_import_multiline_and_csv_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "bulk.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "")

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Multi-line paste with pipe seed_query + duplicate line
            r1 = await client.post(
                "/api/prompts/bulk",
                json={
                    "raw_text": (
                        "Who are the best vacation rental companies in OBX? | outer banks vacation rentals\n"
                        "Who are the best vacation rental companies in OBX? | outer banks vacation rentals\n"
                        "Compare Carolina Designs vs Twiddy for family beach houses\n"
                    )
                },
            )
            assert r1.status_code == 200
            assert r1.json()["unique_processed"] == 2
            assert r1.json()["newly_added"] == 2

            # 2. CSV format with prompt,seed_query,intent_type columns
            r2 = await client.post(
                "/api/prompts/bulk",
                json={
                    "raw_text": (
                        "prompt,seed_query,intent_type\n"
                        "\"How far in advance should we book a 10-bedroom OBX house?\",obx 10 bedroom rental,implementation\n"
                    )
                },
            )
            assert r2.status_code == 200
            assert r2.json()["total_prompts"] == 3


@pytest.mark.asyncio
async def test_bridge_query_prompt_fanout_and_page_aggregation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "bridge_agg.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "")

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            demo = await client.post("/api/demo/load")
            assert demo.status_code == 200

            bridge = (await client.get("/api/bridge?only_connected=true")).json()
            assert bridge["connected_query_count"] >= 2
            assert len(bridge["queries"]) == bridge["connected_query_count"]

            # Verify query drilldown has rich mapped_prompts & fanout_details objects
            by_q = {q["query"]: q for q in bridge["queries"]}
            audit_q = by_q["technical seo audit checklist"]
            assert len(audit_q["mapped_prompts"]) >= 1
            assert "prompt_text" in audit_q["mapped_prompts"][0]
            assert "surfaces" in audit_q["mapped_prompts"][0]
            assert len(audit_q["fanout_details"]) >= 1
            assert "fanout_query" in audit_q["fanout_details"][0]
            assert "prompt_text" in audit_q["fanout_details"][0]
            assert len(audit_q["gsc_pages"]) >= 1

            # Verify page-level rollup aggregates GSC queries + prompts appearing on each URL
            assert bridge["prompt_related_page_count"] >= 2
            rel_pages = {p["canonical_url"]: p for p in bridge["prompt_related_pages"]}
            audit_page = rel_pages["https://acme-seo.io/guides/technical-seo-audit"]
            assert audit_page["is_prompt_related"] is True
            assert audit_page["related_prompt_count"] >= 1
            assert any(
                rq["query"] == "technical seo audit checklist"
                for rq in audit_page["related_gsc_queries"]
            )
            assert len(audit_page["related_prompts"]) >= 1


@pytest.mark.asyncio
async def test_weave_human_feedback_wrong_intent_suppression_calibration_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.weave_ops as weave_ops
    from app.scorer import classify_domain_category

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "weave_loop.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "wandb_api_key", "")

    purged_ids: list[str] = []

    class _FakeFeedback:
        def purge(self, fid: str) -> None:
            purged_ids.append(fid)

    class _FakeCall:
        feedback = _FakeFeedback()

    class _FakeWeaveClient:
        def get_call(self, _cid: str) -> _FakeCall:
            return _FakeCall()

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post("/api/demo/load")

            # 1. Surface human grade + domain category override
            prompts = (await client.get("/api/prompts")).json()["prompts"]
            first_pid = prompts[0]["id"]
            detail = (await client.get(f"/api/prompts/{first_pid}")).json()
            chatgpt_run = detail["surfaces"]["chatgpt"]

            fb_res = await client.post(
                "/api/weave/feedback",
                json={
                    "target_type": "surface_run",
                    "prompt_run_id": chatgpt_run["id"],
                    "mention_rank_ok": True,
                    "citation_bucket_ok": False,
                    "human_framing": "negative_caveat",
                    "domain_override_domain": "mystery-rival.io",
                    "domain_override_category": "competitor",
                    "note": "Warned about pricing enterprise lock-in",
                },
            )
            assert fb_res.status_code == 200
            ann_id = fb_res.json()["id"]

            # Domain override immediately active in scorer!
            assert classify_domain_category("mystery-rival.io", "acme-seo.io", []) == "competitor"

            # Effective framing immediately reflected on prompt detail
            updated_detail = (await client.get(f"/api/prompts/{first_pid}")).json()
            assert updated_detail["surfaces"]["chatgpt"]["framing"] == "negative_caveat"
            assert updated_detail["surfaces"]["chatgpt"]["human_verified"] is True

            # 2. Bridge match human grade: wrong_intent immediately suppresses noisy match!
            bridge_before = (await client.get("/api/bridge?only_connected=true")).json()
            audit_q = next(q for q in bridge_before["queries"] if q["query"] == "technical seo audit checklist")
            fanout_txt = audit_q["fanout_details"][0]["fanout_query"]

            bad_bridge = await client.post(
                "/api/weave/feedback",
                json={
                    "target_type": "bridge_match",
                    "source_text": fanout_txt,
                    "source_kind": "fanout",
                    "matched_gsc_query": "technical seo audit checklist",
                    "match_method": "token",
                    "similarity": 0.52,
                    "bridge_verdict": "wrong_intent",
                    "note": "Noisy lexical overlap",
                },
            )
            assert bad_bridge.status_code == 200
            bad_bridge_id = bad_bridge.json()["id"]

            bridge_after = (await client.get("/api/bridge?only_connected=true")).json()
            audit_after = next(
                (q for q in bridge_after["queries"] if q["query"] == "technical seo audit checklist"),
                None,
            )
            if audit_after:
                assert all(fd["fanout_query"] != fanout_txt for fd in audit_after["fanout_details"])

            # Add one positive bridge match so calibration sweeps thresholds across pos + neg examples
            await client.post(
                "/api/weave/feedback",
                json={
                    "target_type": "bridge_match",
                    "source_text": "technical seo audit checklist",
                    "source_kind": "prompt",
                    "matched_gsc_query": "technical seo audit checklist",
                    "match_method": "exact",
                    "similarity": 1.0,
                    "bridge_verdict": "same_intent",
                },
            )

            # 3. One framing grade and two bridge grades are too few to learn from. The grades
            #    themselves are already live (above); calibration changes no setting and so
            #    creates no version.
            cal = await client.post("/api/weave/calibrate", json={"force_promote": False})
            assert cal.status_code == 200
            cal_json = cal.json()
            assert cal_json["no_change"] is True
            assert cal_json["new_version_id"] is None
            assert cal_json["promoted"] is False
            cal_summary = cal_json["eval_summary"]
            assert cal_summary["gate_outcome"] == "no_change"
            assert cal_summary["framing_outcome"] == "too_few_grades"
            assert "6" in cal_summary["framing_learning_skipped_reason"]
            assert cal_summary["rated_surface_count"] == 1
            assert cal_summary["bridge_f1_after"] >= cal_summary["bridge_f1_before"]

            state_after_cal = (await client.get("/api/weave/state")).json()
            assert [v["version_id"] for v in state_after_cal["versions"]] == [0]
            assert state_after_cal["active_calibration"]["framing_few_shots"] == []

            # 4. Activating the Factory Baseline v0 is always possible
            rb = await client.post("/api/weave/rollback/0")
            assert rb.status_code == 200
            assert rb.json()["version_id"] == 0
            state_v0 = (await client.get("/api/weave/state")).json()
            assert state_v0["active_calibration"]["version_id"] == 0

            # 5. Undo individual human grades (verifying Weave feedback purge hook when call_id exists)
            from app.db import get_conn
            with get_conn() as conn:
                conn.execute(
                    "UPDATE human_annotations SET weave_call_id = 'call-123', weave_feedback_ids_json = '[\"fb-abc\"]' WHERE id = ?",
                    (ann_id,),
                )
            monkeypatch.setattr(weave_ops, "ensure_weave_ready", lambda: _FakeWeaveClient())

            undo_surf = await client.delete(f"/api/weave/feedback/{ann_id}")
            assert undo_surf.status_code == 200
            assert "fb-abc" in purged_ids

            undo_bridge = await client.delete(f"/api/weave/feedback/{bad_bridge_id}")
            assert undo_bridge.status_code == 200
            bridge_restored = (await client.get("/api/bridge?only_connected=true")).json()
            audit_restored = next(q for q in bridge_restored["queries"] if q["query"] == "technical seo audit checklist")
            assert any(fd["fanout_query"] == fanout_txt for fd in audit_restored["fanout_details"])


@pytest.mark.asyncio
async def test_calibration_scores_real_matcher_on_holdout_and_never_edits_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from app.bridge import build_bridge_matcher, predict_bridge_link
    from app.scorer import classify_domain_category

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "holdout.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "wandb_api_key", "")

    # Six pairs a human will call same_intent (token score 0.86) and six they will call
    # wrong_intent (token score 0.67): the factory token threshold of 0.48 links all twelve,
    # and only 0.68 separates them. Each pair has its own vocabulary so nothing cross-matches.
    same_pairs = [(f"sa{i} sb{i} sc{i} sd{i}", f"sa{i} sb{i} sc{i}") for i in range(6)]
    wrong_pairs = [(f"wa{i} wb{i} wc{i} wd{i} we{i}", f"wa{i} wb{i}") for i in range(6)]

    def _version_row(version_id: int) -> dict[str, object]:
        with get_conn() as conn:
            row = dict(
                conn.execute(
                    "SELECT * FROM calibration_versions WHERE version_id = ?", (version_id,)
                ).fetchone()
            )
        row.pop("is_active")  # the only column allowed to change after creation
        return row

    def _stored_citation_category() -> str:
        with get_conn() as conn:
            row = conn.execute("SELECT citations_json FROM prompt_runs").fetchone()
        return str(json.loads(row["citations_json"])[0].get("category"))

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            with get_conn() as conn:
                conn.executemany(
                    """
                    INSERT INTO gsc_rows (date, query, normalized_query, page_url, canonical_url, impressions, position)
                    VALUES ('2026-11-01', ?, ?, 'https://example.com/p', 'https://example.com/p', 100, 3.0)
                    """,
                    [(q, q) for _, q in same_pairs + wrong_pairs],
                )
                conn.execute("INSERT INTO prompts (prompt_text) VALUES ('best widget makers')")
                conn.execute(
                    """
                    INSERT INTO prompt_runs (prompt_id, surface, raw_markdown, brand_mentioned, framing, citations_json)
                    VALUES (1, 'chatgpt', 'My Brand makes widgets. Compare at rival-widgets.io.', 1, 'neutral_mention', ?)
                    """,
                    (json.dumps([{"url": "https://rival-widgets.io/compare", "title": "Rival"}]),),
                )
                run_id = int(conn.execute("SELECT id FROM prompt_runs").fetchone()["id"])
            v0_at_start = _version_row(0)

            async def _grade(pair: tuple[str, str], verdict: str) -> None:
                res = await client.post(
                    "/api/weave/feedback",
                    json={
                        "target_type": "bridge_match",
                        "source_text": pair[0],
                        "source_kind": "fanout",
                        "matched_gsc_query": pair[1],
                        "match_method": "token",
                        "bridge_verdict": verdict,
                    },
                )
                assert res.status_code == 200

            # 1. Pinning the canary set and saving a domain correction leave the version row alone
            state = (await client.get("/api/weave/state")).json()
            assert state["canary_prompt_ids"] == [1]
            surf = await client.post(
                "/api/weave/feedback",
                json={
                    "target_type": "surface_run",
                    "prompt_run_id": run_id,
                    "human_framing": "viable_alternative",
                    "domain_override_domain": "rival-widgets.io",
                    "domain_override_category": "competitor",
                },
            )
            assert surf.status_code == 200
            surf_ann_id = surf.json()["id"]
            assert _version_row(0) == v0_at_start
            assert (await client.get("/api/weave/state")).json()["domain_overrides"] == {
                "rival-widgets.io": "competitor"
            }
            assert classify_domain_category("rival-widgets.io", "example.com", set()) == "competitor"
            assert _stored_citation_category() == "competitor"

            # 2. Two bridge grades are too few to move a site-wide threshold
            await _grade(same_pairs[0], "same_intent")
            await _grade(wrong_pairs[0], "wrong_intent")
            first = (await client.post("/api/weave/calibrate", json={})).json()
            assert first["no_change"] is True and first["new_version_id"] is None
            assert "12" in first["eval_summary"]["bridge_sweep_skipped_reason"]
            assert first["eval_summary"]["bridge_thresholds_after"] == [0.78, 0.48, 0.70]
            # One graded answer is too few to learn judge examples from
            assert first["eval_summary"]["framing_outcome"] == "too_few_grades"
            assert first["active_calibration"]["min_token_score"] == 0.48
            assert [v["version_id"] for v in (await client.get("/api/weave/state")).json()["versions"]] == [0]

            # A blocked pair is hidden in the app, but calibration still scores the matcher's own decision
            matcher = build_bridge_matcher()
            assert matcher.match(wrong_pairs[0][0]) is None
            own_decision = predict_bridge_link(
                matcher,
                *wrong_pairs[0],
                min_embedding_score=0.78,
                min_token_score=0.48,
                embedding_veto_floor=0.70,
            )
            assert own_decision["accepted"] is True

            # 3. With 6 + 6 grades, thresholds are tuned on half and scored on the other half
            for pair in same_pairs[1:]:
                await _grade(pair, "same_intent")
            for pair in wrong_pairs[1:]:
                await _grade(pair, "wrong_intent")
            second = (await client.post("/api/weave/calibrate", json={})).json()
            summary = second["eval_summary"]
            assert second["new_version_id"] == 1 and second["promoted"] is True
            assert summary["gate_outcome"] == "promoted"
            assert summary["bridge_thresholds_adopted"] is True
            assert summary["framing_few_shots_adopted"] is False
            assert summary["bridge_sweep_skipped_reason"] == ""
            assert (summary["bridge_tuning_count"], summary["bridge_holdout_count"]) == (6, 6)
            # Only the token threshold had a reason to move; the other two stay where they were
            assert summary["bridge_thresholds_after"] == [0.78, 0.68, 0.70]
            assert summary["bridge_f1_before"] == pytest.approx(0.6667, abs=1e-3)
            assert summary["bridge_f1_after"] == 1.0
            # The framing few-shots did not change, so no canary re-judging
            assert summary["canary_judge_changed"] is False
            v1_at_creation = _version_row(1)

            # Running it again with no new grades proposes nothing and creates nothing
            again = (await client.post("/api/weave/calibrate", json={})).json()
            assert again["no_change"] is True and again["new_version_id"] is None
            assert again["active_calibration"]["version_id"] == 1

            # 4. Earlier versions are byte-for-byte what they were when created
            assert _version_row(0) == v0_at_start
            assert _version_row(1) == v1_at_creation

            # 5. Rollback restores the learned settings; human corrections stay until undone
            rolled = (await client.post("/api/weave/rollback/0")).json()
            assert rolled["min_token_score"] == 0.48
            assert _version_row(1) == v1_at_creation
            assert classify_domain_category("rival-widgets.io", "example.com", set()) == "competitor"
            assert build_bridge_matcher().match(wrong_pairs[0][0]) is None

            assert (await client.delete(f"/api/weave/feedback/{surf_ann_id}")).status_code == 200
            assert classify_domain_category("rival-widgets.io", "example.com", set()) == "editorial"
            assert _stored_citation_category() == "editorial"


@pytest.mark.asyncio
async def test_rejudge_framing_fills_unjudged_runs_and_leaves_failures_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    import app.weave_ops as weave_ops

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "rejudge.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "sk-test-not-real")
    monkeypatch.setattr(settings, "wandb_api_key", "")

    judge_calls: list[str] = []

    class _FakeCompletions:
        async def create(self, *, messages: list[dict[str, str]], **_kwargs: object) -> SimpleNamespace:
            answer = messages[1]["content"]
            judge_calls.append(answer)
            if "JUDGE-DOWN" in answer:
                raise RuntimeError("You have no credits remaining")
            # An empty reply must count as a failed judgment, not as a neutral one
            content = "" if "EMPTY-REPLY" in answer else json.dumps(
                {"framing": "viable_alternative", "rationale": "Listed among good options."}
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")]
            )

    class _FakeOpenAI:
        def __init__(self, **_kwargs: object) -> None:
            self.chat = SimpleNamespace(completions=_FakeCompletions())

    monkeypatch.setattr(weave_ops, "AsyncOpenAI", _FakeOpenAI)

    def _framings() -> dict[str, tuple[str, str]]:
        with get_conn() as conn:
            return {
                str(r["queried_text"]): (str(r["framing"]), str(r["framing_rationale"]))
                for r in conn.execute("SELECT queried_text, framing, framing_rationale FROM prompt_runs")
            }

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            with get_conn() as conn:
                conn.execute("INSERT INTO prompts (prompt_text) VALUES ('best widget makers')")
                conn.executemany(
                    """
                    INSERT INTO prompt_runs (prompt_id, surface, queried_text, raw_markdown, brand_mentioned, framing, framing_rationale)
                    VALUES (1, 'chatgpt', ?, ?, ?, ?, ?)
                    """,
                    [
                        ("unjudged", "My Brand is one of several good widget makers.", 1, "not_mentioned", ""),
                        ("judge-fails", "My Brand is fine. JUDGE-DOWN", 1, "not_mentioned", ""),
                        ("empty-reply", "My Brand is fine. EMPTY-REPLY", 1, "not_mentioned", ""),
                        ("already-judged", "My Brand is the top pick.", 1, "recommended_leader", "Named first."),
                        ("not-mentioned", "Other makers are available.", 0, "not_mentioned", ""),
                    ],
                )

            res = await client.post("/api/runs/rejudge-framing")
            assert res.status_code == 200
            body = res.json()
            assert (body["selected"], body["judged"], body["failed"]) == (3, 1, 2)
            assert body["remaining"] == 2
            assert "no credits remaining" in body["first_error"] or "no usable label" in body["first_error"]
            # Three runs, three passes each; judged and unmentioned runs are never sent to the judge
            assert len(judge_calls) == 9

            framings = _framings()
            assert framings["unjudged"] == ("viable_alternative", "Listed among good options.")
            assert framings["judge-fails"] == ("not_mentioned", "")
            assert framings["empty-reply"] == ("not_mentioned", "")
            assert framings["already-judged"] == ("recommended_leader", "Named first.")
            assert framings["not-mentioned"] == ("not_mentioned", "")


@pytest.mark.asyncio
async def test_calibration_judges_with_weave_few_shots_and_rejects_runs_where_the_judge_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from weave.trace.vals import make_trace_obj

    import app.weave_ops as weave_ops

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "judge_cal.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "sk-test-not-real")
    monkeypatch.setattr(settings, "wandb_api_key", "")

    judge_down = {"value": False}
    system_prompts: list[str] = []

    class _FakeCompletions:
        async def create(self, *, messages: list[dict[str, str]], **_kwargs: object) -> SimpleNamespace:
            if judge_down["value"]:
                raise RuntimeError("judge unavailable")
            system_prompts.append(messages[0]["content"])
            content = json.dumps({"framing": "viable_alternative", "rationale": "One of several."})
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")]
            )

    class _FakeOpenAI:
        def __init__(self, **_kwargs: object) -> None:
            self.chat = SimpleNamespace(completions=_FakeCompletions())

    monkeypatch.setattr(weave_ops, "AsyncOpenAI", _FakeOpenAI)

    # Inside a Weave evaluation the model's few-shots are Weave's traced list, which raises
    # on slices. The judge must still be the one that answers, with the examples in its prompt.
    traced_shots = make_trace_obj(
        [{"prompt_text": "p", "answer_excerpt": "a", "wrong_framing": "recommended_leader",
          "human_framing": "viable_alternative", "note": "First of three equals is not a leader."}],
        None, None, None,
    )
    with pytest.raises(TypeError):
        traced_shots[:1]
    failures_before = weave_ops._judge_failure_count
    label, rationale = await weave_ops.classify_brand_framing(
        prompt_text="best widget makers",
        raw_markdown="My Brand is one of several good widget makers.",
        scored={"brand_mentioned": True},
        brand={"name": "My Brand", "domain": "example.com"},
        few_shots=traced_shots,
    )
    assert (label, rationale) == ("viable_alternative", "One of several.")
    assert "First of three equals is not a leader." in system_prompts[-1]
    assert weave_ops._judge_failure_count == failures_before

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            with get_conn() as conn:
                conn.execute("INSERT INTO prompts (prompt_text) VALUES ('best widget makers')")
                # Six answers the stored judge called a leader; a person will call each an alternative
                conn.executemany(
                    """
                    INSERT INTO prompt_runs (prompt_id, surface, raw_markdown, brand_mentioned, framing)
                    VALUES (1, 'chatgpt', ?, 1, 'recommended_leader')
                    """,
                    [(f"My Brand is the top choice for widgets, reason {i}.",) for i in range(6)],
                )
                conn.executemany(
                    """
                    INSERT INTO human_annotations (target_type, target_key, source_text, candidate_query, bridge_verdict)
                    VALUES ('bridge_match', ?, ?, 'widgets', 'related_but_broad')
                    """,
                    [(f"bridge:source {i}::widgets", f"source {i}") for i in range(64)],
                )
            for run_id in range(1, 7):
                graded = await client.post(
                    "/api/weave/feedback",
                    json={"target_type": "surface_run", "prompt_run_id": run_id, "human_framing": "viable_alternative",
                          "note": "Praise without a comparison is not leadership." if run_id == 1 else ""},
                )
                assert graded.status_code == 200

            # The grade count is the number of grades, not the size of the latest page of them
            state = (await client.get("/api/weave/state")).json()
            assert state["annotation_count"] == 70
            assert len(state["annotations"]) == 60
            assert state["judge_settings"]["passes"] == 3

            # A run where the judge fell back to the rule-based labels is not a result
            judge_down["value"] = True
            failed = await client.post("/api/weave/calibrate", json={})
            assert failed.status_code == 400
            assert "no version was created" in failed.json()["detail"]
            assert "judge unavailable" in failed.json()["detail"]
            assert [v["version_id"] for v in (await client.get("/api/weave/state")).json()["versions"]] == [0]

            # With the judge back, the same run completes and the note reaches the judge as a few-shot
            judge_down["value"] = False
            system_prompts.clear()
            done = await client.post("/api/weave/calibrate", json={})
            assert done.status_code == 200
            done_summary = done.json()["eval_summary"]
            assert done_summary["canary_judge_changed"] is True
            assert any("Praise without a comparison is not leadership." in sp for sp in system_prompts)
            # Three of the six graded answers are held out. This judge already agrees with the
            # person on all three, with and without the new examples, so the examples did not
            # measurably help: they are recorded as v1 but not put into use.
            assert done_summary["framing_holdout_count"] == 3
            assert (done_summary["holdout_agreement_before"], done_summary["holdout_agreement_after"]) == (1.0, 1.0)
            assert done_summary["framing_noise"] == 0.0
            assert done_summary["framing_outcome"] == "inconclusive"
            assert done.json()["promoted"] is False and done.json()["regression_blocked"] is True
            after = (await client.get("/api/weave/state")).json()
            assert [v["version_id"] for v in after["versions"]] == [1, 0]
            assert after["active_calibration"]["version_id"] == 0


@pytest.mark.asyncio
async def test_logging_a_stored_run_for_grading_keeps_the_label_on_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.weave_ops as weave_ops
    from app.db import init_db

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "replay.db"))
    monkeypatch.setattr(settings, "wandb_api_key", "")
    init_db()

    judged: list[str] = []

    async def _fake_classify(**kwargs: object) -> tuple[str, str, dict[str, int]]:
        judged.append(str(kwargs["prompt_text"]))
        return "neutral_mention", "A fresh judgment.", {"neutral_mention": 3}

    monkeypatch.setattr(weave_ops, "classify_brand_framing_detail", _fake_classify)
    common = {
        "prompt_text": "best widget makers",
        "surface": "chatgpt",
        "raw_markdown": "My Brand is the top choice for widgets.",
        "citations": [],
        "organic_top10": [],
        "brand": {"name": "My Brand", "domain": "example.com", "aliases": [], "competitors": []},
        "cal": {"version_id": 0, "framing_few_shots": []},
    }

    # A run judged earlier is logged with the label the app shows, without judging again
    replayed = await weave_ops.execute_surface_judgment(
        **common,
        stored_judgment={"framing": "recommended_leader", "framing_rationale": "Called the top choice."},
    )
    assert (replayed["framing"], replayed["framing_rationale"]) == ("recommended_leader", "Called the top choice.")
    assert judged == []

    # A run that was never judged (the column default) still goes to the judge
    unjudged = await weave_ops.execute_surface_judgment(
        **common, stored_judgment={"framing": "not_mentioned", "framing_rationale": ""}
    )
    assert unjudged["framing"] == "neutral_mention"
    assert unjudged["framing_votes"] == {"neutral_mention": 3}
    assert judged == ["best widget makers"]


@pytest.mark.asyncio
async def test_weave_grade_sync_reads_annotations_not_a_page_of_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.weave_ops as weave_ops
    from app.db import init_db

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "sync.db"))
    init_db()
    with get_conn() as conn:
        conn.execute("INSERT INTO prompts (prompt_text) VALUES ('best widget makers')")
        conn.execute(
            """
            INSERT INTO prompt_runs (prompt_id, surface, raw_markdown, brand_mentioned, framing, weave_call_id)
            VALUES (1, 'chatgpt', 'My Brand is fine.', 1, 'recommended_leader', 'call-run')
            """
        )
        conn.execute(
            """
            INSERT INTO bridge_match_traces (source_norm, normalized_query, source_text, matched_query, weave_call_id)
            VALUES ('widget makers near me', 'widget makers', 'widget makers near me', 'widget makers', 'call-bridge')
            """
        )

    def _fb(fid: str, call_id: str, field: str, value: object, created: str) -> SimpleNamespace:
        return SimpleNamespace(
            id=fid,
            weave_ref=f"weave:///entity/project/call/{call_id}",
            feedback_type=f"wandb.annotation.{field}",
            payload={"value": value},
            created_at=created,
        )

    queries: list[dict] = []

    class _FakeClient:
        def get_calls(self, **_kwargs: object) -> list:
            raise AssertionError("the sync must not page through calls")

        def get_feedback(self, query: dict, limit: int) -> list[SimpleNamespace]:
            queries.append(query)
            assert limit >= 10000
            # Returned newest first on purpose: the later annotation of a field must win
            return [
                _fb("f3", "call-run", "human_framing", "neutral_mention", "2026-01-02T00:00:00"),
                _fb("f1", "call-run", "human_framing", "viable_alternative", "2026-01-01T00:00:00"),
                _fb("f2", "call-run", "scorer_note", "Listed, not recommended.", "2026-01-01T00:00:01"),
                _fb("f4", "call-bridge", "bridge_verdict", "wrong_intent", "2026-01-01T00:00:02"),
                _fb("f5", "call-unknown", "human_framing", "negative_caveat", "2026-01-01T00:00:03"),
            ]

    monkeypatch.setattr(weave_ops, "ensure_weave_ready", lambda: _FakeClient())
    assert weave_ops.sync_annotations_from_weave() == {"synced_surface": 1, "synced_bridge": 1}
    # Only human annotation types are requested, so evaluation scorer feedback is never fetched
    assert "wandb.annotation.human_framing" in str(queries[0])

    with get_conn() as conn:
        rows = {r["target_type"]: dict(r) for r in conn.execute("SELECT * FROM human_annotations").fetchall()}
    assert len(rows) == 2
    assert rows["surface_run"]["human_framing"] == "neutral_mention"
    assert rows["surface_run"]["note"] == "Listed, not recommended."
    assert rows["surface_run"]["source"] == "weave_ui"
    assert rows["bridge_match"]["bridge_verdict"] == "wrong_intent"
    assert rows["bridge_match"]["candidate_query"] == "widget makers"

    # A second sync finds the same grades in Weave: nothing is counted or rewritten
    with get_conn() as conn:
        conn.execute("UPDATE human_annotations SET updated_at = '2026-01-05 00:00:00'")
    assert weave_ops.sync_annotations_from_weave() == {"synced_surface": 0, "synced_bridge": 0}
    with get_conn() as conn:
        stamps = {r["updated_at"] for r in conn.execute("SELECT updated_at FROM human_annotations").fetchall()}
    assert stamps == {"2026-01-05 00:00:00"}


@pytest.mark.asyncio
async def test_a_weave_grade_replaces_an_agents_suggestion_instead_of_adopting_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.weave_ops as weave_ops
    from app.db import get_domain_overrides, init_db

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "agent_then_weave.db"))
    init_db()
    with get_conn() as conn:
        conn.execute("INSERT INTO prompts (prompt_text) VALUES ('best widget makers')")
        conn.execute(
            """
            INSERT INTO prompt_runs (prompt_id, surface, raw_markdown, brand_mentioned, framing, weave_call_id)
            VALUES (1, 'chatgpt', 'My Brand is fine.', 1, 'neutral_mention', 'call-run')
            """
        )
        conn.execute(
            """
            INSERT INTO bridge_match_traces (source_norm, normalized_query, source_text, matched_query, weave_call_id)
            VALUES ('widget makers near me', 'widget makers', 'widget makers near me', 'widget makers', 'call-bridge')
            """
        )

    # An agent suggests a framing, a note and a domain correction on the run, and a verdict
    # with a note on the bridge match
    await weave_ops.record_human_feedback(
        {
            "target_type": "surface_run",
            "prompt_run_id": 1,
            "human_framing": "recommended_leader",
            "citation_bucket_ok": False,
            "domain_override": {"rival.com": "competitor"},
            "note": "Agent: this reads as the top pick.",
            "source": "mcp",
        }
    )
    await weave_ops.record_human_feedback(
        {
            "target_type": "bridge_match",
            "source_text": "widget makers near me",
            "candidate_query": "widget makers",
            "bridge_verdict": "wrong_intent",
            "note": "Agent: local intent.",
            "source": "mcp",
        }
    )
    assert get_domain_overrides() == {}

    def _fb(fid: str, call_id: str, field: str, value: object) -> SimpleNamespace:
        return SimpleNamespace(
            id=fid,
            weave_ref=f"weave:///entity/project/call/{call_id}",
            feedback_type=f"wandb.annotation.{field}",
            payload={"value": value},
            created_at="2026-01-01T00:00:00",
        )

    class _FakeClient:
        def get_feedback(self, query: dict, limit: int) -> list[SimpleNamespace]:
            # In the Weave UI the person ticks one box on the run and sets a verdict on the
            # match. They leave the framing, both notes and the citation check alone.
            return [
                _fb("f1", "call-run", "mention_rank_ok", True),
                _fb("f2", "call-bridge", "bridge_verdict", "same_intent"),
            ]

    monkeypatch.setattr(weave_ops, "ensure_weave_ready", lambda: _FakeClient())
    assert weave_ops.sync_annotations_from_weave() == {"synced_surface": 1, "synced_bridge": 1}

    with get_conn() as conn:
        rows = {r["target_type"]: dict(r) for r in conn.execute("SELECT * FROM human_annotations").fetchall()}
    assert len(rows) == 2

    # The stored grade is what the person entered and nothing else: none of what the agent
    # suggested has been carried over under the person's name
    run_grade = rows["surface_run"]
    assert run_grade["source"] == "weave_ui"
    assert run_grade["mention_rank_ok"] == 1
    assert run_grade["human_framing"] is None
    assert run_grade["citation_bucket_ok"] is None
    assert run_grade["note"] == ""
    assert get_domain_overrides() == {}

    match_grade = rows["bridge_match"]
    assert (match_grade["source"], match_grade["bridge_verdict"], match_grade["note"]) == ("weave_ui", "same_intent", "")

    # The run has no human framing, so the judge's label still stands
    surface_by_run, _bridge = weave_ops.load_annotations_lookup()
    assert surface_by_run[1]["human_framing"] is None

    # A person's own earlier grade is still merged into, field by field
    class _SecondClient:
        def get_feedback(self, query: dict, limit: int) -> list[SimpleNamespace]:
            return [
                _fb("f1", "call-run", "mention_rank_ok", True),
                _fb("f3", "call-run", "human_framing", "viable_alternative"),
                _fb("f2", "call-bridge", "bridge_verdict", "same_intent"),
            ]

    monkeypatch.setattr(weave_ops, "ensure_weave_ready", lambda: _SecondClient())
    assert weave_ops.sync_annotations_from_weave() == {"synced_surface": 1, "synced_bridge": 0}
    with get_conn() as conn:
        merged = dict(conn.execute("SELECT * FROM human_annotations WHERE target_key = 'run:1'").fetchone())
    assert (merged["mention_rank_ok"], merged["human_framing"]) == (1, "viable_alternative")


def test_agent_suggestions_are_not_listed_as_human_disagreements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.weave_ops as weave_ops
    from app.db import init_db

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "disagreements.db"))
    init_db()
    with get_conn() as conn:
        conn.execute("INSERT INTO prompts (prompt_text) VALUES ('best widget makers')")
        conn.executemany(
            """
            INSERT INTO prompt_runs (prompt_id, surface, raw_markdown, brand_mentioned, framing)
            VALUES (1, ?, 'My Brand is fine.', 1, 'neutral_mention')
            """,
            [("chatgpt",), ("google_ai_mode",)],
        )
        conn.executemany(
            """
            INSERT INTO human_annotations (target_type, target_key, prompt_run_id, human_framing, note, source)
            VALUES ('surface_run', ?, ?, 'negative_caveat', ?, ?)
            """,
            [("run:1", 1, "A person disagreed.", "app"), ("run:2", 2, "An agent guessed.", "mcp")],
        )

    listed = weave_ops.list_weave_disagreements()
    assert [(d["prompt_run_id"], d["source"]) for d in listed] == [(1, "app")]


def test_purging_a_grade_saved_moments_ago_is_rechecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.weave_ops as weave_ops
    from app.db import init_db

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "purge.db"))
    init_db()
    monkeypatch.setattr(weave_ops, "_PURGE_RECHECK_DELAYS", (0.0, 0.0))

    class _LaggingFeedback:
        """Like Weave: feedback created a moment ago is not visible to the first purge."""

        def __init__(self) -> None:
            self.visible: set[str] = set()
            self.pending = {"fb-new"}
            self.purge_calls: list[str] = []

        def purge(self, fid: str) -> None:
            self.purge_calls.append(fid)
            self.visible.discard(fid)

        def refresh(self) -> list[SimpleNamespace]:
            self.visible |= self.pending
            self.pending = set()
            return [SimpleNamespace(id=fid) for fid in sorted(self.visible)]

    feedback = _LaggingFeedback()
    call = SimpleNamespace(feedback=feedback)

    # Run the background re-check inline so the test does not depend on thread timing
    rechecks: list[list[str]] = []

    class _InlineThread:
        def __init__(self, target: object, args: tuple, daemon: bool) -> None:
            assert daemon is True
            self._target, self._args = target, args

        def start(self) -> None:
            rechecks.append(list(self._args[1]))
            self._target(*self._args)

    monkeypatch.setattr(weave_ops.threading, "Thread", _InlineThread)

    # A grade that has been in Weave for a while: one purge, no re-check
    assert weave_ops._purge_weave_feedback(call, ["fb-old"], recheck=False) == 1
    assert rechecks == []

    # A grade saved moments ago: the first purge misses it, the re-check removes it
    feedback.purge_calls = []
    assert weave_ops._purge_weave_feedback(call, ["fb-new", ""], recheck=True) == 1
    assert rechecks == [["fb-new"]]
    assert feedback.visible == set()
    assert feedback.purge_calls == ["fb-new", "fb-new"]

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO human_annotations (target_type, target_key, updated_at) VALUES ('surface_run', 'run:1', datetime('now'))"
        )
        conn.execute(
            "INSERT INTO human_annotations (target_type, target_key, updated_at) VALUES ('surface_run', 'run:2', datetime('now', '-5 minutes'))"
        )
        fresh, settled = conn.execute("SELECT * FROM human_annotations ORDER BY id").fetchall()
    assert weave_ops._grade_is_fresh(fresh) is True
    assert weave_ops._grade_is_fresh(settled) is False
    assert weave_ops._grade_is_fresh(None) is False


def test_changing_the_weave_project_clears_stored_weave_links_and_keeps_the_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.weave_ops as weave_ops
    from app.db import get_app_state, init_db, set_app_state

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "switch.db"))
    monkeypatch.setattr(settings, "wandb_api_key", "wandb-test-not-real")
    monkeypatch.setattr(settings, "wandb_entity", "acme")
    monkeypatch.setattr(settings, "wandb_run_entity", "")
    monkeypatch.setattr(settings, "wandb_project", "monitor")
    init_db()
    old_url = "https://wandb.ai/acme/monitor/r/call/call-run"
    with get_conn() as conn:
        conn.execute("INSERT INTO prompts (prompt_text) VALUES ('best widget makers')")
        conn.execute(
            """
            INSERT INTO prompt_runs (prompt_id, surface, raw_markdown, brand_mentioned, framing, weave_call_id, weave_trace_url)
            VALUES (1, 'chatgpt', 'My Brand is fine.', 1, 'neutral_mention', 'call-run', ?)
            """,
            (old_url,),
        )
        conn.execute(
            """
            INSERT INTO bridge_match_traces (source_norm, normalized_query, source_text, matched_query, weave_call_id)
            VALUES ('widget makers near me', 'widget makers', 'widget makers near me', 'widget makers', 'call-bridge')
            """
        )
        conn.execute(
            """
            INSERT INTO human_annotations (target_type, target_key, prompt_run_id, human_framing, note,
                                           weave_call_id, weave_feedback_ids_json, updated_at)
            VALUES ('surface_run', 'run:1', 1, 'viable_alternative', 'Kept.', 'call-run', '["fb-1"]', '2026-01-05 00:00:00')
            """
        )
    set_app_state("cohort_dataset_refs", {"abc": "weave:///acme/monitor/object/cohort:1"})
    set_app_state("canary_prompt_ids", [1])

    def _links() -> tuple:
        with get_conn() as conn:
            run = conn.execute("SELECT weave_call_id, weave_trace_url, framing FROM prompt_runs").fetchone()
            grade = conn.execute("SELECT * FROM human_annotations").fetchone()
            traces = conn.execute("SELECT COUNT(*) AS c FROM bridge_match_traces").fetchone()["c"]
        return tuple(run), dict(grade), traces

    # First start on an existing database: the project is read off a stored link and recorded
    assert weave_ops.reconcile_weave_project() is None
    assert get_app_state("weave_project") == "acme/monitor"
    assert _links()[0] == ("call-run", old_url, "neutral_mention")
    assert _links()[2] == 1

    # Without a W&B key nothing is touched, whatever the project name says
    monkeypatch.setattr(settings, "wandb_project", "monitor-article")
    monkeypatch.setattr(settings, "wandb_api_key", "")
    assert weave_ops.reconcile_weave_project() is None
    assert _links()[2] == 1

    # Pointed at a new project: links go, data stays
    monkeypatch.setattr(settings, "wandb_api_key", "wandb-test-not-real")
    summary = weave_ops.reconcile_weave_project()
    assert summary == {
        "from_project": "acme/monitor",
        "to_project": "acme/monitor-article",
        "runs_unlinked": 1,
        "bridge_traces_removed": 1,
        "grades_unlinked": 1,
    }
    run, grade, traces = _links()
    assert run == ("", "", "neutral_mention")
    assert traces == 0
    assert (grade["human_framing"], grade["note"], grade["weave_call_id"]) == ("viable_alternative", "Kept.", "")
    assert grade["weave_feedback_ids_json"] == "[]"
    assert grade["updated_at"] == "2026-01-05 00:00:00"
    assert get_app_state("cohort_dataset_refs") == {}
    assert get_app_state("canary_prompt_ids") == [1]
    assert get_app_state("weave_project") == "acme/monitor-article"
    assert get_app_state("weave_project_switch") == summary

    # The next start changes nothing
    assert weave_ops.reconcile_weave_project() is None

    # A setup without an entity is the same project as its recorded 'entity/project' form
    set_app_state("weave_project", "someone/monitor-article")
    monkeypatch.setattr(settings, "wandb_entity", "")
    assert weave_ops.reconcile_weave_project() is None
    assert get_app_state("weave_project_switch") == summary


def test_gsc_match_index_deterministic_idf_and_impressions_tiebreak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.bridge import _GscMatchIndex
    from app.db import init_db

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "tiebreak.db"))
    init_db()

    gsc_queries = [
        {"query": "outer banks rentals", "normalized_query": "outer banks rentals", "impressions": 7415},
        {"query": "outer banks homes rentals", "normalized_query": "outer banks homes rentals", "impressions": 1200},
        {"query": "outer banks beach rentals", "normalized_query": "outer banks beach rentals", "impressions": 900},
        {"query": "rentals outer banks", "normalized_query": "rentals outer banks", "impressions": 500},
        {"query": "kayaking outer banks", "normalized_query": "kayaking outer banks", "impressions": 5},
        {"query": "outer banks tourism", "normalized_query": "outer banks tourism", "impressions": 1},
    ]
    idx = _GscMatchIndex(gsc_queries, {})

    # 1. Exact 3-token lexical tie where 'kayaking' beats both ubiquitous 'rentals' and AI fan-out 'tourism' modifier
    m_kayak = idx.match("Outer Banks kayaking paddleboarding official tourism launches rentals")
    assert m_kayak is not None
    assert m_kayak["query"] == "kayaking outer banks"

    # 2. Exact word-order tie ('outer banks rentals' vs 'rentals outer banks') falls back to higher GSC impressions (-q_idx)
    m_rental = idx.match("outer banks rentals weekly")
    assert m_rental is not None
    assert m_rental["query"] == "outer banks rentals"


@pytest.mark.asyncio
async def test_embeddings_cover_all_gsc_queries_and_report_failed_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import bridge as bridge_mod
    from app.db import init_db

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "coverage.db"))
    monkeypatch.setattr(settings, "openai_api_key", "sk-test-not-real")
    monkeypatch.setattr(bridge_mod, "_EMBED_LAST_ERROR", "")
    init_db()

    total = 620  # more than the previous 500-query cap, and three batches of 250
    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO gsc_rows (date, query, normalized_query, page_url, canonical_url, impressions)
            VALUES ('2026-11-01', ?, ?, 'https://x.test/', 'https://x.test/', ?)
            """,
            [(f"query {i}", f"query {i}", total - i) for i in range(total)],
        )

    failing_text = ["query 300"]

    class _FakeEmbeddings:
        async def create(self, *, model: str, input: list[str]) -> SimpleNamespace:
            if failing_text and failing_text[0] in input:
                raise RuntimeError("rate limited")
            return SimpleNamespace(
                data=[SimpleNamespace(embedding=[1.0, 0.0, 0.0]) for _ in input]
            )

    class _FakeOpenAI:
        def __init__(self, **_kwargs: object) -> None:
            self.embeddings = _FakeEmbeddings()

    monkeypatch.setattr(bridge_mod, "AsyncOpenAI", _FakeOpenAI)

    # 1. One of three batches fails: the other two are kept and the failure is reported
    stamp_before = bridge_mod._full_bridge_stamp()
    assert await bridge_mod.ensure_semantic_embeddings() == 370
    status = bridge_mod.get_embedding_status()
    assert status["gsc_queries_total"] == total
    assert status["gsc_queries_embedded"] == 370
    assert "250 of 620" in status["last_error"]
    assert "rate limited" in status["last_error"]
    # New vectors change matches, so the cached bridge rollup must be invalidated
    assert bridge_mod._full_bridge_stamp() != stamp_before

    # 2. The next call embeds only what is missing and clears the error
    failing_text.clear()
    assert await bridge_mod.ensure_semantic_embeddings() == 250
    status = bridge_mod.get_embedding_status()
    assert status["gsc_queries_embedded"] == total
    assert status["last_error"] == ""


@pytest.mark.asyncio
async def test_framing_judge_takes_the_majority_of_several_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    import app.weave_ops as weave_ops

    settings = get_settings()
    monkeypatch.setattr(settings, "openai_api_key", "sk-test-not-real")
    monkeypatch.setattr(settings, "judge_passes", 3)
    monkeypatch.setattr(weave_ops, "_judge_accepts_temperature", True)

    replies: list[str] = []
    temperatures: list[object] = []
    reject_temperature = {"value": False}

    class _FakeCompletions:
        async def create(self, **kwargs: object) -> SimpleNamespace:
            temperatures.append(kwargs.get("temperature", "absent"))
            if reject_temperature["value"] and "temperature" in kwargs:
                raise RuntimeError("Unsupported parameter: 'temperature' is not supported with this model.")
            label = replies.pop(0)
            content = json.dumps({"framing": label, "rationale": f"because {label}"})
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")]
            )

    class _FakeOpenAI:
        def __init__(self, **_kwargs: object) -> None:
            self.chat = SimpleNamespace(completions=_FakeCompletions())

    monkeypatch.setattr(weave_ops, "AsyncOpenAI", _FakeOpenAI)

    async def _judge() -> tuple[str, str, dict[str, int]]:
        return await weave_ops.classify_brand_framing_detail(
            prompt_text="best widget makers",
            raw_markdown="My Brand is one of several good widget makers.",
            scored={"brand_mentioned": True},
            brand={"name": "My Brand", "domain": "example.com"},
        )

    # Two of three passes agree: their label wins, with a rationale from a pass that chose it
    replies[:] = ["recommended_leader", "viable_alternative", "viable_alternative"]
    assert await _judge() == (
        "viable_alternative",
        "because viable_alternative",
        {"recommended_leader": 1, "viable_alternative": 2},
    )
    assert temperatures == [0, 0, 0]

    # Three different labels: the earliest pass decides, so the same replies give the same result
    replies[:] = ["neutral_mention", "recommended_leader", "viable_alternative"]
    label, _why, votes = await _judge()
    assert label == "neutral_mention" and len(votes) == 3

    # A judge model that refuses an explicit temperature is run at its default from then on
    reject_temperature["value"] = True
    temperatures.clear()
    replies[:] = ["viable_alternative"] * 3
    label, _why, votes = await _judge()
    assert (label, votes) == ("viable_alternative", {"viable_alternative": 3})
    assert temperatures[0] == 0 and temperatures[-1] == "absent"
    assert weave_ops.get_judge_settings()["temperature"] is None

    # One failed pass does not sink the judgment; all passes failing falls back and is counted
    failures_before = weave_ops._judge_failure_count
    replies[:] = ["viable_alternative", "not-a-label", "viable_alternative"]
    label, _why, votes = await _judge()
    assert (label, votes) == ("viable_alternative", {"viable_alternative": 2})
    assert weave_ops._judge_failure_count == failures_before
    replies[:] = ["not-a-label"] * 3
    label, _why, votes = await _judge()
    assert votes == {} and weave_ops._judge_failure_count == failures_before + 1


def test_framing_gate_only_counts_a_change_bigger_than_the_judges_own_noise() -> None:
    from app.weave_ops import _framing_gate

    # The active judge scored 80% then 50% on the same ten held-out answers with nothing
    # changed. A candidate at 80% is inside that spread, whichever run it is compared with.
    noisy = _framing_gate([0.8, 0.5], 0.8, 10)
    assert (noisy["outcome"], noisy["noise"], noisy["min_gain"]) == ("inconclusive", 0.3, 0.3)

    # A steady judge still has to get at least one more held-out answer right
    assert _framing_gate([1.0, 1.0], 1.0, 3)["outcome"] == "inconclusive"
    assert _framing_gate([0.6667, 0.6667], 1.0, 3)["outcome"] == "improved"
    assert _framing_gate([1.0, 1.0], 0.6667, 3)["outcome"] == "regressed"
    # ... and more than the spread between its own two runs
    assert _framing_gate([0.6667, 0.3333], 1.0, 3)["outcome"] == "improved"
    assert _framing_gate([0.6667, 0.3333], 0.6667, 3)["outcome"] == "inconclusive"


@pytest.mark.asyncio
async def test_agent_grades_are_suggestions_and_a_human_grade_is_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.weave_ops as weave_ops
    from app.scorer import classify_domain_category

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "agent_grades.db"))
    monkeypatch.setattr(settings, "railway_environment", "")
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "wandb_api_key", "")

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post("/api/demo/load")
            first_pid = (await client.get("/api/prompts")).json()["prompts"][0]["id"]

            async def _run() -> dict[str, object]:
                return (await client.get(f"/api/prompts/{first_pid}")).json()["surfaces"]["chatgpt"]

            run = await _run()
            judge_label = str(run["framing"])
            other_label = "negative_caveat" if judge_label != "negative_caveat" else "neutral_mention"

            bridge = (await client.get("/api/bridge?only_connected=true")).json()
            audit_q = next(q for q in bridge["queries"] if q["query"] == "technical seo audit checklist")
            fanout_txt = audit_q["fanout_details"][0]["fanout_query"]

            # 1. What an agent submits over MCP is stored, listed, and changes nothing
            await weave_ops.record_human_feedback(
                {
                    "target_type": "surface_run",
                    "prompt_run_id": run["id"],
                    "human_framing": other_label,
                    "domain_override": {"mystery-rival.io": "competitor"},
                    "source": "mcp",
                }
            )
            await weave_ops.record_human_feedback(
                {
                    "target_type": "bridge_match",
                    "source_text": fanout_txt,
                    "candidate_query": "technical seo audit checklist",
                    "bridge_verdict": "wrong_intent",
                    "source": "mcp",
                }
            )
            after_agent = await _run()
            assert after_agent["framing"] == judge_label and after_agent["human_verified"] is False
            assert classify_domain_category("mystery-rival.io", "acme-seo.io", []) == "editorial"
            still_linked = (await client.get("/api/bridge?only_connected=true")).json()
            audit_still = next(q for q in still_linked["queries"] if q["query"] == "technical seo audit checklist")
            assert any(fd["fanout_query"] == fanout_txt for fd in audit_still["fanout_details"])

            state = (await client.get("/api/weave/state")).json()
            assert (state["annotation_count"], state["agent_suggestion_count"]) == (0, 2)
            assert {a["source"] for a in state["annotations"]} == {"mcp"}
            assert (await client.get("/api/status")).json()["annotation_count"] == 0

            # ... and calibration does not score or learn from it
            cal = (await client.post("/api/weave/calibrate", json={})).json()
            assert cal["no_change"] is True
            assert (cal["eval_summary"]["rated_surface_count"], cal["eval_summary"]["rated_bridge_count"]) == (0, 0)

            # 2. A person grading the same answer replaces the suggestion, and their label is
            #    the framing from then on, whatever the judge said
            graded = await client.post(
                "/api/weave/feedback",
                json={"target_type": "surface_run", "prompt_run_id": run["id"], "human_framing": other_label},
            )
            assert graded.status_code == 200 and graded.json()["source"] == "app"
            after_human = await _run()
            assert after_human["framing"] == other_label
            assert after_human["model_framing"] == judge_label
            assert after_human["human_verified"] is True
            state = (await client.get("/api/weave/state")).json()
            assert (state["annotation_count"], state["agent_suggestion_count"]) == (1, 1)

            # 3. An agent cannot overwrite a grade a person has made
            with pytest.raises(ValueError, match="already graded"):
                await weave_ops.record_human_feedback(
                    {
                        "target_type": "surface_run",
                        "prompt_run_id": run["id"],
                        "human_framing": judge_label,
                        "source": "mcp",
                    }
                )
            assert (await _run())["framing"] == other_label


def test_gsc_totals_cover_a_fixed_window_and_query_totals_come_from_the_property(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import date, timedelta

    from app.bridge import (
        _load_aggregated_gsc_queries,
        get_comparison_window,
        get_query_metrics_source,
    )
    from app.db import init_db

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "window.db"))
    init_db()

    latest = date(2026, 11, 18)

    def _add_days(first_offset: int, last_offset: int) -> None:
        """One row a day, counting back from the latest date: 10 impressions and 1 click a day."""
        days = [(latest - timedelta(days=n)).isoformat() for n in range(first_offset, last_offset + 1)]
        with get_conn() as conn:
            conn.executemany(
                """
                INSERT INTO gsc_rows (date, query, normalized_query, page_url, canonical_url, clicks, impressions, position)
                VALUES (?, 'widgets', 'widgets', 'https://example.com/w', 'https://example.com/w', 1, 10, 2.0)
                """,
                [(d,) for d in days],
            )

    # A first 28-day sync returns 29 dates: the last 14 days against the 14 before, and the
    # oldest day is left out so both periods hold two full weeks
    _add_days(0, 28)
    assert get_comparison_window() == {
        "start": "2026-10-22",
        "prev_end": "2026-11-04",
        "curr_start": "2026-11-05",
        "end": "2026-11-18",
        "days_per_period": 14,
    }
    widgets = _load_aggregated_gsc_queries()[0]
    assert (widgets["impressions"], widgets["prev_impressions"], widgets["curr_impressions"]) == (280, 140, 140)

    # Months of weekly syncs later, the comparison is 28 days against 28 and stops growing.
    # Totals cover those 56 days, not everything ever stored.
    _add_days(29, 109)
    assert get_comparison_window()["days_per_period"] == 28
    assert get_comparison_window()["start"] == "2026-09-24"
    widgets = _load_aggregated_gsc_queries()[0]
    assert (widgets["impressions"], widgets["prev_impressions"], widgets["curr_impressions"]) == (560, 280, 280)

    # Until the property-level pull has been synced, query totals are the by-page rows added up
    assert get_query_metrics_source() == "page_rows"

    def _add_query_days(first_offset: int, last_offset: int) -> None:
        with get_conn() as conn:
            conn.executemany(
                """
                INSERT INTO gsc_query_rows (date, query, normalized_query, clicks, impressions, position)
                VALUES (?, 'widgets', 'widgets', 1, 7, 2.0)
                """,
                [((latest - timedelta(days=n)).isoformat(),) for n in range(first_offset, last_offset + 1)],
            )

    # A short re-sync on top of older by-page rows brings property-level rows for the recent
    # days only. Using them would leave the earlier period with no impressions, so every
    # period-over-period figure would compare against zero: the by-page rows stay in use.
    _add_query_days(0, 13)
    assert get_query_metrics_source() == "page_rows"
    widgets = _load_aggregated_gsc_queries()[0]
    assert (widgets["impressions"], widgets["prev_impressions"], widgets["curr_impressions"]) == (560, 280, 280)

    # Once the property-level rows reach back across the whole window, they take over
    _add_query_days(14, 55)
    assert get_query_metrics_source() == "property"
    widgets = _load_aggregated_gsc_queries()[0]
    assert (widgets["impressions"], widgets["prev_impressions"], widgets["curr_impressions"]) == (392, 196, 196)
    assert widgets["top_page"] == "https://example.com/w"

