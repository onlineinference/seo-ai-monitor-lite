from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.config import Settings, get_settings
from app.main import app, lifespan
from app.scorer import canonicalize_url, score_surface_response
from app.surfaces import resolve_google_redirect_url


def test_scorer_mentions_rank_and_organic_pos() -> None:
    brand = {
        "name": "Acme SEO Cloud",
        "domain": "acme-seo.io",
        "aliases": ["Acme SEO"],
        "competitors": [{"name": "Screaming Frog", "domain": "screamingfrog.co.uk"}],
    }
    res = score_surface_response(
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
    assert res["brand_mentioned"] is True
    assert res["brand_rank"] == 2
    assert res["brand_cited"] is True
    assert res["brand_organic_position"] == 4
    assert res["citations"][0]["canonical_url"] == "https://acme-seo.io/guides/audit"
    assert res["citations"][0]["category"] == "owned"
    assert res["citations"][1]["category"] == "ugc_community"


def test_railway_volume_auto_detection() -> None:
    s_vol = Settings(railway_volume_mount_path="/data")
    assert s_vol.using_persistent_volume is True
    assert str(s_vol.resolved_sqlite_path()) == "/data/monitor.db"

    s_local = Settings()
    assert s_local.using_persistent_volume is False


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
async def test_cloud_passcode_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "cloud_auth.db"))
    monkeypatch.setattr(settings, "app_password", "vibe-secret-123")

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Healthcheck stays open for Railway/Fly probes
            assert (await client.get("/health")).status_code == 200

            # Auth check reports locked without header
            chk = (await client.get("/api/auth/check")).json()
            assert chk == {"auth_required": True, "authenticated": False}

            # Protected endpoints return 401 without passcode
            assert (await client.get("/api/status")).status_code == 401
            assert (await client.post("/api/cron/run")).status_code == 401

            # Works with X-App-Password (UI) or Bearer token (GitHub Actions cron)
            assert (
                await client.get("/api/status", headers={"X-App-Password": "vibe-secret-123"})
            ).status_code == 200
            chk_ok = (
                await client.get(
                    "/api/auth/check",
                    headers={"Authorization": "Bearer vibe-secret-123"},
                )
            ).json()
            assert chk_ok == {"auth_required": True, "authenticated": True}


@pytest.mark.asyncio
async def test_end_to_end_demo_bridge_and_csv_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "test.db"))
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "serpapi_key", "")

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            st = await client.get("/api/status")
            assert st.status_code == 200

            demo = await client.post("/api/demo/load")
            assert demo.status_code == 200

            matrix = (await client.get("/api/prompts")).json()
            assert matrix["total_prompts"] == 3
            first_id = matrix["prompts"][0]["id"]

            detail = (await client.get(f"/api/prompts/{first_id}")).json()
            assert "chatgpt" in detail["surfaces"]
            assert "ai_overview" in detail["surfaces"]
            assert "ai_mode" in detail["surfaces"]

            bridge = (await client.get("/api/bridge")).json()
            assert len(bridge["queries"]) >= 8
            assert len(bridge["pages"]) >= 5
            assert any(fm["matched_gsc_query"] for fm in bridge["fanout_matches"])

            opps = (await client.get("/api/opportunities")).json()["opportunities"]
            opp_types = {o["type"] for o in opps}
            assert "aio_ctr_cannibalization" in opp_types
            assert "striking_distance_fanout" in opp_types

            synth = (await client.post("/api/prompts/synthesize", json={"count": 2})).json()
            assert synth["saved_count"] == 2
            assert canonicalize_url("http://www.Example.com/test/?utm_medium=cpc") == "https://example.com/test"
