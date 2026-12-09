from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from openai import AsyncOpenAI

from app.config import get_settings, redact_secrets
from app.db import get_brand_profile, get_conn
from app.scorer import canonicalize_url, extract_domain, score_surface_response
from app.weave_ops import execute_surface_judgment

SERPAPI_ENDPOINT = "https://serpapi.com/search.json"
GOOGLE_SUGGEST_ENDPOINT = "https://suggestqueries.google.com/complete/search"


async def _serpapi_get_json(client: httpx.AsyncClient, params: dict[str, Any]) -> dict[str, Any]:
    """Executes a SerpApi request and ensures api_key never leaks in raised exceptions."""
    engine = params.get("engine", "google")
    try:
        resp = await client.get(SERPAPI_ENDPOINT, params=params)
        if resp.status_code >= 400:
            body_err = ""
            try:
                body_err = str(resp.json().get("error") or "")[:200]
            except Exception:
                body_err = resp.text[:200]
            raise RuntimeError(
                redact_secrets(
                    f"SerpApi ({engine}) returned HTTP {resp.status_code}"
                    + (f": {body_err}" if body_err else "")
                )
            )
        return resp.json()
    except httpx.HTTPError as exc:
        raise RuntimeError(redact_secrets(f"SerpApi ({engine}) request failed: {exc}")) from None


async def resolve_google_redirect_url(client: httpx.AsyncClient, raw_url: str) -> str:
    """Unwraps google.com/goto and google.com/url wrapper links so citations join cleanly to GSC URLs."""
    if not raw_url:
        return ""
    try:
        parsed = urlparse(raw_url.strip())
        host = parsed.netloc.lower().removeprefix("www.")
        if host != "google.com":
            return raw_url
        if parsed.path == "/url":
            qs = parse_qs(parsed.query)
            for key in ("q", "url"):
                vals = qs.get(key) or []
                if vals and vals[0].startswith(("http://", "https://")):
                    return vals[0]
        if parsed.path.startswith("/goto"):
            resp = await client.get(raw_url, follow_redirects=False, timeout=4.0)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = (resp.headers.get("location") or "").strip()
                if loc.startswith(("http://", "https://")) and "google.com/goto" not in loc:
                    return loc
    except Exception:
        pass
    return raw_url


async def _unwrap_references(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not refs:
        return []
    raw_links = [str(r.get("link") or r.get("url") or "") for r in refs]
    if any("google.com/goto" in u or "google.com/url" in u for u in raw_links):
        sem = asyncio.Semaphore(8)
        async with httpx.AsyncClient(timeout=5.0) as client:
            async def _one(u: str) -> str:
                if "google.com/goto" not in u and "google.com/url" not in u:
                    return u
                async with sem:
                    return await resolve_google_redirect_url(client, u)

            resolved = list(await asyncio.gather(*[_one(u) for u in raw_links]))
    else:
        resolved = raw_links

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, (ref, final_url) in enumerate(zip(refs, resolved)):
        if not final_url:
            continue
        canon = canonicalize_url(final_url)
        if canon in seen:
            continue
        seen.add(canon)
        out.append(
            {
                "index": int(ref.get("index", idx) or idx) + 1,
                "url": final_url,
                "canonical_url": canon,
                "title": str(ref.get("title") or ref.get("source") or ""),
                "snippet": str(ref.get("snippet") or "")[:280],
            }
        )
    return out


def _render_serp_text_blocks(blocks: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for block in blocks or []:
        btype = block.get("type", "paragraph")
        snippet = block.get("snippet") or block.get("text") or ""
        if btype == "heading" and snippet:
            lines.append(f"### {snippet}")
        elif btype == "list":
            for item in block.get("list") or []:
                title = item.get("title")
                item_snip = item.get("snippet") or ""
                if title and item_snip:
                    lines.append(f"- **{title}**: {item_snip}")
                elif title or item_snip:
                    lines.append(f"- {title or item_snip}")
        elif snippet:
            lines.append(str(snippet))
    return "\n\n".join(lines).strip()


def _detect_serp_features(data: dict[str, Any], has_aio: bool) -> list[str]:
    features: list[str] = []
    if has_aio:
        features.append("ai_overview")
    if data.get("answer_box"):
        features.append("featured_snippet")
    if data.get("related_questions"):
        features.append("people_also_ask")
    if data.get("discussions_and_forums"):
        features.append("discussions_and_forums")
    if data.get("local_results"):
        features.append("local_pack")
    if data.get("inline_videos"):
        features.append("video_pack")
    if data.get("shopping_results") or data.get("immersive_products"):
        features.append("shopping")
    return features


async def fetch_serp_snapshot(query: str, brand: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fetches Google SERP via SerpApi: AI Overview + Organic Top 10 + PAA + Related Searches + SERP Features."""
    settings = get_settings()
    if not settings.serpapi_key:
        raise RuntimeError("SERPAPI_KEY is not set in .env")

    b = brand or get_brand_profile()
    async with httpx.AsyncClient(timeout=32.0) as client:
        data = await _serpapi_get_json(
            client,
            {
                "engine": "google",
                "q": query,
                "location": b.get("location", "United States"),
                "gl": b.get("gl", "us"),
                "hl": b.get("hl", "en"),
                "api_key": settings.serpapi_key,
            },
        )

        aio = data.get("ai_overview") or {}
        if aio.get("page_token") and not aio.get("text_blocks"):
            try:
                aio_full = await _serpapi_get_json(
                    client,
                    {
                        "engine": "google_ai_overview",
                        "page_token": aio["page_token"],
                        "api_key": settings.serpapi_key,
                    },
                )
                aio = aio_full.get("ai_overview") or aio_full
            except Exception:
                pass

    aio_markdown = aio.get("reconstructed_markdown") or _render_serp_text_blocks(
        aio.get("text_blocks") or []
    )
    aio_citations = await _unwrap_references(aio.get("references") or [])
    has_aio = bool(aio_markdown or aio_citations)

    organic_top10 = [
        {
            "position": int(item.get("position", idx + 1)),
            "title": str(item.get("title") or ""),
            "link": str(item.get("link") or ""),
            "canonical_url": canonicalize_url(str(item.get("link") or "")),
            "domain": extract_domain(str(item.get("link") or "")),
            "snippet": str(item.get("snippet") or ""),
        }
        for idx, item in enumerate((data.get("organic_results") or [])[:10])
        if item.get("link")
    ]

    paa_questions = [
        str(q.get("question")).strip()
        for q in (data.get("related_questions") or [])[:8]
        if q.get("question")
    ]

    related_searches = [
        str(r.get("query")).strip()
        for r in (data.get("related_searches") or [])[:8]
        if r.get("query")
    ]

    serp_features = _detect_serp_features(data, has_aio)

    return {
        "query": query,
        "has_ai_overview": has_aio,
        "aio_markdown": aio_markdown or "",
        "aio_citations": aio_citations,
        "organic_top10": organic_top10,
        "paa_questions": paa_questions,
        "related_searches": related_searches,
        "serp_features": serp_features,
    }


async def fetch_autocomplete_suggestions(
    query: str,
    *,
    gl: str = "us",
    hl: str = "en",
) -> list[str]:
    """Fetches conversational autocomplete expansions (free Google Suggest endpoint with SerpApi fallback)."""
    q = query.strip()
    if not q:
        return []
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                GOOGLE_SUGGEST_ENDPOINT,
                params={"client": "firefox", "hl": hl, "gl": gl, "q": q},
                headers={"User-Agent": "Mozilla/5.0"},
            )
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, list) and len(payload) >= 2 and isinstance(payload[1], list):
                    return [
                        str(s).strip()
                        for s in payload[1]
                        if str(s).strip() and str(s).strip().lower() != q.lower()
                    ][:8]
    except Exception:
        pass

    settings = get_settings()
    if settings.serpapi_key:
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                data = await _serpapi_get_json(
                    client,
                    {
                        "engine": "google_autocomplete",
                        "q": q,
                        "gl": gl,
                        "hl": hl,
                        "api_key": settings.serpapi_key,
                    },
                )
                suggestions = data.get("suggestions") or []
                return [
                    str(s.get("value")).strip()
                    for s in suggestions
                    if s.get("value") and str(s.get("value")).strip().lower() != q.lower()
                ][:8]
        except Exception:
            pass
    return []


def _upsert_keyword_signal_from_serp(
    query: str,
    snap: dict[str, Any],
    scored: dict[str, Any],
    autocomplete: list[str] | None = None,
) -> dict[str, Any]:
    norm_q = query.strip().lower()
    has_aio = 1 if snap["has_ai_overview"] else 0
    # Strict citation check: aio_brand_cited ONLY true when an owned URL is in aio_citations
    aio_cited = 1 if (snap["has_ai_overview"] and scored["brand_cited"]) else 0
    aio_mentioned = 1 if (snap["has_ai_overview"] and scored["brand_mentioned"]) else 0
    org_pos = scored["brand_organic_position"]
    top_domains = [o["domain"] for o in snap["organic_top10"][:5]]
    paa = snap["paa_questions"]
    rel = snap["related_searches"]
    feats = snap["serp_features"]
    ac_list = autocomplete if autocomplete is not None else []

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO keyword_signals (
                normalized_query, query, has_ai_overview, aio_brand_cited, aio_brand_mentioned,
                brand_organic_position, top_organic_domains_json,
                paa_questions_json, related_searches_json, autocomplete_json,
                serp_features_json, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(normalized_query) DO UPDATE SET
                query = excluded.query,
                has_ai_overview = excluded.has_ai_overview,
                aio_brand_cited = excluded.aio_brand_cited,
                aio_brand_mentioned = excluded.aio_brand_mentioned,
                brand_organic_position = excluded.brand_organic_position,
                top_organic_domains_json = excluded.top_organic_domains_json,
                paa_questions_json = excluded.paa_questions_json,
                related_searches_json = excluded.related_searches_json,
                autocomplete_json = CASE WHEN excluded.autocomplete_json != '[]' THEN excluded.autocomplete_json ELSE keyword_signals.autocomplete_json END,
                serp_features_json = excluded.serp_features_json,
                updated_at = datetime('now')
            """,
            (
                norm_q,
                query.strip(),
                has_aio,
                aio_cited,
                aio_mentioned,
                org_pos,
                json.dumps(top_domains),
                json.dumps(paa),
                json.dumps(rel),
                json.dumps(ac_list),
                json.dumps(feats),
            ),
        )

    return {
        "query": query.strip(),
        "has_ai_overview": bool(has_aio),
        "aio_brand_cited": bool(aio_cited),
        "aio_brand_mentioned": bool(aio_mentioned),
        "brand_organic_position": org_pos,
        "top_organic_domains": top_domains,
        "paa_questions": paa,
        "related_searches": rel,
        "autocomplete": ac_list,
        "serp_features": feats,
    }


async def enrich_query_serp_signals(query: str) -> dict[str, Any]:
    """Captures SERP-native keyword signals (Organic Rank, AIO, PAA, Related Searches, Autocomplete, Features) for a query."""
    brand = get_brand_profile()
    norm_q = query.strip().lower()
    autocomplete = await fetch_autocomplete_suggestions(
        query, gl=brand.get("gl", "us"), hl=brand.get("hl", "en")
    )

    settings = get_settings()
    if settings.serpapi_key:
        snap = await fetch_serp_snapshot(query, brand)
        scored = score_surface_response(
            raw_markdown=snap["aio_markdown"],
            citations=snap["aio_citations"],
            organic_top10=snap["organic_top10"],
            brand=brand,
        )
        return _upsert_keyword_signal_from_serp(query, snap, scored, autocomplete)

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO keyword_signals (
                normalized_query, query, autocomplete_json, updated_at
            )
            VALUES (?, ?, ?, datetime('now'))
            ON CONFLICT(normalized_query) DO UPDATE SET
                autocomplete_json = CASE WHEN excluded.autocomplete_json != '[]' THEN excluded.autocomplete_json ELSE keyword_signals.autocomplete_json END,
                updated_at = datetime('now')
            """,
            (norm_q, query.strip(), json.dumps(autocomplete)),
        )

    return {
        "query": query.strip(),
        "has_ai_overview": None,
        "aio_brand_cited": None,
        "aio_brand_mentioned": None,
        "brand_organic_position": None,
        "top_organic_domains": [],
        "paa_questions": [],
        "related_searches": [],
        "autocomplete": autocomplete,
        "serp_features": [],
    }


async def run_ai_overview_surface(
    prompt_text: str,
    brand: dict[str, Any],
    *,
    seed_query: str = "",
) -> dict[str, Any]:
    """Queries Google SERP using seed_query when set (realistic keyword SERP + AIO), else prompt_text."""
    serp_query = seed_query.strip() or prompt_text.strip()
    t0 = time.perf_counter()
    snap, autocomplete = await asyncio.gather(
        fetch_serp_snapshot(serp_query, brand),
        fetch_autocomplete_suggestions(serp_query, gl=brand.get("gl", "us"), hl=brand.get("hl", "en")),
    )
    latency_ms = int((time.perf_counter() - t0) * 1000)

    markdown = (
        snap["aio_markdown"]
        if snap["has_ai_overview"]
        else f"_No Google AI Overview triggered for SERP query \"{serp_query}\"._"
    )
    if snap["has_ai_overview"]:
        scored = await execute_surface_judgment(
            prompt_text=prompt_text,
            surface="ai_overview",
            raw_markdown=snap["aio_markdown"],
            citations=snap["aio_citations"],
            organic_top10=snap["organic_top10"],
            brand=brand,
        )
    else:
        scored = {
            **score_surface_response(
                raw_markdown="",
                citations=[],
                organic_top10=snap["organic_top10"],
                brand=brand,
            ),
            "framing": "not_mentioned",
            "framing_rationale": "No Google AI Overview triggered on SERP.",
            "weave_call_id": "",
            "weave_trace_url": "",
        }
    _upsert_keyword_signal_from_serp(serp_query, snap, scored, autocomplete=autocomplete)

    return {
        "surface": "ai_overview",
        "model_version": "serpapi-google-aio",
        "queried_text": serp_query,
        "raw_markdown": markdown,
        "has_surface_answer": snap["has_ai_overview"],
        "brand_mentioned": scored["brand_mentioned"] if snap["has_ai_overview"] else False,
        "brand_rank": scored["brand_rank"] if snap["has_ai_overview"] else None,
        "explicit_list_rank": scored["explicit_list_rank"] if snap["has_ai_overview"] else None,
        "mention_order": scored["mention_order"] if snap["has_ai_overview"] else None,
        "competitor_mention_count": scored["competitor_mention_count"] if snap["has_ai_overview"] else 0,
        "rank_display": scored["rank_display"] if snap["has_ai_overview"] else None,
        "brand_cited": scored["brand_cited"] if snap["has_ai_overview"] else False,
        "brand_organic_position": scored["brand_organic_position"],
        "framing": scored["framing"],
        "framing_rationale": scored["framing_rationale"],
        "framing_votes": scored.get("framing_votes") or {},
        "weave_call_id": scored["weave_call_id"],
        "weave_trace_url": scored["weave_trace_url"],
        "citations": scored["citations"],
        "fanout_queries": [],
        "organic_top10": snap["organic_top10"],
        "paa_questions": snap["paa_questions"],
        "serp_features": snap["serp_features"],
        "latency_ms": latency_ms,
    }


async def run_ai_mode_surface(
    prompt_text: str,
    brand: dict[str, Any],
    *,
    seed_query: str = "",  # noqa: ARG001
) -> dict[str, Any]:
    settings = get_settings()
    if not settings.serpapi_key:
        raise RuntimeError("SERPAPI_KEY is not set in .env")

    t0 = time.perf_counter()
    async with httpx.AsyncClient(timeout=35.0) as client:
        data = await _serpapi_get_json(
            client,
            {
                "engine": "google_ai_mode",
                "q": prompt_text,
                "location": brand.get("location", "United States"),
                "gl": brand.get("gl", "us"),
                "hl": brand.get("hl", "en"),
                "api_key": settings.serpapi_key,
            },
        )

    markdown = data.get("reconstructed_markdown") or _render_serp_text_blocks(
        data.get("text_blocks") or []
    )
    citations = await _unwrap_references(data.get("references") or [])
    latency_ms = int((time.perf_counter() - t0) * 1000)

    scored = await execute_surface_judgment(
        prompt_text=prompt_text,
        surface="ai_mode",
        raw_markdown=markdown,
        citations=citations,
        organic_top10=[],
        brand=brand,
    )

    return {
        "surface": "ai_mode",
        "model_version": "serpapi-google-ai-mode",
        "queried_text": prompt_text,
        "raw_markdown": markdown or "_Empty Google AI Mode response._",
        "has_surface_answer": bool(markdown),
        "brand_mentioned": scored["brand_mentioned"],
        "brand_rank": scored["brand_rank"],
        "explicit_list_rank": scored["explicit_list_rank"],
        "mention_order": scored["mention_order"],
        "competitor_mention_count": scored["competitor_mention_count"],
        "rank_display": scored["rank_display"],
        "brand_cited": scored["brand_cited"],
        "brand_organic_position": None,
        "framing": scored["framing"],
        "framing_rationale": scored["framing_rationale"],
        "framing_votes": scored.get("framing_votes") or {},
        "weave_call_id": scored["weave_call_id"],
        "weave_trace_url": scored["weave_trace_url"],
        "citations": scored["citations"],
        "fanout_queries": [],
        "organic_top10": [],
        "paa_questions": [],
        "serp_features": ["ai_mode"],
        "latency_ms": latency_ms,
    }


async def run_chatgpt_surface(
    prompt_text: str,
    brand: dict[str, Any],
    *,
    seed_query: str = "",  # noqa: ARG001
) -> dict[str, Any]:
    settings = get_settings()
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is not set in .env")

    client = AsyncOpenAI(api_key=settings.openai_api_key)
    model = settings.openai_model or "gpt-5.4-mini"
    country_code = str(brand.get("gl") or "US").upper()[:2]

    kwargs: dict[str, Any] = {
        "model": model,
        "input": prompt_text,
        "tools": [
            {
                "type": "web_search",
                "user_location": {"type": "approximate", "country": country_code},
            }
        ],
    }
    if model.startswith(("gpt-5", "gpt-6")):
        kwargs["reasoning"] = {"effort": "low"}

    t0 = time.perf_counter()
    try:
        response = await client.responses.create(**kwargs)
    except Exception as exc:
        raise RuntimeError(redact_secrets(f"OpenAI web_search failed: {exc}")) from None
    latency_ms = int((time.perf_counter() - t0) * 1000)

    raw_markdown = getattr(response, "output_text", "") or ""
    raw_citations: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    fanout_queries: list[str] = []

    for item in getattr(response, "output", []) or []:
        item_type = getattr(item, "type", None)
        if item_type == "web_search_call":
            action = getattr(item, "action", None)
            if action is not None:
                queries_list = getattr(action, "queries", None) or []
                single_query = getattr(action, "query", None)
                if isinstance(action, dict):
                    queries_list = action.get("queries") or []
                    single_query = action.get("query")
                for q in queries_list:
                    if q and str(q) not in fanout_queries:
                        fanout_queries.append(str(q))
                if single_query and str(single_query) not in fanout_queries:
                    fanout_queries.append(str(single_query))

        elif item_type == "message":
            for content_part in getattr(item, "content", []) or []:
                if not raw_markdown and getattr(content_part, "text", None):
                    raw_markdown = content_part.text
                for ann in getattr(content_part, "annotations", []) or []:
                    if getattr(ann, "type", None) == "url_citation" and getattr(ann, "url", None):
                        url = str(ann.url)
                        canon = canonicalize_url(url)
                        if canon in seen_urls:
                            continue
                        seen_urls.add(canon)
                        raw_citations.append(
                            {
                                "index": len(raw_citations) + 1,
                                "url": url,
                                "canonical_url": canon,
                                "title": str(getattr(ann, "title", "") or ""),
                                "snippet": "",
                            }
                        )

    scored = await execute_surface_judgment(
        prompt_text=prompt_text,
        surface="chatgpt",
        raw_markdown=raw_markdown,
        citations=raw_citations,
        organic_top10=[],
        brand=brand,
    )

    return {
        "surface": "chatgpt",
        "model_version": str(getattr(response, "model", model) or model),
        "queried_text": prompt_text,
        "raw_markdown": raw_markdown,
        "has_surface_answer": bool(raw_markdown.strip()),
        "brand_mentioned": scored["brand_mentioned"],
        "brand_rank": scored["brand_rank"],
        "explicit_list_rank": scored["explicit_list_rank"],
        "mention_order": scored["mention_order"],
        "competitor_mention_count": scored["competitor_mention_count"],
        "rank_display": scored["rank_display"],
        "brand_cited": scored["brand_cited"],
        "brand_organic_position": None,
        "framing": scored["framing"],
        "framing_rationale": scored["framing_rationale"],
        "framing_votes": scored.get("framing_votes") or {},
        "weave_call_id": scored["weave_call_id"],
        "weave_trace_url": scored["weave_trace_url"],
        "citations": scored["citations"],
        "fanout_queries": fanout_queries,
        "organic_top10": [],
        "paa_questions": [],
        "serp_features": ["web_search"],
        "latency_ms": latency_ms,
    }


SURFACE_RUNNERS = {
    "ai_overview": run_ai_overview_surface,
    "ai_mode": run_ai_mode_surface,
    "chatgpt": run_chatgpt_surface,
}


def available_surfaces() -> list[str]:
    settings = get_settings()
    out: list[str] = []
    if settings.serpapi_key:
        out.extend(["ai_overview", "ai_mode"])
    if settings.openai_api_key:
        out.append("chatgpt")
    return out


async def run_and_save_prompt_surfaces(
    prompt_id: int,
    surfaces: list[str] | None = None,
) -> dict[str, Any]:
    brand = get_brand_profile()
    with get_conn() as conn:
        prow = conn.execute("SELECT * FROM prompts WHERE id = ?", (prompt_id,)).fetchone()
    if not prow:
        raise ValueError(f"Prompt {prompt_id} not found")

    chosen = [s for s in (surfaces or available_surfaces()) if s in SURFACE_RUNNERS]
    if not chosen:
        raise ValueError("No API keys configured yet. Add OPENAI_API_KEY and/or SERPAPI_KEY to .env.")

    prompt_text = str(prow["prompt_text"])
    seed_query = str(prow["seed_query"] or "")
    tasks = [
        SURFACE_RUNNERS[s](prompt_text, brand, seed_query=seed_query)
        for s in chosen
    ]
    raw_results = await asyncio.gather(*tasks, return_exceptions=True)

    saved: list[dict[str, Any]] = []
    errors: list[str] = []
    with get_conn() as conn:
        for surface_name, res in zip(chosen, raw_results):
            if isinstance(res, Exception):
                errors.append(redact_secrets(f"{surface_name}: {res}"))
                continue
            cur = conn.execute(
                """
                INSERT INTO prompt_runs (
                    prompt_id, surface, model_version, queried_text, raw_markdown, has_surface_answer,
                    brand_mentioned, brand_rank, explicit_list_rank, mention_order,
                    competitor_mention_count, rank_display, brand_cited, brand_organic_position,
                    citations_json, fanout_queries_json, organic_top10_json,
                    paa_questions_json, serp_features_json, framing, framing_rationale,
                    framing_votes_json, weave_call_id, weave_trace_url, latency_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prompt_id,
                    res["surface"],
                    res["model_version"],
                    res["queried_text"],
                    res["raw_markdown"],
                    1 if res["has_surface_answer"] else 0,
                    1 if res["brand_mentioned"] else 0,
                    res["brand_rank"],
                    res["explicit_list_rank"],
                    res["mention_order"],
                    res["competitor_mention_count"],
                    res["rank_display"],
                    1 if res["brand_cited"] else 0,
                    res["brand_organic_position"],
                    json.dumps(res["citations"]),
                    json.dumps(res["fanout_queries"]),
                    json.dumps(res["organic_top10"]),
                    json.dumps(res["paa_questions"]),
                    json.dumps(res["serp_features"]),
                    res.get("framing", "not_mentioned"),
                    res.get("framing_rationale", ""),
                    json.dumps(res.get("framing_votes") or {}),
                    res.get("weave_call_id", ""),
                    res.get("weave_trace_url", ""),
                    res["latency_ms"],
                ),
            )
            saved.append({"id": cur.lastrowid, **res})

    return {"prompt_id": prompt_id, "saved_runs": saved, "errors": errors}
