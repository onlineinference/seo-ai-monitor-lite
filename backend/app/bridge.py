from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

import numpy as np
from openai import AsyncOpenAI

from app.config import get_settings
from app.db import get_brand_profile, get_conn, jloads
from app.gsc import get_gsc_data_mode

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "best", "by", "for", "from",
    "how", "in", "is", "it", "of", "on", "or", "that", "the", "to", "top",
    "vs", "what", "which", "with", "your",
}

CANNIBALIZATION_MIN_IMPRESSIONS = 100
CANNIBALIZATION_MAX_POS_SLIP = 1.5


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


def _load_embedding_vectors() -> dict[str, np.ndarray]:
    """Loads cached float32 vectors from text_embeddings in <1ms without JSON parsing."""
    with get_conn() as conn:
        rows = conn.execute("SELECT normalized_text, vector_blob FROM text_embeddings").fetchall()
    out: dict[str, np.ndarray] = {}
    for r in rows:
        blob = r["vector_blob"]
        if blob:
            arr = np.frombuffer(blob, dtype=np.float32)
            norm = float(np.linalg.norm(arr))
            if norm > 0:
                out[str(r["normalized_text"])] = arr / norm
    return out


async def ensure_semantic_embeddings(max_gsc_queries: int = 250) -> int:
    """Embeds top GSC queries + tracked prompts + observed ChatGPT fan-out strings into text_embeddings."""
    settings = get_settings()
    if not settings.openai_api_key:
        return 0

    with get_conn() as conn:
        existing = {
            str(r["normalized_text"])
            for r in conn.execute("SELECT normalized_text FROM text_embeddings").fetchall()
        }
        gsc_rows = conn.execute(
            """
            SELECT query, normalized_query, SUM(impressions) AS imps
            FROM gsc_rows
            GROUP BY normalized_query
            ORDER BY imps DESC
            LIMIT ?
            """,
            (max_gsc_queries,),
        ).fetchall()
        prompt_rows = conn.execute("SELECT prompt_text, seed_query FROM prompts").fetchall()
        fanout_rows = conn.execute(
            "SELECT fanout_queries_json FROM prompt_runs WHERE fanout_queries_json != '[]'"
        ).fetchall()

    candidates: dict[str, str] = {}
    for r in gsc_rows:
        nq = str(r["normalized_query"]).strip()
        if nq and nq not in existing:
            candidates[nq] = str(r["query"]).strip()
    for p in prompt_rows:
        for raw_t in (p["prompt_text"], p["seed_query"]):
            s = str(raw_t or "").strip()
            if s and s.lower() not in existing:
                candidates[s.lower()] = s
    for fr in fanout_rows:
        for fq in jloads(fr["fanout_queries_json"], []):
            s = str(fq or "").strip()
            if s and s.lower() not in existing:
                candidates[s.lower()] = s

    if not candidates:
        return 0

    all_items = list(candidates.items())[:1000]
    total_inserted = 0
    try:
        client = AsyncOpenAI(api_key=settings.openai_api_key)
        for offset in range(0, len(all_items), 200):
            batch = all_items[offset : offset + 200]
            resp = await client.embeddings.create(
                model="text-embedding-3-small",
                input=[orig for _, orig in batch],
            )
            inserts = [
                (norm_k, np.asarray(emb_item.embedding, dtype=np.float32).tobytes())
                for (norm_k, _), emb_item in zip(batch, resp.data)
            ]
            with get_conn() as conn:
                conn.executemany(
                    """
                    INSERT INTO text_embeddings (normalized_text, vector_blob, updated_at)
                    VALUES (?, ?, datetime('now'))
                    ON CONFLICT(normalized_text) DO UPDATE SET
                        vector_blob = excluded.vector_blob,
                        updated_at = datetime('now')
                    """,
                    inserts,
                )
            total_inserted += len(inserts)
        return total_inserted
    except Exception:
        return total_inserted


def _load_aggregated_gsc_queries() -> list[dict[str, Any]]:
    with get_conn() as conn:
        distinct_dates = [
            str(r["date"])
            for r in conn.execute(
                "SELECT DISTINCT date FROM gsc_rows ORDER BY date ASC"
            ).fetchall()
        ]
        mid_date = (
            distinct_dates[len(distinct_dates) // 2 - 1]
            if len(distinct_dates) >= 2
            else ""
        )

        rows = conn.execute(
            """
            SELECT
                g.query,
                g.normalized_query,
                SUM(g.clicks) AS clicks,
                SUM(g.impressions) AS impressions,
                SUM(g.position * g.impressions) / NULLIF(SUM(g.impressions), 0) AS weighted_pos,
                AVG(g.position) AS fallback_pos,
                (
                    SELECT g2.canonical_url
                    FROM gsc_rows g2
                    WHERE g2.normalized_query = g.normalized_query AND g2.canonical_url != ''
                    GROUP BY g2.canonical_url
                    ORDER BY SUM(g2.impressions) DESC
                    LIMIT 1
                ) AS top_page,
                SUM(CASE WHEN ? != '' AND g.date <= ? THEN g.clicks ELSE 0 END) AS prev_clicks,
                SUM(CASE WHEN ? != '' AND g.date <= ? THEN g.impressions ELSE 0 END) AS prev_imps,
                SUM(CASE WHEN ? != '' AND g.date <= ? THEN g.position * g.impressions ELSE 0 END) AS prev_pos_num,
                SUM(CASE WHEN ? != '' AND g.date > ? THEN g.clicks ELSE 0 END) AS curr_clicks,
                SUM(CASE WHEN ? != '' AND g.date > ? THEN g.impressions ELSE 0 END) AS curr_imps,
                SUM(CASE WHEN ? != '' AND g.date > ? THEN g.position * g.impressions ELSE 0 END) AS curr_pos_num,
                ks.has_ai_overview,
                ks.aio_brand_cited,
                ks.aio_brand_mentioned,
                ks.brand_organic_position,
                ks.top_organic_domains_json,
                ks.paa_questions_json,
                ks.related_searches_json,
                ks.autocomplete_json,
                ks.serp_features_json
            FROM gsc_rows g
            LEFT JOIN keyword_signals ks ON ks.normalized_query = g.normalized_query
            GROUP BY g.normalized_query
            ORDER BY impressions DESC
            """,
            (
                mid_date, mid_date,
                mid_date, mid_date,
                mid_date, mid_date,
                mid_date, mid_date,
                mid_date, mid_date,
                mid_date, mid_date,
            ),
        ).fetchall()

    out: list[dict[str, Any]] = []
    for r in rows:
        clicks = int(r["clicks"] or 0)
        imps = int(r["impressions"] or 0)
        ctr = round(clicks / imps, 4) if imps > 0 else 0.0
        w_pos = r["weighted_pos"] if r["weighted_pos"] is not None else r["fallback_pos"]

        prev_imps = int(r["prev_imps"] or 0)
        curr_imps = int(r["curr_imps"] or 0)
        prev_ctr = (int(r["prev_clicks"] or 0) / prev_imps) if prev_imps > 0 else None
        curr_ctr = (int(r["curr_clicks"] or 0) / curr_imps) if curr_imps > 0 else None
        prev_pos = (float(r["prev_pos_num"] or 0.0) / prev_imps) if prev_imps > 0 else None
        curr_pos = (float(r["curr_pos_num"] or 0.0) / curr_imps) if curr_imps > 0 else None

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
                "avg_position": round(float(w_pos or 0.0), 1),
                "prev_impressions": prev_imps,
                "curr_impressions": curr_imps,
                "prev_ctr": round(prev_ctr, 4) if prev_ctr is not None else None,
                "curr_ctr": round(curr_ctr, 4) if curr_ctr is not None else None,
                "prev_position": round(prev_pos, 1) if prev_pos is not None else None,
                "curr_position": round(curr_pos, 1) if curr_pos is not None else None,
                "ctr_delta_pct": ctr_delta_pct,
                "has_ai_overview": bool(r["has_ai_overview"]) if r["has_ai_overview"] is not None else None,
                "aio_brand_cited": bool(r["aio_brand_cited"]) if r["aio_brand_cited"] is not None else None,
                "aio_brand_mentioned": bool(r["aio_brand_mentioned"]) if r["aio_brand_mentioned"] is not None else None,
                "brand_organic_position": r["brand_organic_position"],
                "top_organic_domains": jloads(r["top_organic_domains_json"], []),
                "paa_questions": jloads(r["paa_questions_json"], []),
                "related_searches": jloads(r["related_searches_json"], []),
                "autocomplete": jloads(r["autocomplete_json"], []),
                "serp_features": jloads(r["serp_features_json"], []),
            }
        )
    return out


def match_text_to_gsc(
    target_text: str,
    gsc_queries: list[dict[str, Any]],
    vec_map: dict[str, np.ndarray] | None = None,
    min_token_score: float = 0.48,
    min_embedding_score: float = 0.78,
) -> dict[str, Any] | None:
    """Matches a fan-out search query or prompt to the closest GSC query via exact, unit-normalized cosine, or token overlap."""
    if not target_text.strip() or not gsc_queries:
        return None
    norm = target_text.strip().lower()

    for g in gsc_queries:
        if g["normalized_query"] == norm:
            return {**g, "similarity": 1.0, "match_method": "exact"}

    t_vec = vec_map.get(norm) if vec_map else None
    best_item: dict[str, Any] | None = None
    best_score = 0.0
    best_method = "token"

    for g in gsc_queries:
        gnorm = g["normalized_query"]
        tok_sim = _token_similarity(norm, gnorm)
        cand_ok = tok_sim >= min_token_score
        score = tok_sim if cand_ok else 0.0
        method = "token"

        if t_vec is not None and vec_map is not None:
            g_vec = vec_map.get(gnorm)
            if g_vec is not None and g_vec.shape == t_vec.shape:
                cos_sim = float(np.dot(t_vec, g_vec))
                if cos_sim >= min_embedding_score and cos_sim > score:
                    score = round(cos_sim, 4)
                    method = "embedding"
                    cand_ok = True

        if cand_ok and score > best_score:
            best_score = score
            best_item = g
            best_method = method

    if best_item is not None:
        return {
            **best_item,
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
            "queried_text": str(r["queried_text"] or ""),
            "raw_markdown": str(r["raw_markdown"]),
            "has_surface_answer": bool(r["has_surface_answer"]),
            "brand_mentioned": bool(r["brand_mentioned"]),
            "brand_rank": r["brand_rank"],
            "explicit_list_rank": r["explicit_list_rank"],
            "mention_order": r["mention_order"],
            "competitor_mention_count": int(r["competitor_mention_count"] or 0),
            "rank_display": r["rank_display"],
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
    vec_map = _load_embedding_vectors()
    latest_map = _latest_runs_by_prompt()

    with get_conn() as conn:
        prompt_rows = conn.execute("SELECT * FROM prompts ORDER BY id DESC").fetchall()

    items: list[dict[str, Any]] = []
    surface_totals = {
        s: {"runs": 0, "answered": 0, "mentioned": 0, "cited": 0}
        for s in ("ai_overview", "ai_mode", "chatgpt")
    }

    for p in prompt_rows:
        pid = int(p["id"])
        p_surfaces = latest_map.get(pid, {})
        seed_or_text = str(p["seed_query"] or p["prompt_text"])
        matched_gsc = match_text_to_gsc(seed_or_text, gsc_queries, vec_map)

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
                "queried_text": run["queried_text"],
                "brand_mentioned": run["brand_mentioned"],
                "brand_rank": run["brand_rank"],
                "rank_display": run["rank_display"],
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
                        "match_method": matched_gsc["match_method"],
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
    vec_map = _load_embedding_vectors()
    latest_map = _latest_runs_by_prompt()

    with get_conn() as conn:
        prow = conn.execute("SELECT * FROM prompts WHERE id = ?", (prompt_id,)).fetchone()
    if not prow:
        raise ValueError(f"Prompt {prompt_id} not found")

    surfaces_detail = latest_map.get(prompt_id, {})
    for run in surfaces_detail.values():
        enriched_fanouts: list[dict[str, Any]] = []
        for fq in run.get("fanout_queries") or []:
            m = match_text_to_gsc(str(fq), gsc_queries, vec_map)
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
                            "match_method": m["match_method"],
                        }
                        if m
                        else None
                    ),
                }
            )
        run["fanout_details"] = enriched_fanouts

    matched_gsc = match_text_to_gsc(
        str(prow["seed_query"] or prow["prompt_text"]), gsc_queries, vec_map
    )
    return {
        "id": int(prow["id"]),
        "prompt_text": str(prow["prompt_text"]),
        "intent_type": str(prow["intent_type"]),
        "seed_query": str(prow["seed_query"]),
        "source": str(prow["source"]),
        "matched_gsc": matched_gsc,
        "surfaces": surfaces_detail,
    }


def _build_full_bridge_data(search: str | None = None) -> dict[str, Any]:
    data_mode = get_gsc_data_mode()
    gsc_queries = _load_aggregated_gsc_queries()
    vec_map = _load_embedding_vectors()
    latest_map = _latest_runs_by_prompt()

    with get_conn() as conn:
        prompt_rows = conn.execute("SELECT * FROM prompts").fetchall()
        page_rows = conn.execute(
            """
            SELECT
                canonical_url,
                SUM(clicks) AS clicks,
                SUM(impressions) AS impressions,
                COALESCE(
                    SUM(position * impressions) / NULLIF(SUM(impressions), 0),
                    AVG(position)
                ) AS avg_position,
                (
                    SELECT g2.query
                    FROM gsc_rows g2
                    WHERE g2.canonical_url = gsc_rows.canonical_url
                    GROUP BY g2.query
                    ORDER BY SUM(g2.impressions) DESC
                    LIMIT 1
                ) AS top_query
            FROM gsc_rows
            WHERE canonical_url != ''
            GROUP BY canonical_url
            ORDER BY impressions DESC
            """
        ).fetchall()

    citations_by_url: dict[str, set[str]] = {}
    citation_count_by_url: dict[str, int] = {}
    fanout_matches: list[dict[str, Any]] = []
    fanout_hits_by_gsc: dict[str, int] = {}
    prompts_by_gsc: dict[str, list[str]] = {}

    prompt_text_by_id = {int(p["id"]): str(p["prompt_text"]) for p in prompt_rows}

    for p in prompt_rows:
        ptxt = str(p["prompt_text"])
        m_prompt = match_text_to_gsc(str(p["seed_query"] or ptxt), gsc_queries, vec_map)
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
                m = match_text_to_gsc(fq_str, gsc_queries, vec_map)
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
                        "match_method": m["match_method"] if m else None,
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
        item = dict(g)
        item["mapped_prompts"] = prompts_by_gsc.get(g["normalized_query"], [])
        item["fanout_hit_count"] = fanout_hits_by_gsc.get(g["normalized_query"], 0)
        enriched_queries.append(item)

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
        "data_mode": data_mode,
        "queries": enriched_queries,
        "pages": pages,
        "fanout_matches": fanout_matches,
    }


def get_keyword_bridge(search: str | None = None, limit: int = 200) -> dict[str, Any]:
    full = _build_full_bridge_data(search=search)
    return {
        "data_mode": full["data_mode"],
        "total_queries": len(full["queries"]),
        "total_pages": len(full["pages"]),
        "queries": full["queries"][:limit],
        "pages": full["pages"][:limit],
        "fanout_matches": full["fanout_matches"],
    }


def compute_opportunities() -> list[dict[str, Any]]:
    """Computes opportunities across ALL un-truncated GSC queries, pages, and fan-out matches."""
    bridge = _build_full_bridge_data()
    latest_map = _latest_runs_by_prompt()
    opportunities: list[dict[str, Any]] = []

    # 1. Position-controlled CTR Drop / AIO Cannibalization
    for q in bridge["queries"]:
        delta = q.get("ctr_delta_pct")
        prev_imps = q.get("prev_impressions") or 0
        curr_imps = q.get("curr_impressions") or 0
        prev_pos = q.get("prev_position")
        curr_pos = q.get("curr_position")

        if (
            delta is None
            or delta > -20.0
            or prev_imps < CANNIBALIZATION_MIN_IMPRESSIONS
            or curr_imps < max(CANNIBALIZATION_MIN_IMPRESSIONS, int(prev_imps * 0.85))
            or prev_pos is None
            or curr_pos is None
            or (curr_pos - prev_pos) > CANNIBALIZATION_MAX_POS_SLIP
        ):
            continue

        # If live SERP check already proved NO AI Overview is present, do not attribute to AIO
        if q["has_ai_overview"] is False:
            continue

        if q["has_ai_overview"] is True:
            opp_type = "aio_ctr_cannibalization"
            cite_status = (
                "Confirmed AI Overview active — your domain IS cited in reference cards"
                if q["aio_brand_cited"]
                else (
                    "Confirmed AI Overview active — brand mentioned in text, but 0 cited links"
                    if q.get("aio_brand_mentioned")
                    else "Confirmed AI Overview active — your brand is NOT cited"
                )
            )
            title = f"Confirmed AIO CTR Cannibalization ({delta}% CTR) on \"{q['query']}\""
        else:
            opp_type = "suspected_zero_click_drop"
            cite_status = "SERP not checked yet — click Signals in Tab 2 to verify AI Overview presence"
            title = f"Suspected Zero-Click CTR Drop ({delta}% CTR) on \"{q['query']}\""

        opportunities.append(
            {
                "type": opp_type,
                "priority": min(98, int(68 + abs(delta) * 0.35 + min(18, q["impressions"] / 200))),
                "title": title,
                "summary": (
                    f"Impressions held ({prev_imps:,} -> {curr_imps:,}) and impression-weighted position stayed stable "
                    f"({prev_pos} -> {curr_pos}), while CTR fell from {(q['prev_ctr'] or 0)*100:.1f}% to {(q['curr_ctr'] or 0)*100:.1f}%. "
                    f"{cite_status}."
                ),
                "action": (
                    f"Structure concise 40–60 word direct answers and comparison tables on {q['top_page'] or 'the ranking page'} "
                    f"to win the AI Overview citation card, and track buyer follow-up prompts."
                ),
                "metric_badge": f"{delta}% CTR · Pos {curr_pos}",
                "query": q["query"],
                "url": q["top_page"],
            }
        )

    # 2. Striking-Distance GSC Queries Feeding Observed Search Fan-Out
    seen_fanout_gsc: set[str] = set()
    for fm in bridge["fanout_matches"]:
        mq = fm.get("matched_gsc_query")
        pos = fm.get("gsc_position")
        imps = fm.get("gsc_impressions") or 0
        if mq and mq not in seen_fanout_gsc and pos and 3.2 <= float(pos) <= 22.0 and imps >= 50:
            seen_fanout_gsc.add(mq)
            opportunities.append(
                {
                    "type": "striking_distance_fanout",
                    "priority": min(95, int(62 + min(26, imps / 120))),
                    "title": f"OpenAI web_search ran \"{fm['fanout_query']}\" — you rank Pos {pos} on \"{mq}\"",
                    "summary": (
                        f"When answering \"{fm['prompt_text']}\", OpenAI's web_search tool executed a query matching your GSC keyword "
                        f"\"{mq}\" ({imps:,} impressions, weighted pos {pos}, {fm['match_method']} match)."
                    ),
                    "action": (
                        f"Lifting \"{mq}\" from position {pos} into the Top 3 directly improves retrieval odds for grounded AI answers."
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
        if pg["impressions"] >= 200 and 0 < pg["avg_position"] <= 12.0 and pg["total_ai_citations"] == 0:
            lead_q = f" led by \"{pg['top_query']}\"" if pg["top_query"] else ""
            opportunities.append(
                {
                    "type": "high_seo_zero_ai_page",
                    "priority": min(92, int(54 + min(30, pg["impressions"] / 150))),
                    "title": f"High-SEO / Zero-AI-Citation Page: {pg['canonical_url']}",
                    "summary": (
                        f"Earns {pg['impressions']:,} GSC impressions ({pg['clicks']:,} clicks, weighted pos {pg['avg_position']})"
                        f"{lead_q}, yet received 0 owned citations across AI Overviews, AI Mode, and OpenAI web_search"
                        + (f" while AI cited {rival_hint}." if rival_hint else ".")
                    ),
                    "action": (
                        "Add extractable comparison tables, clear H2 question-and-answer blocks, and original data benchmarks so AI surfaces cite this URL."
                    ),
                    "metric_badge": f"{pg['impressions']:,} impr · 0 AI links",
                    "query": pg["top_query"],
                    "url": pg["canonical_url"],
                }
            )

    opportunities.sort(key=lambda x: x["priority"], reverse=True)
    return opportunities[:24]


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
                        "high-intent prompts real buyers ask Google AI Mode and ChatGPT, while preserving the exact `seed_query` "
                        "for Google AI Overview & organic SERP checks.\n"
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

    await ensure_semantic_embeddings()
    return {"generated": generated, "saved_count": len(saved)}


VALID_INTENTS = {"evaluation", "comparison", "best_for", "implementation"}


def infer_prompt_intent(text: str, default_intent: str = "evaluation") -> str:
    low = text.lower()
    if any(w in low for w in (" vs ", "versus", "compare", "stack up", "alternatives", "difference between")):
        return "comparison"
    if any(w in low for w in ("best ", "top ", "top-rated", "most reputable", "most trusted", "recommended", "who are the best", "which ")):
        return "best_for"
    if any(w in low for w in ("how do i", "how far in advance", "when do ", "how early", "tips on", "where do i even start", "what's the deal")):
        return "implementation"
    return default_intent if default_intent in VALID_INTENTS else "evaluation"


def parse_bulk_prompts_text(raw_text: str, default_intent: str = "evaluation") -> list[dict[str, str]]:
    """Parses either a CSV (prompt,seed_query,intent_type) or newline/pipe-delimited prompt lines."""
    cleaned = raw_text.lstrip("\ufeff").strip()
    if not cleaned:
        return []

    lines = [ln for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        return []

    first_lower = lines[0].strip().lower()
    # Check if input has a CSV header row
    has_csv_header = any(
        first_lower == h or first_lower.startswith(f"{h},") or f",{h}" in first_lower
        for h in ("prompt", "prompt_text", "prompts", "question")
    )

    parsed_items: list[dict[str, str]] = []
    if has_csv_header:
        reader = csv.DictReader(io.StringIO(cleaned))
        headers = {h.strip().lower(): h for h in (reader.fieldnames or []) if h}
        p_col = next((headers[c] for c in ("prompt", "prompt_text", "prompts", "question") if c in headers), None)
        s_col = next((headers[c] for c in ("seed_query", "seed", "keyword", "gsc_query", "query") if c in headers), None)
        i_col = next((headers[c] for c in ("intent_type", "intent", "category") if c in headers), None)
        if p_col:
            for row in reader:
                ptxt = " ".join(str(row.get(p_col) or "").split())
                if not ptxt:
                    continue
                seed = " ".join(str(row.get(s_col) or "").split()) if s_col else ""
                raw_intent = str(row.get(i_col) or "").strip().lower().replace(" ", "_") if i_col else ""
                intent = raw_intent if raw_intent in VALID_INTENTS else infer_prompt_intent(ptxt, default_intent)
                parsed_items.append({"prompt_text": ptxt, "seed_query": seed, "intent_type": intent})
            return parsed_items

    for raw_ln in lines:
        ln = raw_ln.strip()
        if not ln:
            continue
        if "|" in ln:
            parts = [p.strip() for p in ln.split("|")]
            ptxt = " ".join(parts[0].split())
            seed = " ".join(parts[1].split()) if len(parts) >= 2 else ""
            raw_intent = parts[2].lower().replace(" ", "_") if len(parts) >= 3 else ""
            intent = raw_intent if raw_intent in VALID_INTENTS else infer_prompt_intent(ptxt, default_intent)
        else:
            ptxt = " ".join(ln.split())
            seed = ""
            intent = infer_prompt_intent(ptxt, default_intent)
        if ptxt:
            parsed_items.append({"prompt_text": ptxt, "seed_query": seed, "intent_type": intent})

    return parsed_items


async def bulk_upsert_prompts(
    items: list[dict[str, Any]],
    *,
    default_intent: str = "evaluation",
    source: str = "bulk",
) -> dict[str, Any]:
    if len(items) > 1000:
        raise ValueError("Bulk import is capped at 1,000 prompts per batch.")

    deduped: list[tuple[str, str, str, str]] = []
    seen_lower: set[str] = set()
    for item in items:
        ptxt = " ".join(str(item.get("prompt_text") or "").split())
        if not ptxt:
            continue
        key = ptxt.lower()
        if key in seen_lower:
            continue
        seen_lower.add(key)
        seed = " ".join(str(item.get("seed_query") or "").split())
        raw_intent = str(item.get("intent_type") or "").strip().lower().replace(" ", "_")
        intent = raw_intent if raw_intent in VALID_INTENTS else infer_prompt_intent(ptxt, default_intent)
        deduped.append((ptxt, intent, seed, source))

    if not deduped:
        raise ValueError("No valid prompts found to import.")

    with get_conn() as conn:
        before_cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM prompts").fetchone()["cnt"])
        conn.executemany(
            """
            INSERT INTO prompts (prompt_text, intent_type, seed_query, source)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(prompt_text) DO UPDATE SET
                intent_type = excluded.intent_type,
                seed_query = CASE WHEN excluded.seed_query != '' THEN excluded.seed_query ELSE prompts.seed_query END
            """,
            deduped,
        )
        after_cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM prompts").fetchone()["cnt"])

    await ensure_semantic_embeddings()
    newly_added = max(0, after_cnt - before_cnt)
    return {
        "submitted_count": len(items),
        "unique_processed": len(deduped),
        "newly_added": newly_added,
        "updated_or_existing": len(deduped) - newly_added,
        "total_prompts": after_cnt,
    }
