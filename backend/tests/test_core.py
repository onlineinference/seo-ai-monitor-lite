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
    seen_start_rows: list[int] = []
    real_async_client = httpx.AsyncClient

    def handler(req: httpx.Request) -> httpx.Response:
        import json as _json

        body = _json.loads(req.content.decode())
        sr = int(body["startRow"])
        seen_start_rows.append(sr)
        idx = 0 if sr == 0 else 1
        return httpx.Response(200, json={"rows": page_payloads[idx]})

    monkeypatch.setattr(
        gsc_mod.httpx,
        "AsyncClient",
        lambda **kw: real_async_client(**{"transport": httpx.MockTransport(handler), **kw}),
    )

    async with lifespan(app):
        save_brand_profile({"name": "Example", "domain": "example.com", "gsc_site_url": "sc-domain:example.com"})
        res = await gsc_mod.sync_gsc_api(days=28, max_rows=10)
        assert seen_start_rows == [0, 2]
        assert res["pages_fetched"] == 2
        assert res["rows_ingested"] == 3
        assert res["data_mode"] == "time_series"

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bridge = (await client.get("/api/bridge")).json()
            assert bridge["data_mode"] == "time_series"
            audit_q = next(q for q in bridge["queries"] if q["query"] == "seo audit tool")
            assert audit_q["impressions"] == 1000
            assert audit_q["top_page"] == "https://example.com/guide"
            # Impression-weighted position: (3.0*600 + 5.0*400) / 1000 = 3.8 (NOT unweighted 4.0)
            assert audit_q["avg_position"] == 3.8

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

            # 3. Run Calibration (v0 -> v1) and verify Before-vs-After improvement & promotion
            cal = await client.post("/api/weave/calibrate", json={"force_promote": False})
            assert cal.status_code == 200
            cal_json = cal.json()
            assert cal_json["new_version_id"] == 1
            assert cal_json["promoted"] is True
            assert (
                cal_json["eval_summary"]["bridge_f1_after"]
                >= cal_json["eval_summary"]["bridge_f1_before"]
            )

            state_v1 = (await client.get("/api/weave/state")).json()
            assert state_v1["active_calibration"]["version_id"] == 1
            assert len(state_v1["active_calibration"]["framing_few_shots"]) >= 1

            # 4. 1-Click Rollback back to Factory Baseline v0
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
            assert first["new_version_id"] == 1
            assert "12" in first["eval_summary"]["bridge_sweep_skipped_reason"]
            assert first["eval_summary"]["bridge_thresholds_after"] == [0.78, 0.48, 0.70]
            assert first["active_calibration"]["min_token_score"] == 0.48
            v1_at_creation = _version_row(1)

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
            assert second["new_version_id"] == 2 and second["promoted"] is True
            assert summary["bridge_sweep_skipped_reason"] == ""
            assert (summary["bridge_tuning_count"], summary["bridge_holdout_count"]) == (6, 6)
            # Only the token threshold had a reason to move; the other two stay where they were
            assert summary["bridge_thresholds_after"] == [0.78, 0.68, 0.70]
            assert summary["bridge_f1_before"] == pytest.approx(0.6667, abs=1e-3)
            assert summary["bridge_f1_after"] == 1.0
            # The framing few-shots did not change between v1 and v2, so no canary re-judging
            assert summary["canary_judge_changed"] is False

            # 4. Earlier versions are byte-for-byte what they were when created
            assert _version_row(0) == v0_at_start
            assert _version_row(1) == v1_at_creation

            # 5. Rollback restores the learned settings; human corrections stay until undone
            rolled = (await client.post("/api/weave/rollback/0")).json()
            assert rolled["min_token_score"] == 0.48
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
            assert len(judge_calls) == 3  # judged and unmentioned runs are never sent to the judge

            framings = _framings()
            assert framings["unjudged"] == ("viable_alternative", "Listed among good options.")
            assert framings["judge-fails"] == ("not_mentioned", "")
            assert framings["empty-reply"] == ("not_mentioned", "")
            assert framings["already-judged"] == ("recommended_leader", "Named first.")
            assert framings["not-mentioned"] == ("not_mentioned", "")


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



