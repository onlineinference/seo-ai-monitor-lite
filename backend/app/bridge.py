from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import math
import re
from collections import Counter
from datetime import date, timedelta
from typing import Any

import numpy as np
from openai import AsyncOpenAI

from app.config import get_settings, redact_secrets
from app.db import get_active_calibration, get_brand_profile, get_conn, jloads
from app.gsc import get_gsc_data_mode
from app.weave_ops import (
    ensure_bridge_trace_logged,
    load_annotations_lookup,
    make_bridge_target_key,
)

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "best", "by", "for", "from",
    "how", "in", "is", "it", "of", "on", "or", "that", "the", "to", "top",
    "vs", "what", "which", "with", "your",
}

# Generic SERP/authority modifier words frequently appended by AI search fan-outs
# ("official tourism", "official visitor guide", "lodging options/types") so they
# don't outrank genuine topical entities (e.g. "kayaking", "hotels") on exact ties.
SEARCH_MODIFIER_TOKENS = {
    "guide", "guides", "info", "information", "official", "options", "overview",
    "page", "recommendations", "resources", "site", "tips", "tourism", "types",
    "visitor", "visitors", "website",
}

CANNIBALIZATION_MIN_IMPRESSIONS = 100
CANNIBALIZATION_MAX_POS_SLIP = 1.5
VALID_INTENTS = {"evaluation", "comparison", "best_for", "implementation"}


def _content_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    filtered = {w for w in words if len(w) > 1 and w not in STOPWORDS}
    return filtered or set(words)


def _token_similarity_sets(ta: set[str], tb: set[str]) -> float:
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    if inter == 0:
        return 0.0
    union = len(ta | tb)
    jaccard = inter / union if union else 0.0
    containment = inter / min(len(ta), len(tb))
    return round(0.55 * jaccard + 0.45 * containment, 4)


def _token_similarity(a: str, b: str) -> float:
    return _token_similarity_sets(_content_tokens(a), _content_tokens(b))


logger = logging.getLogger(__name__)

# Safety bound on how many GSC queries get a vector (highest impressions first). Each vector
# costs roughly 8 KB on disk and 12 KB in memory, so this keeps a very large property from
# exhausting a small container. Coverage against this bound is reported by get_embedding_status().
EMBED_MAX_GSC_QUERIES = 20_000
EMBED_BATCH_SIZE = 250
EMBED_CONCURRENCY = 4
_EMBED_LAST_ERROR = ""

_EMBED_CACHE: tuple[tuple[Any, ...], dict[str, np.ndarray]] | None = None
_PAIR_MAP_CACHE: tuple[
    tuple[Any, ...],
    tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]],
] | None = None
_GSC_QUERY_CACHE: tuple[tuple[Any, ...], list[dict[str, Any]]] | None = None
_GSC_PAGE_CACHE: tuple[tuple[Any, ...], list[dict[str, Any]]] | None = None
_BRIDGE_FULL_CACHE: tuple[tuple[Any, ...], dict[str, Any]] | None = None


def _full_bridge_stamp() -> tuple[Any, ...]:
    g_stamp = _gsc_data_stamp()
    cal = get_active_calibration()
    with get_conn() as conn:
        p_row = conn.execute("SELECT COUNT(*) AS c, MAX(id) AS m FROM prompts").fetchone()
        r_row = conn.execute("SELECT COUNT(*) AS c, MAX(id) AS m FROM prompt_runs").fetchone()
        a_row = conn.execute(
            "SELECT COUNT(*) AS c, MAX(updated_at) AS m FROM human_annotations"
        ).fetchone()
        t_row = conn.execute("SELECT COUNT(*) AS c FROM bridge_match_traces").fetchone()
        b_row = conn.execute("SELECT updated_at FROM brand_profile WHERE id = 1").fetchone()
        # Matches depend on stored vectors, so newly embedded texts must invalidate the rollup
        e_row = conn.execute(
            "SELECT COUNT(*) AS c, MAX(updated_at) AS m FROM text_embeddings"
        ).fetchone()
    return (
        g_stamp,
        int(p_row["c"] or 0),
        int(p_row["m"] or 0),
        int(r_row["c"] or 0),
        int(r_row["m"] or 0),
        int(a_row["c"] or 0),
        str(a_row["m"] or ""),
        int(t_row["c"] or 0),
        int(cal["version_id"]),
        float(cal["min_embedding_score"]),
        float(cal["min_token_score"]),
        float(cal["embedding_veto_floor"]),
        str(b_row["updated_at"] if b_row else ""),
        int(e_row["c"] or 0),
        str(e_row["m"] or ""),
    )


def _gsc_data_stamp() -> tuple[Any, ...]:
    db_file = str(get_settings().resolved_sqlite_path())
    with get_conn() as conn:
        g_row = conn.execute(
            "SELECT COUNT(*) AS c, MAX(rowid) AS m, COALESCE(SUM(impressions), 0) AS si FROM gsc_rows"
        ).fetchone()
        gq_row = conn.execute(
            "SELECT COUNT(*) AS c, COALESCE(SUM(impressions), 0) AS si FROM gsc_query_rows"
        ).fetchone()
        ks_row = conn.execute(
            "SELECT COUNT(*) AS c, MAX(updated_at) AS m FROM keyword_signals"
        ).fetchone()
    return (
        db_file,
        int(g_row["c"] or 0),
        int(g_row["m"] or 0),
        int(g_row["si"] or 0),
        int(gq_row["c"] or 0),
        int(gq_row["si"] or 0),
        int(ks_row["c"] or 0),
        str(ks_row["m"] or ""),
    )


def _load_embedding_vectors() -> dict[str, np.ndarray]:
    """Loads cached unit-normalized float32 vectors from text_embeddings in <2ms."""
    global _EMBED_CACHE
    db_file = str(get_settings().resolved_sqlite_path())
    with get_conn() as conn:
        st_row = conn.execute(
            "SELECT COUNT(*) AS c, MAX(updated_at) AS m FROM text_embeddings"
        ).fetchone()
        stamp = (db_file, int(st_row["c"] or 0), str(st_row["m"] or ""))
        if _EMBED_CACHE is not None and _EMBED_CACHE[0] == stamp:
            return _EMBED_CACHE[1]
        rows = conn.execute("SELECT normalized_text, vector_blob FROM text_embeddings").fetchall()
    out: dict[str, np.ndarray] = {}
    for r in rows:
        blob = r["vector_blob"]
        if blob:
            arr = np.frombuffer(blob, dtype=np.float32)
            norm = float(np.linalg.norm(arr))
            if norm > 0:
                out[str(r["normalized_text"])] = arr / norm
    _EMBED_CACHE = (stamp, out)
    return out


def compute_pair_embedding_cosine(text_a: str, text_b: str) -> float | None:
    na = text_a.strip().lower()
    nb = text_b.strip().lower()
    if not na or not nb:
        return None
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT normalized_text, vector_blob FROM text_embeddings WHERE normalized_text IN (?, ?)",
            (na, nb),
        ).fetchall()
    vecs: dict[str, np.ndarray] = {}
    for r in rows:
        blob = r["vector_blob"]
        if blob:
            arr = np.frombuffer(blob, dtype=np.float32)
            norm = float(np.linalg.norm(arr))
            if norm > 0:
                vecs[str(r["normalized_text"])] = arr / norm
    va = vecs.get(na)
    vb = vecs.get(nb)
    if va is not None and vb is not None and va.shape[0] == vb.shape[0]:
        return round(float(np.dot(va, vb)), 4)
    return None


def get_embedding_status() -> dict[str, Any]:
    """How many distinct GSC queries have a stored vector, plus the last embedding failure."""
    with get_conn() as conn:
        total = conn.execute(
            "SELECT COUNT(DISTINCT normalized_query) AS c FROM gsc_rows WHERE normalized_query != ''"
        ).fetchone()["c"]
        embedded = conn.execute(
            """
            SELECT COUNT(*) AS c FROM text_embeddings t
            WHERE EXISTS (SELECT 1 FROM gsc_rows g WHERE g.normalized_query = t.normalized_text)
            """
        ).fetchone()["c"]
    return {
        "gsc_queries_total": int(total or 0),
        "gsc_queries_embedded": int(embedded or 0),
        "gsc_query_limit": EMBED_MAX_GSC_QUERIES,
        "last_error": _EMBED_LAST_ERROR,
    }


async def ensure_semantic_embeddings(max_gsc_queries: int = EMBED_MAX_GSC_QUERIES) -> int:
    """Embeds GSC queries + tracked prompts + observed web_search fan-out strings into text_embeddings.

    Only texts without a stored vector are sent, so repeat calls are cheap and the next call
    after a failed batch picks up whatever is still missing. Failures do not raise, because
    callers run this after their own work has already succeeded; they are logged and reported
    through get_embedding_status() instead.
    """
    global _EMBED_LAST_ERROR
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
        _EMBED_LAST_ERROR = ""
        return 0

    all_items = list(candidates.items())
    batches = [
        all_items[offset : offset + EMBED_BATCH_SIZE]
        for offset in range(0, len(all_items), EMBED_BATCH_SIZE)
    ]
    client = AsyncOpenAI(api_key=settings.openai_api_key)
    slots = asyncio.Semaphore(EMBED_CONCURRENCY)

    async def _embed_batch(batch: list[tuple[str, str]]) -> int:
        async with slots:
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
        return len(inserts)

    # One failed batch must not discard the others, so collect outcomes instead of raising
    results = await asyncio.gather(*(_embed_batch(b) for b in batches), return_exceptions=True)
    total_inserted = sum(r for r in results if isinstance(r, int))
    failures = [r for r in results if isinstance(r, BaseException)]
    if failures:
        missed = len(all_items) - total_inserted
        _EMBED_LAST_ERROR = (
            f"{missed} of {len(all_items)} texts were not embedded: {redact_secrets(failures[0])}"
        )
        logger.warning("Embedding incomplete: %s", _EMBED_LAST_ERROR)
    else:
        _EMBED_LAST_ERROR = ""
    return total_inserted


# Period-over-period comparisons use the most recent N days against the N days before them,
# anchored on the latest synced date. N is half the synced span, capped here, and a whole
# number of weeks once there are two weeks on each side (so both periods hold the same mix of
# weekdays). Totals shown next to the comparison cover the same two periods and nothing older,
# however much history has accumulated.
COMPARISON_MAX_DAYS = 28


def get_comparison_window() -> dict[str, Any]:
    """The two periods every GSC total and period-over-period figure is computed over.

    Dates are inclusive ISO strings. With no data, or a single day of it, there is nothing to
    compare: days_per_period is 0 and prev_end is empty.
    """
    with get_conn() as conn:
        row = conn.execute("SELECT MIN(date) AS lo, MAX(date) AS hi FROM gsc_rows").fetchone()
    if not row or not row["hi"]:
        return {"start": "", "prev_end": "", "curr_start": "", "end": "", "days_per_period": 0}
    lo = date.fromisoformat(str(row["lo"])[:10])
    hi = date.fromisoformat(str(row["hi"])[:10])
    half = min(COMPARISON_MAX_DAYS, ((hi - lo).days + 1) // 2)
    if half >= 14:
        half -= half % 7
    if half < 1:
        return {
            "start": hi.isoformat(),
            "prev_end": "",
            "curr_start": hi.isoformat(),
            "end": hi.isoformat(),
            "days_per_period": 0,
        }
    curr_start = hi - timedelta(days=half - 1)
    return {
        "start": (hi - timedelta(days=2 * half - 1)).isoformat(),
        "prev_end": (curr_start - timedelta(days=1)).isoformat(),
        "curr_start": curr_start.isoformat(),
        "end": hi.isoformat(),
        "days_per_period": half,
    }


def get_query_metrics_source() -> str:
    """'property' when query totals come from the date x query sync, else 'page_rows'.

    'page_rows' means the property-level pull does not cover the current window (the demo
    project, or data synced before that pull existed), so query totals are summed from by-page
    rows and overstate impressions wherever two of the site's URLs showed for one search.

    The property-level rows are used only when they span every date the by-page rows have in
    the window. A shorter sync on top of older by-page rows covers just the recent part; using
    it would leave the earlier period with no query impressions at all, and every
    period-over-period figure would compare against zero.
    """
    win = get_comparison_window()
    if not win["end"]:
        return "page_rows"
    with get_conn() as conn:
        page_span = conn.execute(
            "SELECT MIN(date) AS lo, MAX(date) AS hi FROM gsc_rows WHERE date >= ? AND date <= ?",
            (win["start"], win["end"]),
        ).fetchone()
        query_span = conn.execute(
            "SELECT MIN(date) AS lo, MAX(date) AS hi FROM gsc_query_rows WHERE date >= ? AND date <= ?",
            (win["start"], win["end"]),
        ).fetchone()
    if not query_span["lo"] or not page_span["lo"]:
        return "page_rows"
    covers_window = query_span["lo"] <= page_span["lo"] and query_span["hi"] >= page_span["hi"]
    return "property" if covers_window else "page_rows"


def _load_query_page_pair_maps() -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, list[dict[str, Any]]],
]:
    """Single-pass aggregation of (normalized_query, canonical_url) pairs across gsc_rows."""
    global _PAIR_MAP_CACHE
    stamp = _gsc_data_stamp()
    if _PAIR_MAP_CACHE is not None and _PAIR_MAP_CACHE[0] == stamp:
        return _PAIR_MAP_CACHE[1]

    win = get_comparison_window()
    with get_conn() as conn:
        pair_rows = conn.execute(
            """
            SELECT
                normalized_query,
                MAX(query) AS query,
                canonical_url,
                SUM(clicks) AS clicks,
                SUM(impressions) AS impressions,
                COALESCE(
                    SUM(position * impressions) / NULLIF(SUM(impressions), 0),
                    AVG(position)
                ) AS weighted_pos
            FROM gsc_rows
            WHERE canonical_url != '' AND date >= ? AND date <= ?
            GROUP BY normalized_query, canonical_url
            ORDER BY impressions DESC
            """,
            (win["start"], win["end"]),
        ).fetchall()

    pages_by_query: dict[str, list[dict[str, Any]]] = {}
    queries_by_page: dict[str, list[dict[str, Any]]] = {}

    for r in pair_rows:
        nq = str(r["normalized_query"])
        q = str(r["query"])
        cu = str(r["canonical_url"])
        clicks = int(r["clicks"] or 0)
        imps = int(r["impressions"] or 0)
        pos = round(float(r["weighted_pos"] or 0.0), 1)

        pages_by_query.setdefault(nq, []).append(
            {
                "canonical_url": cu,
                "clicks": clicks,
                "impressions": imps,
                "avg_position": pos,
            }
        )
        queries_by_page.setdefault(cu, []).append(
            {
                "query": q,
                "normalized_query": nq,
                "clicks": clicks,
                "impressions": imps,
                "avg_position": pos,
            }
        )

    _PAIR_MAP_CACHE = (stamp, (pages_by_query, queries_by_page))
    return pages_by_query, queries_by_page


def _load_aggregated_gsc_queries(
    pages_by_query: dict[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    global _GSC_QUERY_CACHE
    stamp = _gsc_data_stamp()
    if _GSC_QUERY_CACHE is not None and _GSC_QUERY_CACHE[0] == stamp:
        return _GSC_QUERY_CACHE[1]

    if pages_by_query is None:
        pages_by_query, _ = _load_query_page_pair_maps()

    win = get_comparison_window()
    # Query totals come from the property-level rows when they have been synced. Summing the
    # by-page rows instead counts one search once per URL of the site that appeared for it.
    source_table = "gsc_query_rows" if get_query_metrics_source() == "property" else "gsc_rows"
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT
                g.query,
                g.normalized_query,
                SUM(g.clicks) AS clicks,
                SUM(g.impressions) AS impressions,
                SUM(g.position * g.impressions) / NULLIF(SUM(g.impressions), 0) AS weighted_pos,
                AVG(g.position) AS fallback_pos,
                SUM(CASE WHEN :prev_end != '' AND g.date <= :prev_end THEN g.clicks ELSE 0 END) AS prev_clicks,
                SUM(CASE WHEN :prev_end != '' AND g.date <= :prev_end THEN g.impressions ELSE 0 END) AS prev_imps,
                SUM(CASE WHEN :prev_end != '' AND g.date <= :prev_end THEN g.position * g.impressions ELSE 0 END) AS prev_pos_num,
                SUM(CASE WHEN :prev_end != '' AND g.date > :prev_end THEN g.clicks ELSE 0 END) AS curr_clicks,
                SUM(CASE WHEN :prev_end != '' AND g.date > :prev_end THEN g.impressions ELSE 0 END) AS curr_imps,
                SUM(CASE WHEN :prev_end != '' AND g.date > :prev_end THEN g.position * g.impressions ELSE 0 END) AS curr_pos_num,
                ks.has_ai_overview,
                ks.aio_brand_cited,
                ks.aio_brand_mentioned,
                ks.brand_organic_position,
                ks.top_organic_domains_json,
                ks.paa_questions_json,
                ks.related_searches_json,
                ks.autocomplete_json,
                ks.serp_features_json
            FROM {source_table} g
            LEFT JOIN keyword_signals ks ON ks.normalized_query = g.normalized_query
            WHERE g.date >= :start AND g.date <= :end
            GROUP BY g.normalized_query
            ORDER BY impressions DESC
            """,
            {"prev_end": win["prev_end"], "start": win["start"], "end": win["end"]},
        ).fetchall()

    out: list[dict[str, Any]] = []
    for r in rows:
        nq = str(r["normalized_query"])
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

        q_pages = pages_by_query.get(nq, [])
        top_page = q_pages[0]["canonical_url"] if q_pages else ""

        out.append(
            {
                "query": str(r["query"]),
                "normalized_query": nq,
                "top_page": top_page,
                "gsc_pages": q_pages[:5],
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
    _GSC_QUERY_CACHE = (stamp, out)
    return out


def _load_aggregated_gsc_pages() -> list[dict[str, Any]]:
    global _GSC_PAGE_CACHE
    stamp = _gsc_data_stamp()
    if _GSC_PAGE_CACHE is not None and _GSC_PAGE_CACHE[0] == stamp:
        return _GSC_PAGE_CACHE[1]

    win = get_comparison_window()
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT
                canonical_url,
                SUM(clicks) AS clicks,
                SUM(impressions) AS impressions,
                COALESCE(
                    SUM(position * impressions) / NULLIF(SUM(impressions), 0),
                    AVG(position)
                ) AS avg_position,
                SUM(CASE WHEN :prev_end != '' AND date <= :prev_end THEN clicks ELSE 0 END) AS prev_clicks,
                SUM(CASE WHEN :prev_end != '' AND date <= :prev_end THEN impressions ELSE 0 END) AS prev_imps,
                SUM(CASE WHEN :prev_end != '' AND date > :prev_end THEN clicks ELSE 0 END) AS curr_clicks,
                SUM(CASE WHEN :prev_end != '' AND date > :prev_end THEN impressions ELSE 0 END) AS curr_imps
            FROM gsc_rows
            WHERE canonical_url != '' AND date >= :start AND date <= :end
            GROUP BY canonical_url
            ORDER BY impressions DESC
            """,
            {"prev_end": win["prev_end"], "start": win["start"], "end": win["end"]},
        ).fetchall()
    out = [dict(r) for r in rows]
    _GSC_PAGE_CACHE = (stamp, out)
    return out


class _GscMatchIndex:
    """Fast O(1) exact + vectorized embedding + inverted-token matcher across 10k+ GSC queries."""

    def __init__(
        self,
        gsc_queries: list[dict[str, Any]],
        vec_map: dict[str, np.ndarray] | None = None,
    ) -> None:
        self.gsc_queries = gsc_queries
        self.vec_map = vec_map or {}
        self.exact_map: dict[str, dict[str, Any]] = {}
        self.tokens_by_idx: list[set[str]] = []
        self.token_lens: list[int] = []
        self.inv_tokens: dict[str, list[int]] = {}

        emb_rows: list[np.ndarray] = []
        self.emb_query_indices: list[int] = []
        dim: int | None = None

        for idx, g in enumerate(gsc_queries):
            gnorm = g["normalized_query"]
            if gnorm not in self.exact_map:
                self.exact_map[gnorm] = g
            toks = _content_tokens(gnorm)
            self.tokens_by_idx.append(toks)
            self.token_lens.append(len(toks))
            for tok in toks:
                self.inv_tokens.setdefault(tok, []).append(idx)

            g_vec = self.vec_map.get(gnorm)
            if g_vec is not None:
                if dim is None:
                    dim = int(g_vec.shape[0])
                if g_vec.shape[0] == dim:
                    emb_rows.append(g_vec)
                    self.emb_query_indices.append(idx)

        self.emb_matrix: np.ndarray | None = (
            np.vstack(emb_rows) if emb_rows else None
        )
        n_docs = max(1, len(gsc_queries))
        self.token_idf: dict[str, float] = {
            tok: (
                1.0
                if tok in SEARCH_MODIFIER_TOKENS
                else math.log((n_docs + 1.0) / (len(idxs) + 1.0)) + 1.0
            )
            for tok, idxs in self.inv_tokens.items()
        }

        cal = get_active_calibration()
        self.default_min_token = float(cal.get("min_token_score", 0.48))
        self.default_min_emb = float(cal.get("min_embedding_score", 0.78))
        self.default_veto_floor = float(cal.get("embedding_veto_floor", 0.70))
        _, bridge_anns = load_annotations_lookup()
        self.suppressed_by_src: dict[str, set[str]] = {}
        for k, ann in bridge_anns.items():
            if ann.get("bridge_verdict") == "wrong_intent" and k.startswith("bridge:") and "::" in k:
                s_part, c_part = k[7:].split("::", 1)
                self.suppressed_by_src.setdefault(s_part, set()).add(c_part)
        self._memo: dict[tuple[str, float, float, float, bool], dict[str, Any] | None] = {}

    def match(
        self,
        target_text: str,
        *,
        min_token_score: float | None = None,
        min_embedding_score: float | None = None,
        embedding_veto_floor: float | None = None,
        ignore_blocklist: bool = False,
    ) -> dict[str, Any] | None:
        """Returns the best GSC query for target_text, or None.

        ignore_blocklist=True skips the pairs a human graded wrong_intent. Calibration uses it
        to measure what the thresholds decide on their own, since a blocked pair would
        otherwise look correctly rejected under every threshold.
        """
        if not target_text.strip() or not self.gsc_queries:
            return None
        norm = target_text.strip().lower()
        eff_tok = self.default_min_token if min_token_score is None else min_token_score
        eff_emb = self.default_min_emb if min_embedding_score is None else min_embedding_score
        eff_veto = self.default_veto_floor if embedding_veto_floor is None else embedding_veto_floor

        memo_key = (norm, eff_tok, eff_emb, eff_veto, ignore_blocklist)
        if memo_key in self._memo:
            return self._memo[memo_key]

        blocked_cands = None if ignore_blocklist else self.suppressed_by_src.get(norm)
        exact = self.exact_map.get(norm)
        if exact is not None:
            if not blocked_cands or exact["normalized_query"] not in blocked_cands:
                res = {**exact, "similarity": 1.0, "match_method": "exact"}
                self._memo[memo_key] = res
                return res

        best_idx: int | None = None
        best_score = 0.0
        best_idf = -1.0
        best_method = "token"
        t_vec = self.vec_map.get(norm)

        # 1. Fast integer-counted inverted token overlap with deterministic IDF + impressions tie-break
        t_toks = _content_tokens(norm)
        len_a = len(t_toks)
        if len_a > 0:
            overlap: Counter[int] = Counter()
            # Visit rarest domain tokens first so best_score reaches max early and prunes ubiquitous stems
            for tok in sorted(t_toks, key=lambda t: (-self.token_idf.get(t, 0.0), t)):
                idxs = self.inv_tokens.get(tok)
                if idxs:
                    overlap.update(idxs)

            for q_idx, inter in overlap.items():
                len_b = self.token_lens[q_idx]
                if len_b == 0:
                    continue
                min_len = len_a if len_a < len_b else len_b
                if 0.45 * (inter / min_len) + 0.55 * (inter / (len_a + len_b - inter)) < eff_tok:
                    continue
                tok_sim = round(
                    0.55 * (inter / (len_a + len_b - inter)) + 0.45 * (inter / min_len),
                    4,
                )
                if tok_sim < best_score:
                    continue
                cand_idf = -1.0
                if tok_sim == best_score and best_idx is not None:
                    if best_idf < 0.0:
                        best_idf = round(
                            sum(
                                self.token_idf.get(t, 1.0)
                                for t in (t_toks & self.tokens_by_idx[best_idx])
                            ),
                            4,
                        )
                    cand_idf = round(
                        sum(
                            self.token_idf.get(t, 1.0)
                            for t in (t_toks & self.tokens_by_idx[q_idx])
                        ),
                        4,
                    )
                    if (cand_idf, -q_idx) <= (best_idf, -best_idx):
                        continue
                cand_norm = self.gsc_queries[q_idx]["normalized_query"]
                if blocked_cands and cand_norm in blocked_cands:
                    continue
                if t_vec is not None:
                    g_vec = self.vec_map.get(cand_norm)
                    if (
                        g_vec is not None
                        and g_vec.shape[0] == t_vec.shape[0]
                        and float(np.dot(g_vec, t_vec)) < eff_veto
                    ):
                        continue
                if tok_sim > best_score:
                    best_score = tok_sim
                    best_idf = -1.0
                else:
                    best_idf = cand_idf
                best_idx = q_idx
                best_method = "token"

        # 2. Vectorized unit-cosine similarity across embedded GSC queries
        if (
            t_vec is not None
            and self.emb_matrix is not None
            and self.emb_matrix.shape[1] == t_vec.shape[0]
        ):
            sims = self.emb_matrix @ t_vec
            order = np.argsort(sims)[::-1]
            for pos_i in order[:5]:
                max_cos = float(sims[int(pos_i)])
                if max_cos < eff_emb or max_cos <= best_score:
                    break
                cand_q_idx = self.emb_query_indices[int(pos_i)]
                cand_norm = self.gsc_queries[cand_q_idx]["normalized_query"]
                if blocked_cands and cand_norm in blocked_cands:
                    continue
                best_score = round(max_cos, 4)
                best_idx = cand_q_idx
                best_method = "embedding"
                break

        if best_idx is not None:
            res = {
                **self.gsc_queries[best_idx],
                "similarity": round(best_score, 3),
                "match_method": best_method,
            }
            self._memo[memo_key] = res
            return res
        self._memo[memo_key] = None
        return None


def build_bridge_matcher() -> _GscMatchIndex:
    """The production matcher over the current GSC queries and stored embeddings."""
    return _GscMatchIndex(_load_aggregated_gsc_queries(), _load_embedding_vectors())


def predict_bridge_link(
    matcher: _GscMatchIndex,
    source_text: str,
    candidate_query: str,
    *,
    min_embedding_score: float,
    min_token_score: float,
    embedding_veto_floor: float,
) -> dict[str, Any]:
    """Whether the production matcher links source_text to candidate_query under these thresholds.

    This is the decision a human grade is compared against: the matcher picks one best GSC
    query per source, so the pair counts as accepted only when that pick is the candidate.
    Human wrong_intent blocks are ignored so the thresholds are judged on their own.
    """
    best = matcher.match(
        source_text,
        min_embedding_score=min_embedding_score,
        min_token_score=min_token_score,
        embedding_veto_floor=embedding_veto_floor,
        ignore_blocklist=True,
    )
    cand_norm = candidate_query.strip().lower()
    return {
        "accepted": best is not None and best["normalized_query"] == cand_norm,
        "matched_query": best["normalized_query"] if best else None,
        "match_method": best["match_method"] if best else "none",
        "score": float(best["similarity"]) if best else 0.0,
    }


def count_fanout_links(
    matcher: _GscMatchIndex,
    *,
    min_embedding_score: float,
    min_token_score: float,
    embedding_veto_floor: float,
) -> dict[str, int]:
    """How many distinct fan-out queries from the latest runs get linked to a GSC query.

    Lets a calibration run report what a threshold change does to the whole bridge, beyond
    the handful of graded pairs.
    """
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT pr.fanout_queries_json
            FROM prompt_runs pr
            JOIN (
                SELECT prompt_id, surface, MAX(id) AS max_id
                FROM prompt_runs
                GROUP BY prompt_id, surface
            ) latest ON latest.max_id = pr.id
            WHERE pr.fanout_queries_json != '[]'
            """
        ).fetchall()
    fanouts = {
        str(fq).strip().lower()
        for r in rows
        for fq in jloads(r["fanout_queries_json"], [])
        if str(fq or "").strip()
    }
    linked = sum(
        1
        for fq in fanouts
        if matcher.match(
            fq,
            min_embedding_score=min_embedding_score,
            min_token_score=min_token_score,
            embedding_veto_floor=embedding_veto_floor,
        )
        is not None
    )
    return {"fanouts": len(fanouts), "linked": linked}


def match_text_to_gsc(
    target_text: str,
    gsc_queries: list[dict[str, Any]],
    vec_map: dict[str, np.ndarray] | None = None,
    min_token_score: float | None = None,
    min_embedding_score: float | None = None,
) -> dict[str, Any] | None:
    """Matches a fan-out search query or prompt to the closest GSC query via exact, unit-normalized cosine, or token overlap."""
    return _GscMatchIndex(gsc_queries, vec_map).match(
        target_text,
        min_token_score=min_token_score,
        min_embedding_score=min_embedding_score,
    )


def _load_bridge_trace_lookup() -> dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT source_norm, normalized_query, weave_trace_url FROM bridge_match_traces WHERE weave_trace_url != '' ORDER BY scorer_version ASC"
        ).fetchall()
    out: dict[str, str] = {}
    for r in rows:
        out[make_bridge_target_key(str(r["source_norm"]), str(r["normalized_query"]))] = str(
            r["weave_trace_url"]
        )
    return out


def _latest_runs_by_prompt() -> dict[int, dict[str, dict[str, Any]]]:
    surface_ann_by_run, _ = load_annotations_lookup()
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
        rid = int(r["id"])
        ann = surface_ann_by_run.get(rid)
        model_framing = str(
            r["framing"] or ("neutral_mention" if r["brand_mentioned"] else "not_mentioned")
        )
        eff_framing = (
            str(ann["human_framing"])
            if ann and ann.get("human_framing")
            else model_framing
        )
        by_prompt.setdefault(pid, {})[str(r["surface"])] = {
            "id": rid,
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
            # A person's grade is the framing. The judge's label is kept alongside it.
            "framing": eff_framing,
            "model_framing": model_framing,
            "framing_rationale": str(r["framing_rationale"] or ""),
            # Judge passes per label; more than one key means the passes disagreed
            "framing_votes": jloads(r["framing_votes_json"], {}),
            "weave_call_id": str(r["weave_call_id"] or ""),
            "weave_trace_url": str(r["weave_trace_url"] or ""),
            "human_verified": bool(ann),
            "human_annotation": ann,
            "citations": jloads(r["citations_json"], []),
            "fanout_queries": jloads(r["fanout_queries_json"], []),
            "organic_top10": jloads(r["organic_top10_json"], []),
            "paa_questions": jloads(r["paa_questions_json"], []),
            "serp_features": jloads(r["serp_features_json"], []),
            "latency_ms": int(r["latency_ms"] or 0),
            "created_at": str(r["created_at"]),
        }
    return by_prompt


def _compact_prompt_surfaces(p_surfaces: dict[str, dict[str, Any]]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for s_name in ("ai_overview", "ai_mode", "chatgpt"):
        run = p_surfaces.get(s_name)
        if not run:
            continue
        compact[s_name] = {
            "has_surface_answer": run["has_surface_answer"],
            "brand_mentioned": run["brand_mentioned"],
            "brand_cited": run["brand_cited"],
            "rank_display": run["rank_display"],
            "brand_organic_position": run["brand_organic_position"],
            "framing": run.get("framing", "not_mentioned"),
            "human_verified": bool(run.get("human_verified")),
        }
    return compact


def list_prompts_matrix() -> dict[str, Any]:
    gsc_queries = _load_aggregated_gsc_queries()
    vec_map = _load_embedding_vectors()
    matcher = _GscMatchIndex(gsc_queries, vec_map)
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
        matched_gsc = matcher.match(seed_or_text)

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
                "id": run["id"],
                "has_surface_answer": run["has_surface_answer"],
                "queried_text": run["queried_text"],
                "brand_mentioned": run["brand_mentioned"],
                "brand_rank": run["brand_rank"],
                "rank_display": run["rank_display"],
                "brand_cited": run["brand_cited"],
                "brand_organic_position": run["brand_organic_position"],
                "framing": run["framing"],
                "human_verified": run["human_verified"],
                "weave_trace_url": run["weave_trace_url"],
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
                        "top_page": matched_gsc.get("top_page", ""),
                        "clicks": matched_gsc["clicks"],
                        "impressions": matched_gsc["impressions"],
                        "avg_position": matched_gsc["avg_position"],
                        "similarity": matched_gsc["similarity"],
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
    matcher = _GscMatchIndex(gsc_queries, vec_map)
    latest_map = _latest_runs_by_prompt()
    _, bridge_anns = load_annotations_lookup()
    bridge_traces = _load_bridge_trace_lookup()

    with get_conn() as conn:
        prow = conn.execute("SELECT * FROM prompts WHERE id = ?", (prompt_id,)).fetchone()
    if not prow:
        raise ValueError(f"Prompt {prompt_id} not found")

    surfaces_detail = latest_map.get(prompt_id, {})
    for run in surfaces_detail.values():
        enriched_fanouts: list[dict[str, Any]] = []
        for fq in run.get("fanout_queries") or []:
            fq_str = str(fq)
            m = matcher.match(fq_str)
            tkey = make_bridge_target_key(fq_str, m["normalized_query"]) if m else ""
            enriched_fanouts.append(
                {
                    "query_text": fq_str,
                    "matched_gsc": (
                        {
                            "query": m["query"],
                            "top_page": m.get("top_page", ""),
                            "clicks": m["clicks"],
                            "impressions": m["impressions"],
                            "avg_position": m["avg_position"],
                            "similarity": m["similarity"],
                            "match_method": m["match_method"],
                            "target_key": tkey,
                            "weave_trace_url": bridge_traces.get(tkey, ""),
                            "human_annotation": bridge_anns.get(tkey),
                        }
                        if m
                        else None
                    ),
                }
            )
        run["fanout_details"] = enriched_fanouts

    source_text = str(prow["seed_query"] or prow["prompt_text"])
    matched_gsc = matcher.match(source_text)
    if matched_gsc:
        pkey = make_bridge_target_key(source_text, matched_gsc["normalized_query"])
        matched_gsc = {
            **matched_gsc,
            "source_text": source_text,
            "target_key": pkey,
            "weave_trace_url": bridge_traces.get(pkey, ""),
            "human_annotation": bridge_anns.get(pkey),
        }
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
    global _BRIDGE_FULL_CACHE
    needle_check = (search or "").strip().lower()
    b_stamp = _full_bridge_stamp() if not needle_check else None
    if b_stamp is not None and _BRIDGE_FULL_CACHE is not None and _BRIDGE_FULL_CACHE[0] == b_stamp:
        return _BRIDGE_FULL_CACHE[1]

    data_mode = get_gsc_data_mode()
    pages_by_query, queries_by_page = _load_query_page_pair_maps()
    gsc_queries = _load_aggregated_gsc_queries(pages_by_query)
    vec_map = _load_embedding_vectors()
    matcher = _GscMatchIndex(gsc_queries, vec_map)
    latest_map = _latest_runs_by_prompt()
    _, bridge_anns = load_annotations_lookup()
    bridge_traces = _load_bridge_trace_lookup()

    brand = get_brand_profile()
    brand_phrases = [
        p.strip().lower()
        for p in [brand.get("name", ""), *(brand.get("aliases") or [])]
        if p and len(p.strip()) >= 3
    ]

    page_rows = _load_aggregated_gsc_pages()
    with get_conn() as conn:
        prompt_rows = conn.execute("SELECT * FROM prompts ORDER BY id DESC").fetchall()

    prompt_meta_by_id: dict[int, dict[str, Any]] = {}
    prompts_by_gsc: dict[str, list[dict[str, Any]]] = {}
    fanouts_by_gsc: dict[str, list[dict[str, Any]]] = {}
    fanout_matches: list[dict[str, Any]] = []

    # Per-page connection trackers
    citations_by_url: dict[str, set[str]] = {}
    citation_count_by_url: dict[str, int] = {}
    cited_prompts_by_url: dict[str, dict[int, set[str]]] = {}
    organic_prompts_by_url: dict[str, set[int]] = {}

    for p in prompt_rows:
        pid = int(p["id"])
        ptxt = str(p["prompt_text"])
        intent = str(p["intent_type"])
        seed_q = str(p["seed_query"])
        compact_surf = _compact_prompt_surfaces(latest_map.get(pid, {}))
        prompt_meta_by_id[pid] = {
            "prompt_id": pid,
            "prompt_text": ptxt,
            "intent_type": intent,
            "seed_query": seed_q,
            "surfaces": compact_surf,
        }

        source_text = seed_q or ptxt
        m_prompt = matcher.match(source_text)
        if m_prompt:
            pkey = make_bridge_target_key(source_text, m_prompt["normalized_query"])
            prompts_by_gsc.setdefault(m_prompt["normalized_query"], []).append(
                {
                    "prompt_id": pid,
                    "prompt_text": ptxt,
                    "intent_type": intent,
                    "seed_query": seed_q,
                    "source_text": source_text,
                    "match_method": m_prompt["match_method"],
                    "similarity": m_prompt["similarity"],
                    "target_key": pkey,
                    "weave_trace_url": bridge_traces.get(pkey, ""),
                    "human_annotation": bridge_anns.get(pkey),
                    "surfaces": compact_surf,
                }
            )

    for pid, surf_dict in latest_map.items():
        pmeta = prompt_meta_by_id.get(pid)
        ptxt = pmeta["prompt_text"] if pmeta else ""
        for s_name, run in surf_dict.items():
            for cit in run.get("citations") or []:
                cu = str(cit.get("canonical_url") or "")
                if cu:
                    citations_by_url.setdefault(cu, set()).add(s_name)
                    citation_count_by_url[cu] = citation_count_by_url.get(cu, 0) + 1
                    cited_prompts_by_url.setdefault(cu, {}).setdefault(pid, set()).add(s_name)

            for org in run.get("organic_top10") or []:
                ocu = str(org.get("canonical_url") or "")
                if ocu:
                    organic_prompts_by_url.setdefault(ocu, set()).add(pid)

            for fq in run.get("fanout_queries") or []:
                fq_str = str(fq)
                m = matcher.match(fq_str)
                if m:
                    fkey = make_bridge_target_key(fq_str, m["normalized_query"])
                    fanouts_by_gsc.setdefault(m["normalized_query"], []).append(
                        {
                            "fanout_query": fq_str,
                            "surface": s_name,
                            "prompt_id": pid,
                            "prompt_text": ptxt,
                            "match_method": m["match_method"],
                            "similarity": m["similarity"],
                            "target_key": fkey,
                            "weave_trace_url": bridge_traces.get(fkey, ""),
                            "human_annotation": bridge_anns.get(fkey),
                        }
                    )
                fanout_matches.append(
                    {
                        "fanout_query": fq_str,
                        "surface": s_name,
                        "prompt_id": pid,
                        "prompt_text": ptxt,
                        "matched_gsc_query": m["query"] if m else None,
                        "matched_gsc_top_page": m.get("top_page", "") if m else "",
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
        nq = g["normalized_query"]
        mapped_p = prompts_by_gsc.get(nq, [])
        mapped_f = fanouts_by_gsc.get(nq, [])

        if needle:
            prompt_hit = any(needle in mp["prompt_text"].lower() for mp in mapped_p)
            fanout_hit = any(needle in mf["fanout_query"].lower() for mf in mapped_f)
            if (
                needle not in nq
                and needle not in g["top_page"].lower()
                and not prompt_hit
                and not fanout_hit
            ):
                continue

        item = dict(g)
        item["mapped_prompts"] = mapped_p
        item["fanout_details"] = mapped_f
        item["fanout_hit_count"] = len(mapped_f)
        item["is_ai_connected"] = bool(mapped_p or mapped_f)
        enriched_queries.append(item)

    gsc_by_norm = {g["normalized_query"]: g for g in gsc_queries}
    connected_prompt_ids_across_pages: set[int] = set()

    # Roll up GSC Landing Pages with all connected GSC Search Queries, Prompts & Fan-Outs
    pages: list[dict[str, Any]] = []
    for pr in page_rows:
        cu = str(pr["canonical_url"])
        page_gsc_qs = queries_by_page.get(cu, [])
        top_q = page_gsc_qs[0]["query"] if page_gsc_qs else ""

        path_part = cu.split("://", 1)[-1].split("/", 1)
        leaf_segment = path_part[1].strip("/").split("/")[-1] if len(path_part) > 1 and path_part[1].strip("/") else ""
        leaf_tokens = {
            t for t in re.findall(r"[a-z0-9]+", leaf_segment.lower())
            if len(t) > 2 and t not in STOPWORDS
        }

        # Aggregate prompt connections to this page across all 4 signals:
        # 1) GSC query matched to tracked prompt, 2) GSC query matched to AI fan-out,
        # 3) Direct AI citation of this URL, 4) Organic Top-10 appearance on prompt SERP check
        prompt_links: dict[int, dict[str, Any]] = {}
        related_gsc_queries: list[dict[str, Any]] = []
        enriched_page_queries: list[dict[str, Any]] = []
        page_fanouts_map: dict[tuple[str, int], dict[str, Any]] = {}
        aio_query_count = 0

        def _ensure_plink(
            pid: int, links: dict[int, dict[str, Any]] = prompt_links
        ) -> dict[str, Any] | None:
            meta = prompt_meta_by_id.get(pid)
            if not meta:
                return None
            if pid not in links:
                links[pid] = {
                    "prompt_id": pid,
                    "prompt_text": meta["prompt_text"],
                    "intent_type": meta["intent_type"],
                    "surfaces": meta["surfaces"],
                    "via": set(),
                    "matched_queries": set(),
                    "fanout_queries": set(),
                }
            return links[pid]

        for pq in page_gsc_qs:
            nq = pq["normalized_query"]
            g_meta = gsc_by_norm.get(nq)
            if g_meta and g_meta.get("has_ai_overview"):
                aio_query_count += 1

            q_top_page = g_meta["top_page"] if g_meta else ""
            q_total_imps = max(1, int(g_meta["impressions"])) if g_meta else max(1, pq["impressions"])
            imp_share = pq["impressions"] / q_total_imps

            # Filter out Google sitelink bleed from pure brand navigational queries on subpages
            is_brand_sitelink_bleed = (
                cu != q_top_page
                and bool(leaf_tokens)
                and any(bp in nq for bp in brand_phrases)
                and not bool(leaf_tokens & _content_tokens(nq))
            )
            is_stray_bleed = (
                cu != q_top_page
                and imp_share < 0.04
                and pq["impressions"] < 30
            )

            mp_list = [] if (is_brand_sitelink_bleed or is_stray_bleed) else prompts_by_gsc.get(nq, [])
            mf_list = [] if (is_brand_sitelink_bleed or is_stray_bleed) else fanouts_by_gsc.get(nq, [])
            is_q_connected = bool(mp_list or mf_list)

            q_entry = {
                "query": pq["query"],
                "clicks": pq["clicks"],
                "impressions": pq["impressions"],
                "ctr": round(pq["clicks"] / pq["impressions"], 4) if pq["impressions"] > 0 else 0.0,
                "avg_position": pq["avg_position"],
                "site_ctr_delta_pct": g_meta.get("ctr_delta_pct") if g_meta else None,
                "has_ai_overview": g_meta.get("has_ai_overview") if g_meta else None,
                "aio_brand_cited": g_meta.get("aio_brand_cited") if g_meta else None,
                "aio_brand_mentioned": g_meta.get("aio_brand_mentioned") if g_meta else None,
                "brand_organic_position": g_meta.get("brand_organic_position") if g_meta else None,
                "paa_questions": (g_meta.get("paa_questions") or [])[:4] if g_meta else [],
                "autocomplete": (g_meta.get("autocomplete") or [])[:6] if g_meta else [],
                "prompt_count": len(mp_list),
                "fanout_count": len(mf_list),
                "mapped_prompts": mp_list[:15],
                "fanout_details": mf_list[:25],
                "is_ai_connected": is_q_connected,
            }
            enriched_page_queries.append(q_entry)

            if not is_q_connected:
                continue

            related_gsc_queries.append(q_entry)
            for mp in mp_list:
                pl = _ensure_plink(mp["prompt_id"])
                if pl:
                    pl["via"].add("gsc_query")
                    pl["matched_queries"].add(pq["query"])
            for mf in mf_list:
                pl = _ensure_plink(mf["prompt_id"])
                if pl:
                    pl["via"].add("fanout")
                    pl["matched_queries"].add(pq["query"])
                    pl["fanout_queries"].add(mf["fanout_query"])
                fkey = (mf["fanout_query"], mf["prompt_id"])
                if fkey not in page_fanouts_map:
                    page_fanouts_map[fkey] = {
                        **mf,
                        "matched_gsc_query": pq["query"],
                    }

        for pid, c_surfaces in cited_prompts_by_url.get(cu, {}).items():
            pl = _ensure_plink(pid)
            if pl:
                pl["via"].add(f"cited:{','.join(sorted(c_surfaces))}")

        for pid in organic_prompts_by_url.get(cu, set()):
            pl = _ensure_plink(pid)
            if pl:
                pl["via"].add("serp_organic")

        def _prompt_priority(item: dict[str, Any]) -> tuple[int, int, int, int]:
            v = item["via"]
            return (
                1 if any(x.startswith("cited:") for x in v) else 0,
                1 if "gsc_query" in v else 0,
                1 if "serp_organic" in v else 0,
                len(item["matched_queries"]),
            )

        serialized_prompts = sorted(
            [
                {
                    "prompt_id": pl["prompt_id"],
                    "prompt_text": pl["prompt_text"],
                    "intent_type": pl["intent_type"],
                    "surfaces": pl["surfaces"],
                    "via": sorted(pl["via"]),
                    "matched_queries": sorted(pl["matched_queries"])[:5],
                    "fanout_queries": sorted(pl["fanout_queries"])[:5],
                }
                for pl in prompt_links.values()
            ],
            key=_prompt_priority,
            reverse=True,
        )
        for sp in serialized_prompts:
            connected_prompt_ids_across_pages.add(sp["prompt_id"])

        # Put AI-connected GSC queries first, followed by highest-impression queries on this page
        ordered_page_queries = sorted(
            enriched_page_queries,
            key=lambda q: (1 if q["is_ai_connected"] else 0, q["impressions"]),
            reverse=True,
        )
        page_fanout_list = list(page_fanouts_map.values())

        surfaces_citing = sorted(citations_by_url.get(cu, set()))
        is_prompt_related = bool(serialized_prompts or surfaces_citing)

        if needle:
            q_match = any(needle in pq["normalized_query"] for pq in page_gsc_qs[:30])
            p_match = any(needle in sp["prompt_text"].lower() for sp in serialized_prompts)
            f_match = any(needle in fd["fanout_query"].lower() for fd in page_fanout_list)
            if needle not in cu.lower() and not q_match and not p_match and not f_match:
                continue

        clicks = int(pr["clicks"] or 0)
        imps = int(pr["impressions"] or 0)
        prev_imps = int(pr["prev_imps"] or 0)
        curr_imps = int(pr["curr_imps"] or 0)
        prev_ctr = (int(pr["prev_clicks"] or 0) / prev_imps) if prev_imps > 0 else None
        curr_ctr = (int(pr["curr_clicks"] or 0) / curr_imps) if curr_imps > 0 else None
        page_ctr_delta_pct = (
            round(((curr_ctr - prev_ctr) / prev_ctr) * 100.0, 1)
            if (prev_ctr and prev_ctr > 0 and curr_ctr is not None and prev_imps >= 50 and curr_imps >= 50)
            else None
        )

        pages.append(
            {
                "canonical_url": cu,
                "top_query": top_q,
                "top_gsc_queries": page_gsc_qs[:8],
                "page_queries": ordered_page_queries[:25],
                "total_query_count": len(page_gsc_qs),
                "connected_query_count": len(related_gsc_queries),
                "aio_query_count": aio_query_count,
                "related_gsc_queries": related_gsc_queries[:20],
                "related_prompts": serialized_prompts[:40],
                "related_prompt_count": len(serialized_prompts),
                "fanout_details": page_fanout_list[:30],
                "fanout_hit_count": len(page_fanout_list),
                "is_prompt_related": is_prompt_related,
                "clicks": clicks,
                "impressions": imps,
                "ctr": round(clicks / imps, 4) if imps > 0 else 0.0,
                "ctr_delta_pct": page_ctr_delta_pct,
                "avg_position": round(float(pr["avg_position"] or 0.0), 1),
                "cited_in_surfaces": surfaces_citing,
                "total_ai_citations": citation_count_by_url.get(cu, 0),
                "organic_prompt_count": len(organic_prompts_by_url.get(cu, set())),
            }
        )

    prompt_related_pages = sorted(
        [p for p in pages if p["is_prompt_related"]],
        key=lambda p: (p["impressions"], p["related_prompt_count"]),
        reverse=True,
    )

    unmapped_prompts = [
        meta
        for pid, meta in prompt_meta_by_id.items()
        if pid not in connected_prompt_ids_across_pages
        and (not needle or needle in meta["prompt_text"].lower())
    ]

    result = {
        "data_mode": data_mode,
        # The two periods all GSC totals and period-over-period figures cover
        "comparison_window": get_comparison_window(),
        # 'property' (as Search Console reports queries) or 'page_rows' (summed from by-page rows)
        "query_metrics_source": get_query_metrics_source(),
        "queries": enriched_queries,
        "pages": pages,
        "prompt_related_pages": prompt_related_pages,
        "unmapped_prompts": unmapped_prompts,
        "fanout_matches": fanout_matches,
    }
    if b_stamp is not None:
        _BRIDGE_FULL_CACHE = (_full_bridge_stamp(), result)
    return result


def get_keyword_bridge(
    search: str | None = None,
    *,
    only_connected: bool = False,
    limit: int = 200,
) -> dict[str, Any]:
    full = _build_full_bridge_data(search=search)
    connected_queries = [q for q in full["queries"] if q["is_ai_connected"]]
    target_queries = connected_queries if only_connected else full["queries"]
    return {
        "data_mode": full["data_mode"],
        "comparison_window": full["comparison_window"],
        "query_metrics_source": full["query_metrics_source"],
        "total_queries": len(full["queries"]),
        "connected_query_count": len(connected_queries),
        "total_pages": len(full["pages"]),
        "prompt_related_page_count": len(full["prompt_related_pages"]),
        "unmapped_prompt_count": len(full["unmapped_prompts"]),
        "queries": target_queries[:limit],
        "pages": full["pages"][:limit],
        "prompt_related_pages": full["prompt_related_pages"][:limit],
        "unmapped_prompts": full["unmapped_prompts"][:100],
        "fanout_matches": full["fanout_matches"],
    }


def compute_opportunities() -> list[dict[str, Any]]:
    """Computes opportunities across ALL un-truncated GSC queries, pages, and fan-out matches."""
    bridge = _build_full_bridge_data()
    latest_map = _latest_runs_by_prompt()
    opportunities: list[dict[str, Any]] = []
    period_days = int(bridge["comparison_window"]["days_per_period"] or 0)
    period_note = (
        f"Comparing the last {period_days} days with the {period_days} days before: " if period_days else ""
    )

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

        if q["has_ai_overview"] is False:
            continue

        # The data shows a CTR drop that ranking and demand do not explain, and (once checked)
        # that an AI Overview is on the SERP. It cannot show the Overview caused the drop, so
        # the copy states what was observed and leaves the cause as the likely explanation.
        ranking_page = q["top_page"] or "the ranking page"
        if q["has_ai_overview"] is True:
            opp_type = "aio_ctr_cannibalization"
            cite_status = (
                "An AI Overview appeared when this SERP was checked, and it cites your domain"
                if q["aio_brand_cited"]
                else (
                    "An AI Overview appeared when this SERP was checked; it names your brand but links to none of your pages"
                    if q.get("aio_brand_mentioned")
                    else "An AI Overview appeared when this SERP was checked, and it does not cite your domain"
                )
            )
            title = f"CTR down {abs(delta)}% at a stable position, with an AI Overview on \"{q['query']}\""
            action = (
                f"The Overview is a likely cause, though other SERP changes can do the same. Compare {ranking_page} "
                f"with the sources the Overview cites, and track the buyer prompts behind this query."
            )
        else:
            opp_type = "suspected_zero_click_drop"
            cite_status = "This SERP has not been checked for an AI Overview yet"
            title = f"CTR down {abs(delta)}% at a stable position on \"{q['query']}\" (cause not checked)"
            action = (
                "Check the live SERP first (Verify AIO Live, or Signals in Tab 2). An AI Overview is one possible "
                "cause; ads and other SERP features are others."
            )

        opportunities.append(
            {
                "type": opp_type,
                "priority": min(98, int(68 + abs(delta) * 0.35 + min(18, q["impressions"] / 200))),
                "title": title,
                "summary": (
                    f"{period_note}{'impressions' if period_note else 'Impressions'} held ({prev_imps:,} -> {curr_imps:,}) and impression-weighted position stayed stable "
                    f"({prev_pos} -> {curr_pos}), while CTR fell from {(q['prev_ctr'] or 0)*100:.1f}% to {(q['curr_ctr'] or 0)*100:.1f}%. "
                    f"{cite_status}."
                ),
                "action": action,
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
            is_exact = fm.get("match_method") == "exact"
            opportunities.append(
                {
                    "type": "striking_distance_fanout",
                    "priority": min(95, int(62 + min(26, imps / 120))),
                    "title": (
                        f"OpenAI web_search ran \"{fm['fanout_query']}\" — you rank Pos {pos} for it"
                        if is_exact
                        else f"OpenAI web_search ran \"{fm['fanout_query']}\" — you rank Pos {pos} on the closest GSC query, \"{mq}\""
                    ),
                    "summary": (
                        f"When answering \"{fm['prompt_text']}\", OpenAI's web_search tool ran "
                        + (
                            f"your GSC keyword \"{mq}\" word for word ({imps:,} impressions, weighted pos {pos})."
                            if is_exact
                            else f"a query that was matched to your GSC keyword \"{mq}\" "
                            f"({imps:,} impressions, weighted pos {pos}, {fm['match_method']} match)."
                        )
                    ),
                    "action": (
                        ("Moving" if is_exact else "Check that the two queries really share an intent. If they do, moving")
                        + f" \"{mq}\" up from position {pos} should make the page more likely to be among the results "
                        f"the model reads; how much is not measured here."
                    ),
                    "metric_badge": f"Pos {pos}",
                    "query": mq,
                    "url": fm.get("matched_gsc_top_page") or "",
                }
            )

    # 3. High-SEO / Zero-AI-Citation Landing Pages (prioritize pages tied to monitored prompts)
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
            prompt_boost = 8 if pg["is_prompt_related"] else 0
            has_prompts = pg["related_prompt_count"] > 0
            prompt_note = f" (tied to {pg['related_prompt_count']} monitored prompt(s))" if has_prompts else ""
            opportunities.append(
                {
                    "type": "high_seo_zero_ai_page",
                    "priority": min(94, int(54 + prompt_boost + min(30, pg["impressions"] / 150))),
                    "title": f"Ranks in search, not cited in monitored AI answers: {pg['canonical_url']}",
                    "summary": (
                        f"Earns {pg['impressions']:,} GSC impressions ({pg['clicks']:,} clicks, weighted pos {pg['avg_position']})"
                        f"{lead_q}{prompt_note}, but was not cited in the latest AI Overview, AI Mode or OpenAI web_search "
                        f"answer to any monitored prompt"
                        + (f". Most-cited other domains across those answers: {rival_hint}." if rival_hint else ".")
                    ),
                    "action": (
                        "Compare this page with the sources those answers do cite, and look for what they cover "
                        "that this page does not."
                        if has_prompts
                        else "No monitored prompt covers this page's topic yet, so the missing citations may only mean "
                        "nothing has asked. Track a prompt for it first."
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


def trace_sample_bridge_matches(limit: int = 25) -> int:
    """Logs up to `limit` non-exact prompt/fan-out -> GSC query candidate pairs into Weave for human grading."""
    gsc_queries = _load_aggregated_gsc_queries()
    vec_map = _load_embedding_vectors()
    matcher = _GscMatchIndex(gsc_queries, vec_map)
    latest_map = _latest_runs_by_prompt()

    with get_conn() as conn:
        prompt_rows = conn.execute("SELECT id, prompt_text, seed_query FROM prompts ORDER BY id ASC").fetchall()

    candidates: list[tuple[str, str, dict[str, Any]]] = []
    seen_keys: set[str] = set()

    for p in prompt_rows:
        src = str(p["seed_query"] or p["prompt_text"])
        m = matcher.match(src)
        if m and m["match_method"] != "exact":
            key = make_bridge_target_key(src, m["normalized_query"])
            if key not in seen_keys:
                seen_keys.add(key)
                candidates.append(("prompt", src, m))

    for surf_dict in latest_map.values():
        for run in surf_dict.values():
            for fq in run.get("fanout_queries") or []:
                fq_str = str(fq)
                m = matcher.match(fq_str)
                if m and m["match_method"] != "exact":
                    key = make_bridge_target_key(fq_str, m["normalized_query"])
                    if key not in seen_keys:
                        seen_keys.add(key)
                        candidates.append(("fanout", fq_str, m))

    logged = 0
    for source_kind, src_txt, m in candidates[: max(1, limit)]:
        na = src_txt.strip().lower()
        nb = m["normalized_query"]
        va = vec_map.get(na)
        vb = vec_map.get(nb)
        emb_cos = (
            round(float(np.dot(va, vb)), 4)
            if va is not None and vb is not None and va.shape[0] == vb.shape[0]
            else None
        )
        tok_sim = round(_token_similarity_sets(_content_tokens(na), _content_tokens(nb)), 4)
        cid, _ = ensure_bridge_trace_logged(
            source_text=src_txt,
            source_kind=source_kind,
            candidate_gsc_query=m["query"],
            top_page=m.get("top_page", ""),
            match_method=m["match_method"],
            similarity=float(m["similarity"]),
            token_similarity=tok_sim,
            embedding_cosine=emb_cos,
        )
        if cid:
            logged += 1
    return logged

