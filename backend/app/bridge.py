from __future__ import annotations

import json
import re
from typing import Any

import numpy as np
from openai import AsyncOpenAI

from app.config import get_settings
from app.db import get_brand_profile, get_conn, jloads

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "best", "by", "for", "from",
    "how", "in", "is", "it", "of", "on", "or", "that", "the", "to", "top",
    "vs", "what", "which", "with", "your",
}


def _content_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    filtered = {w for w in words if len(w) > 1 and w not in STOPWORDS}
    return filtered or set(words)


def _token_similarity(a: str, b: str) -> float:
    ta, tb = _content_tokens(a), _content_tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    jaccard = inter / union if union else 0.0
    containment = inter / min(len(ta), len(tb))
    return round(0.55 * jaccard + 0.45 * containment, 4)


async def ensure_gsc_embeddings(max_queries: int = 200) -> int:
    """Optionally embeds top GSC queries with text-embedding-3-small (cached in SQLite)."""
    settings = get_settings()
    if not settings.openai_api_key:
        return 0

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT query, SUM(impressions) AS imps
            FROM gsc_rows
            WHERE query_embedding_json IS NULL AND query != '(page-level aggregate)'
            GROUP BY query
            ORDER BY imps DESC
            LIMIT ?
            """,
            (max_queries,),
        ).fetchall()

    queries = [str(r["query"]) for r in rows if r["query"]]
    if not queries:
        return 0

    try:
        client = AsyncOpenAI(api_key=settings.openai_api_key)
        resp = await client.embeddings.create(
            model="text-embedding-3-small",
            input=queries,
        )
        updates = [
            (json.dumps(item.embedding), q)
            for q, item in zip(queries, resp.data)
        ]
        with get_conn() as conn:
            conn.executemany(
                "UPDATE gsc_rows SET query_embedding_json = ? WHERE query = ?",
                updates,
            )
        return len(updates)
    except Exception:
        return 0


def _load_aggregated_gsc_queries() -> list[dict[str, Any]]:
    with get_conn() as conn:
        date_bounds = conn.execute(
            "SELECT MIN(date) AS min_d, MAX(date) AS max_d, COUNT(DISTINCT date) AS d_cnt FROM gsc_rows"
        ).fetchone()
        has_multi_dates = bool(date_bounds and int(date_bounds["d_cnt"] or 0) >= 2)

        mid_date = ""
        if has_multi_dates:
            distinct_dates = [
                str(r["date"])
                for r in conn.execute("SELECT DISTINCT date FROM gsc_rows ORDER BY date ASC").fetchall()
            ]
            mid_date = distinct_dates[len(distinct_dates) // 2 - 1]

        rows = conn.execute(
            """
            SELECT
                g.query,
                g.normalized_query,
                SUM(g.clicks) AS clicks,
                SUM(g.impressions) AS impressions,
                AVG(g.position) AS avg_position,
                MAX(g.query_embedding_json) AS emb_json,
                (
                    SELECT g2.canonical_url
                    FROM gsc_rows g2
                    WHERE g2.normalized_query = g.normalized_query
                    GROUP BY g2.canonical_url
                    ORDER BY SUM(g2.impressions) DESC
                    LIMIT 1
                ) AS top_page,
                SUM(CASE WHEN ? != '' AND g.date <= ? THEN g.clicks ELSE 0 END) AS prev_clicks,
                SUM(CASE WHEN ? != '' AND g.date <= ? THEN g.impressions ELSE 0 END) AS prev_imps,
                SUM(CASE WHEN ? != '' AND g.date > ? THEN g.clicks ELSE 0 END) AS curr_clicks,
                SUM(CASE WHEN ? != '' AND g.date > ? THEN g.impressions ELSE 0 END) AS curr_imps,
                ks.has_ai_overview,
                ks.aio_brand_cited,
                ks.brand_organic_position,
                ks.top_organic_domains_json,
                ks.paa_questions_json,
                ks.related_searches_json,
                ks.autocomplete_json,
                ks.serp_features_json
            FROM gsc_rows g
            LEFT JOIN keyword_signals ks ON ks.normalized_query = g.normalized_query
            WHERE g.query != '(page-level aggregate)'
            GROUP BY g.normalized_query
            ORDER BY impressions DESC
            """,
            (mid_date, mid_date, mid_date, mid_date, mid_date, mid_date, mid_date, mid_date),
        ).fetchall()

    out: list[dict[str, Any]] = []
    for r in rows:
        clicks = int(r["clicks"] or 0)
        imps = int(r["impressions"] or 0)
        ctr = round(clicks / imps, 4) if imps > 0 else 0.0

        prev_imps = int(r["prev_imps"] or 0)
        curr_imps = int(r["curr_imps"] or 0)
        prev_ctr = (int(r["prev_clicks"] or 0) / prev_imps) if prev_imps > 0 else None
        curr_ctr = (int(r["curr_clicks"] or 0) / curr_imps) if curr_imps > 0 else None
        ctr_delta_pct: float | None = None
        if prev_ctr and prev_ctr > 0 and curr_ctr is not None and prev_imps >= 20 and curr_imps >= 20:
            ctr_delta_pct = round(((curr_ctr - prev_ctr) / prev_ctr) * 100.0, 1)

        out.append(
            {
                "query": str(r["query"]),
                "normalized_query": str(r["normalized_query"]),
                "top_page": str(r["top_page"] or ""),
                "clicks": clicks,
                "impressions": imps,
                "ctr": ctr,
                "avg_position": round(float(r["avg_position"] or 0.0), 1),
                "prev_impressions": prev_imps,
                "curr_impressions": curr_imps,
                "prev_ctr": round(prev_ctr, 4) if prev_ctr is not None else None,
                "curr_ctr": round(curr_ctr, 4) if curr_ctr is not None else None,
                "ctr_delta_pct": ctr_delta_pct,
                "has_ai_overview": bool(r["has_ai_overview"]) if r["has_ai_overview"] is not None else None,
                "aio_brand_cited": bool(r["aio_brand_cited"]) if r["aio_brand_cited"] is not None else None,
                "brand_organic_position": r["brand_organic_position"],
                "top_organic_domains": jloads(r["top_organic_domains_json"], []),
                "paa_questions": jloads(r["paa_questions_json"], []),
                "related_searches": jloads(r["related_searches_json"], []),
                "autocomplete": jloads(r["autocomplete_json"], []),
                "serp_features": jloads(r["serp_features_json"], []),
                "_emb": jloads(r["emb_json"], None),
            }
        )
    return out


def match_text_to_gsc(
    target_text: str,
    gsc_queries: list[dict[str, Any]],
    target_vec: list[float] | None = None,
    min_score: float = 0.48,
) -> dict[str, Any] | None:
    """Matches a fan-out search query or prompt to the closest GSC query via exact, cosine, or token overlap."""
    if not target_text.strip() or not gsc_queries:
        return None
    norm = target_text.strip().lower()

    for g in gsc_queries:
        if g["normalized_query"] == norm:
            return {**{k: v for k, v in g.items() if k != "_emb"}, "similarity": 1.0, "match_method": "exact"}

    best_item: dict[str, Any] | None = None
    best_score = 0.0
    best_method = "token"

    t_arr = np.asarray(target_vec, dtype=np.float32) if target_vec else None
    t_norm = float(np.linalg.norm(t_arr)) if t_arr is not None else 0.0

    for g in gsc_queries:
        tok_sim = _token_similarity(norm, g["normalized_query"])
        score = tok_sim
        method = "token"

        if t_arr is not None and t_norm > 0 and g.get("_emb"):
            g_arr = np.asarray(g["_emb"], dtype=np.float32)
            denom = t_norm * float(np.linalg.norm(g_arr))
            if denom > 0:
                cos_sim = float(np.dot(t_arr, g_arr) / denom)
                if cos_sim >= 0.78 and cos_sim > score:
                    score = round(cos_sim, 4)
                    method = "embedding"

        if score > best_score:
            best_score = score
            best_item = g
            best_method = method

    min_needed = 0.78 if best_method == "embedding" else min_score
    if best_item and best_score >= min_needed:
        return {
            **{k: v for k, v in best_item.items() if k != "_emb"},
            "similarity": round(best_score, 3),
            "match_method": best_method,
        }
    return None


def _latest_runs_by_prompt() -> dict[int, dict[str, dict[str, Any]]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT pr.*
            FROM prompt_runs pr
            JOIN (
                SELECT prompt_id, surface, MAX(id) AS max_id
                FROM prompt_runs
                GROUP BY prompt_id, surface
            ) latest ON latest.max_id = pr.id
            """
        ).fetchall()

    by_prompt: dict[int, dict[str, dict[str, Any]]] = {}
    for r in rows:
        pid = int(r["prompt_id"])
        by_prompt.setdefault(pid, {})[str(r["surface"])] = {
            "id": int(r["id"]),
            "prompt_id": pid,
            "surface": str(r["surface"]),
            "model_version": str(r["model_version"]),
            "raw_markdown": str(r["raw_markdown"]),
            "has_surface_answer": bool(r["has_surface_answer"]),
            "brand_mentioned": bool(r["brand_mentioned"]),
            "brand_rank": r["brand_rank"],
            "brand_cited": bool(r["brand_cited"]),
            "brand_organic_position": r["brand_organic_position"],
            "citations": jloads(r["citations_json"], []),
            "fanout_queries": jloads(r["fanout_queries_json"], []),
            "organic_top10": jloads(r["organic_top10_json"], []),
            "paa_questions": jloads(r["paa_questions_json"], []),
            "serp_features": jloads(r["serp_features_json"], []),
            "latency_ms": int(r["latency_ms"] or 0),
            "created_at": str(r["created_at"]),
        }
    return by_prompt


def list_prompts_matrix() -> dict[str, Any]:
    gsc_queries = _load_aggregated_gsc_queries()
    latest_map = _latest_runs_by_prompt()

    with get_conn() as conn:
        prompt_rows = conn.execute(
            "SELECT * FROM prompts ORDER BY id DESC"
        ).fetchall()

    items: list[dict[str, Any]] = []
    surface_totals = {
        s: {"runs": 0, "answered": 0, "mentioned": 0, "cited": 0}
        for s in ("ai_overview", "ai_mode", "chatgpt")
    }

    for p in prompt_rows:
        pid = int(p["id"])
        p_surfaces = latest_map.get(pid, {})
        seed_or_text = str(p["seed_query"] or p["prompt_text"])
        matched_gsc = match_text_to_gsc(seed_or_text, gsc_queries)

        compact_surfaces: dict[str, Any] = {}
        for s_name in ("ai_overview", "ai_mode", "chatgpt"):
            run = p_surfaces.get(s_name)
            if not run:
                continue
            surface_totals[s_name]["runs"] += 1
            if run["has_surface_answer"]:
                surface_totals[s_name]["answered"] += 1
            if run["brand_mentioned"]:
                surface_totals[s_name]["mentioned"] += 1
            if run["brand_cited"]:
                surface_totals[s_name]["cited"] += 1

            compact_surfaces[s_name] = {
                "has_surface_answer": run["has_surface_answer"],
                "brand_mentioned": run["brand_mentioned"],
                "brand_rank": run["brand_rank"],
                "brand_cited": run["brand_cited"],
                "brand_organic_position": run["brand_organic_position"],
                "citation_count": len(run["citations"]),
                "fanout_count": len(run["fanout_queries"]),
                "created_at": run["created_at"],
            }

        items.append(
            {
                "id": pid,
                "prompt_text": str(p["prompt_text"]),
                "intent_type": str(p["intent_type"]),
                "seed_query": str(p["seed_query"]),
                "source": str(p["source"]),
                "created_at": str(p["created_at"]),
                "surfaces": compact_surfaces,
                "matched_gsc": (
                    {
                        "query": matched_gsc["query"],
                        "clicks": matched_gsc["clicks"],
                        "impressions": matched_gsc["impressions"],
                        "avg_position": matched_gsc["avg_position"],
                    }
                    if matched_gsc
                    else None
                ),
            }
        )

    summary_surfaces: dict[str, Any] = {}
    for s_name, counts in surface_totals.items():
        runs = counts["runs"]
        summary_surfaces[s_name] = {
            "runs": runs,
            "answered": counts["answered"],
            "mention_rate": round(counts["mentioned"] / runs, 4) if runs > 0 else 0.0,
            "citation_rate": round(counts["cited"] / runs, 4) if runs > 0 else 0.0,
        }

    return {
        "total_prompts": len(items),
        "surface_summary": summary_surfaces,
        "prompts": items,
    }


def get_prompt_detail(prompt_id: int) -> dict[str, Any]:
    gsc_queries = _load_aggregated_gsc_queries()
    latest_map = _latest_runs_by_prompt()

    with get_conn() as conn:
        prow = conn.execute("SELECT * FROM prompts WHERE id = ?", (prompt_id,)).fetchone()
    if not prow:
        raise ValueError(f"Prompt {prompt_id} not found")

    surfaces_detail = latest_map.get(prompt_id, {})
    for run in surfaces_detail.values():
        enriched_fanouts: list[dict[str, Any]] = []
        for fq in run.get("fanout_queries") or []:
            m = match_text_to_gsc(str(fq), gsc_queries)
            enriched_fanouts.append(
                {
                    "query_text": str(fq),
                    "matched_gsc": (
                        {
                            "query": m["query"],
                            "clicks": m["clicks"],
                            "impressions": m["impressions"],
                            "avg_position": m["avg_position"],
                            "similarity": m["similarity"],
                        }
                        if m
                        else None
                    ),
                }
            )
        run["fanout_details"] = enriched_fanouts

    matched_gsc = match_text_to_gsc(str(prow["seed_query"] or prow["prompt_text"]), gsc_queries)
    return {
        "id": int(prow["id"]),
        "prompt_text": str(prow["prompt_text"]),
        "intent_type": str(prow["intent_type"]),
        "seed_query": str(prow["seed_query"]),
        "source": str(prow["source"]),
        "matched_gsc": (
            {k: v for k, v in matched_gsc.items() if not k.startswith("_")}
            if matched_gsc
            else None
        ),
        "surfaces": surfaces_detail,
    }


def get_keyword_bridge(search: str | None = None) -> dict[str, Any]:
    gsc_queries = _load_aggregated_gsc_queries()
    latest_map = _latest_runs_by_prompt()

    with get_conn() as conn:
        prompt_rows = conn.execute("SELECT * FROM prompts").fetchall()
        page_rows = conn.execute(
            """
            SELECT
                canonical_url,
                SUM(clicks) AS clicks,
                SUM(impressions) AS impressions,
                AVG(position) AS avg_position,
                (
                    SELECT g2.query
                    FROM gsc_rows g2
                    WHERE g2.canonical_url = gsc_rows.canonical_url
                      AND g2.query != '(page-level aggregate)'
                    GROUP BY g2.query
                    ORDER BY SUM(g2.impressions) DESC
                    LIMIT 1
                ) AS top_query
            FROM gsc_rows
            GROUP BY canonical_url
            ORDER BY impressions DESC
            LIMIT 60
            """
        ).fetchall()

    # Map citations by canonical URL across latest surface runs
    citations_by_url: dict[str, set[str]] = {}
    citation_count_by_url: dict[str, int] = {}
    fanout_matches: list[dict[str, Any]] = []
    fanout_hits_by_gsc: dict[str, int] = {}
    prompts_by_gsc: dict[str, list[str]] = {}

    prompt_text_by_id = {int(p["id"]): str(p["prompt_text"]) for p in prompt_rows}

    for p in prompt_rows:
        pid = int(p["id"])
        ptxt = str(p["prompt_text"])
        m_prompt = match_text_to_gsc(str(p["seed_query"] or ptxt), gsc_queries)
        if m_prompt:
            prompts_by_gsc.setdefault(m_prompt["normalized_query"], []).append(ptxt)

    for pid, surf_dict in latest_map.items():
        ptxt = prompt_text_by_id.get(pid, "")
        for s_name, run in surf_dict.items():
            for cit in run.get("citations") or []:
                cu = str(cit.get("canonical_url") or "")
                if cu:
                    citations_by_url.setdefault(cu, set()).add(s_name)
                    citation_count_by_url[cu] = citation_count_by_url.get(cu, 0) + 1

            for fq in run.get("fanout_queries") or []:
                fq_str = str(fq)
                m = match_text_to_gsc(fq_str, gsc_queries)
                if m:
                    fanout_hits_by_gsc[m["normalized_query"]] = (
                        fanout_hits_by_gsc.get(m["normalized_query"], 0) + 1
                    )
                fanout_matches.append(
                    {
                        "fanout_query": fq_str,
                        "surface": s_name,
                        "prompt_id": pid,
                        "prompt_text": ptxt,
                        "matched_gsc_query": m["query"] if m else None,
                        "similarity": m["similarity"] if m else None,
                        "gsc_clicks": m["clicks"] if m else None,
                        "gsc_impressions": m["impressions"] if m else None,
                        "gsc_position": m["avg_position"] if m else None,
                    }
                )

    needle = (search or "").strip().lower()
    enriched_queries: list[dict[str, Any]] = []
    for g in gsc_queries:
        if needle and needle not in g["normalized_query"] and needle not in g["top_page"].lower():
            continue
        clean_g = {k: v for k, v in g.items() if k != "_emb"}
        clean_g["mapped_prompts"] = prompts_by_gsc.get(g["normalized_query"], [])
        clean_g["fanout_hit_count"] = fanout_hits_by_gsc.get(g["normalized_query"], 0)
        enriched_queries.append(clean_g)

    pages: list[dict[str, Any]] = []
    for pr in page_rows:
        cu = str(pr["canonical_url"])
        if needle and needle not in cu.lower() and needle not in str(pr["top_query"] or "").lower():
            continue
        clicks = int(pr["clicks"] or 0)
        imps = int(pr["impressions"] or 0)
        surfaces_citing = sorted(citations_by_url.get(cu, set()))
        pages.append(
            {
                "canonical_url": cu,
                "top_query": str(pr["top_query"] or ""),
                "clicks": clicks,
                "impressions": imps,
                "ctr": round(clicks / imps, 4) if imps > 0 else 0.0,
                "avg_position": round(float(pr["avg_position"] or 0.0), 1),
                "cited_in_surfaces": surfaces_citing,
                "total_ai_citations": citation_count_by_url.get(cu, 0),
            }
        )

    return {
        "queries": enriched_queries[:80],
        "pages": pages,
        "fanout_matches": fanout_matches,
    }


def compute_opportunities() -> list[dict[str, Any]]:
    bridge = get_keyword_bridge()
    latest_map = _latest_runs_by_prompt()
    opportunities: list[dict[str, Any]] = []

    # 1. AIO Zero-Click CTR Cannibalization
    for q in bridge["queries"]:
        delta = q.get("ctr_delta_pct")
        if (
            delta is not None
            and delta <= -20.0
            and q["curr_impressions"] >= max(25, int(q["prev_impressions"] * 0.85))
        ):
            aio_note = ""
            if q["has_ai_overview"] is True:
                aio_note = (
                    " (Confirmed AI Overview active — your brand IS cited)"
                    if q["aio_brand_cited"]
                    else " (Confirmed AI Overview active — your brand is NOT cited)"
                )
            opportunities.append(
                {
                    "type": "aio_ctr_cannibalization",
                    "priority": min(98, int(68 + abs(delta) * 0.4 + min(15, q["impressions"] / 100))),
                    "title": f"CTR dropped {delta}% while impressions held on \"{q['query']}\"",
                    "summary": (
                        f"Impressions moved {q['prev_impressions']:,} -> {q['curr_impressions']:,} at pos {q['avg_position']}, "
                        f"while CTR fell from {(q['prev_ctr'] or 0)*100:.1f}% to {(q['curr_ctr'] or 0)*100:.1f}%{aio_note}."
                    ),
                    "action": (
                        f"Inspect SERP signals for \"{q['query']}\", structure concise 40–60 word answer blocks on "
                        f"{q['top_page']} to win the AI Overview citation, and track follow-up buyer prompts."
                    ),
                    "metric_badge": f"{delta}% CTR",
                    "query": q["query"],
                    "url": q["top_page"],
                }
            )

    # 2. Striking-Distance GSC Queries Feeding ChatGPT Fan-Out
    seen_fanout_gsc: set[str] = set()
    for fm in bridge["fanout_matches"]:
        mq = fm.get("matched_gsc_query")
        pos = fm.get("gsc_position")
        imps = fm.get("gsc_impressions") or 0
        if mq and mq not in seen_fanout_gsc and pos and 3.2 <= float(pos) <= 22.0:
            seen_fanout_gsc.add(mq)
            opportunities.append(
                {
                    "type": "striking_distance_fanout",
                    "priority": min(95, int(64 + min(24, imps / 50))),
                    "title": f"ChatGPT searched \"{fm['fanout_query']}\" — you rank Pos {pos} on \"{mq}\"",
                    "summary": (
                        f"When answering \"{fm['prompt_text']}\", ChatGPT executed a web search matching your GSC query "
                        f"\"{mq}\" ({imps:,} impressions, avg pos {pos})."
                    ),
                    "action": (
                        f"Lifting \"{mq}\" from position {pos} into the Top 3 directly improves retrieval odds for conversational ChatGPT & AI Mode answers."
                    ),
                    "metric_badge": f"Pos {pos}",
                    "query": mq,
                    "url": "",
                }
            )

    # 3. High-SEO / Zero-AI-Citation Landing Pages
    top_competitor_domains: dict[str, int] = {}
    for surf_dict in latest_map.values():
        for run in surf_dict.values():
            for cit in run.get("citations") or []:
                if cit.get("category") in ("competitor", "ugc_community", "review_directory"):
                    dom = str(cit.get("domain") or "")
                    if dom:
                        top_competitor_domains[dom] = top_competitor_domains.get(dom, 0) + 1

    rival_hint = ", ".join(
        f"{d} ({c}x)" for d, c in sorted(top_competitor_domains.items(), key=lambda x: x[1], reverse=True)[:3]
    )

    for pg in bridge["pages"]:
        if pg["impressions"] >= 100 and 0 < pg["avg_position"] <= 12.0 and pg["total_ai_citations"] == 0:
            opportunities.append(
                {
                    "type": "high_seo_zero_ai_page",
                    "priority": min(92, int(55 + min(30, pg["impressions"] / 60))),
                    "title": f"High-SEO / Zero-AI-Citation Page: {pg['canonical_url']}",
                    "summary": (
                        f"Earns {pg['impressions']:,} GSC impressions ({pg['clicks']:,} clicks, avg pos {pg['avg_position']}) "
                        f"led by \"{pg['top_query']}\", yet received 0 citations across AI Overviews, AI Mode, and ChatGPT"
                        + (f" while AI cited {rival_hint}." if rival_hint else ".")
                    ),
                    "action": (
                        "Add extractable comparison tables, clear H2 question-and-answer blocks, and verifiable benchmarks so AI surfaces cite this URL."
                    ),
                    "metric_badge": f"{pg['impressions']:,} impr · 0 AI links",
                    "query": pg["top_query"],
                    "url": pg["canonical_url"],
                }
            )

    opportunities.sort(key=lambda x: x["priority"], reverse=True)
    return opportunities[:18]


async def synthesize_prompts_from_gsc(
    *,
    count: int = 5,
    seed_query: str | None = None,
    auto_save: bool = True,
) -> dict[str, Any]:
    """Generates natural buyer prompts grounded in Search Console queries + captured PAA/Autocomplete signals."""
    brand = get_brand_profile()
    gsc_queries = _load_aggregated_gsc_queries()

    if seed_query:
        seeds = [g for g in gsc_queries if seed_query.lower() in g["normalized_query"]][:8]
        if not seeds:
            seeds = [{"query": seed_query, "impressions": 0, "avg_position": 0.0, "paa_questions": [], "autocomplete": []}]
    else:
        # Prioritize CTR-dropping + high-impression queries
        seeds = sorted(
            gsc_queries,
            key=lambda g: ((1 if (g.get("ctr_delta_pct") or 0) <= -15 else 0), g["impressions"]),
            reverse=True,
        )[:15]

    paa_pool: list[str] = []
    for s in seeds:
        for pq in s.get("paa_questions") or []:
            if pq not in paa_pool:
                paa_pool.append(pq)
        for ac in s.get("autocomplete") or []:
            if ac not in paa_pool:
                paa_pool.append(ac)

    settings = get_settings()
    generated: list[dict[str, str]] = []

    if settings.openai_api_key and seeds:
        client = AsyncOpenAI(api_key=settings.openai_api_key)
        comp_names = [c.get("name", "") for c in (brand.get("competitors") or []) if c.get("name")]
        seed_lines = [
            f"- {s['query']} ({s.get('impressions', 0)} impressions, pos {s.get('avg_position', 0)})"
            for s in seeds
        ]
        resp = await client.chat.completions.create(
            model=settings.openai_model or "gpt-5.4-mini",
            response_format={"type": "json_object"},
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Convert raw Google Search Console queries and SERP People Also Ask questions into natural, "
                        "high-intent prompts real buyers ask Google AI Mode, AI Overviews, and ChatGPT.\n"
                        "Rules:\n"
                        "1. Do NOT include the target brand name in discovery prompts so we test unbiased recall.\n"
                        "2. Vary intent_type across: evaluation | comparison | best_for | implementation.\n"
                        '3. Return JSON: {"prompts": [{"prompt_text": "...", "intent_type": "...", "seed_query": "..."}]}'
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Target Domain: {brand['domain']}\n"
                        f"Competitors: {', '.join(comp_names) if comp_names else 'category peers'}\n"
                        f"Generate {count} prompts from these GSC queries:\n"
                        + "\n".join(seed_lines)
                        + ("\n\nSERP PAA & Autocomplete signals:\n" + "\n".join(f"- {q}" for q in paa_pool[:10]) if paa_pool else "")
                    ),
                },
            ],
        )
        parsed = json.loads(resp.choices[0].message.content or "{}")
        generated = parsed.get("prompts") or []
    else:
        # Clean deterministic fallback when OPENAI_API_KEY is not configured yet
        templates = [
            ("What is the best tool or workflow for {q}?", "best_for"),
            ("How do SEO teams handle {q} at scale, and which platforms help most?", "implementation"),
            ("Compare the top solutions for {q} with pros and cons.", "comparison"),
            ("What should I look for when evaluating {q}?", "evaluation"),
        ]
        for idx, s in enumerate(seeds[:count]):
            tpl, intent = templates[idx % len(templates)]
            generated.append(
                {
                    "prompt_text": tpl.format(q=s["query"]),
                    "intent_type": intent,
                    "seed_query": s["query"],
                }
            )

    saved: list[dict[str, Any]] = []
    if auto_save and generated:
        with get_conn() as conn:
            for item in generated:
                ptxt = str(item.get("prompt_text") or "").strip()
                if not ptxt:
                    continue
                conn.execute(
                    """
                    INSERT INTO prompts (prompt_text, intent_type, seed_query, source)
                    VALUES (?, ?, ?, 'gsc_derived')
                    ON CONFLICT(prompt_text) DO NOTHING
                    """,
                    (
                        ptxt,
                        str(item.get("intent_type") or "evaluation"),
                        str(item.get("seed_query") or ""),
                    ),
                )
                row = conn.execute("SELECT * FROM prompts WHERE prompt_text = ?", (ptxt,)).fetchone()
                if row:
                    saved.append(dict(row))

    return {"generated": generated, "saved_count": len(saved)}
