from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.config import get_settings

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS brand_profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    name TEXT NOT NULL DEFAULT 'My Brand',
    domain TEXT NOT NULL DEFAULT 'example.com',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    competitors_json TEXT NOT NULL DEFAULT '[]',
    gsc_site_url TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT 'United States',
    gl TEXT NOT NULL DEFAULT 'us',
    hl TEXT NOT NULL DEFAULT 'en',
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS prompts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prompt_text TEXT NOT NULL UNIQUE,
    intent_type TEXT NOT NULL DEFAULT 'evaluation',
    seed_query TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS prompt_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prompt_id INTEGER NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    surface TEXT NOT NULL, -- 'ai_overview' | 'ai_mode' | 'chatgpt'
    model_version TEXT NOT NULL DEFAULT '',
    queried_text TEXT NOT NULL DEFAULT '',
    raw_markdown TEXT NOT NULL DEFAULT '',
    has_surface_answer INTEGER NOT NULL DEFAULT 1,
    brand_mentioned INTEGER NOT NULL DEFAULT 0,
    brand_rank INTEGER,
    explicit_list_rank INTEGER,
    mention_order INTEGER,
    competitor_mention_count INTEGER NOT NULL DEFAULT 0,
    rank_display TEXT,
    brand_cited INTEGER NOT NULL DEFAULT 0,
    brand_organic_position INTEGER,
    citations_json TEXT NOT NULL DEFAULT '[]',
    fanout_queries_json TEXT NOT NULL DEFAULT '[]',
    organic_top10_json TEXT NOT NULL DEFAULT '[]',
    paa_questions_json TEXT NOT NULL DEFAULT '[]',
    serp_features_json TEXT NOT NULL DEFAULT '[]',
    framing TEXT NOT NULL DEFAULT 'not_mentioned',
    framing_rationale TEXT NOT NULL DEFAULT '',
    framing_votes_json TEXT NOT NULL DEFAULT '{}', -- judge label -> number of passes that chose it
    weave_call_id TEXT NOT NULL DEFAULT '',
    weave_trace_url TEXT NOT NULL DEFAULT '',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_prompt_runs_prompt_surface
    ON prompt_runs(prompt_id, surface, id DESC);

CREATE TABLE IF NOT EXISTS gsc_rows (
    date TEXT NOT NULL,
    query TEXT NOT NULL,
    normalized_query TEXT NOT NULL,
    page_url TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    clicks INTEGER NOT NULL DEFAULT 0,
    impressions INTEGER NOT NULL DEFAULT 0,
    ctr REAL NOT NULL DEFAULT 0.0,
    position REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (date, query, page_url)
);

CREATE INDEX IF NOT EXISTS idx_gsc_norm_query ON gsc_rows(normalized_query);
CREATE INDEX IF NOT EXISTS idx_gsc_canon_url ON gsc_rows(canonical_url);

-- Query totals as Search Console reports them for the property (date x query, no page).
-- gsc_rows is aggregated by page: a search that shows two of the site's URLs is one
-- impression for the property but one for each URL there, so summing gsc_rows per query
-- overstates impressions and understates CTR. Query-level numbers come from this table.
CREATE TABLE IF NOT EXISTS gsc_query_rows (
    date TEXT NOT NULL,
    query TEXT NOT NULL,
    normalized_query TEXT NOT NULL,
    clicks INTEGER NOT NULL DEFAULT 0,
    impressions INTEGER NOT NULL DEFAULT 0,
    ctr REAL NOT NULL DEFAULT 0.0,
    position REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (date, query)
);

CREATE INDEX IF NOT EXISTS idx_gsc_query_rows_norm ON gsc_query_rows(normalized_query);

CREATE TABLE IF NOT EXISTS keyword_signals (
    normalized_query TEXT PRIMARY KEY,
    query TEXT NOT NULL,
    has_ai_overview INTEGER,
    aio_brand_cited INTEGER,
    aio_brand_mentioned INTEGER,
    brand_organic_position INTEGER,
    top_organic_domains_json TEXT NOT NULL DEFAULT '[]',
    paa_questions_json TEXT NOT NULL DEFAULT '[]',
    related_searches_json TEXT NOT NULL DEFAULT '[]',
    autocomplete_json TEXT NOT NULL DEFAULT '[]',
    serp_features_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS text_embeddings (
    normalized_text TEXT PRIMARY KEY,
    vector_blob BLOB NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS bridge_match_traces (
    source_norm TEXT NOT NULL,
    normalized_query TEXT NOT NULL,
    scorer_version INTEGER NOT NULL DEFAULT 0,
    source_text TEXT NOT NULL DEFAULT '',
    source_kind TEXT NOT NULL DEFAULT 'fanout',
    matched_query TEXT NOT NULL DEFAULT '',
    top_page TEXT NOT NULL DEFAULT '',
    match_method TEXT NOT NULL DEFAULT 'token',
    similarity REAL NOT NULL DEFAULT 0.0,
    embedding_cosine REAL,
    weave_call_id TEXT NOT NULL DEFAULT '',
    weave_trace_url TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (source_norm, normalized_query, scorer_version)
);

CREATE TABLE IF NOT EXISTS human_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_type TEXT NOT NULL, -- 'surface_run' | 'bridge_match'
    target_key TEXT NOT NULL UNIQUE, -- e.g. 'run:123' or 'bridge:<source_norm>::<normalized_query>'
    prompt_run_id INTEGER,
    source_text TEXT NOT NULL DEFAULT '',
    candidate_query TEXT NOT NULL DEFAULT '',
    weave_call_id TEXT NOT NULL DEFAULT '',
    weave_feedback_ids_json TEXT NOT NULL DEFAULT '[]',
    mention_rank_ok INTEGER,
    citation_bucket_ok INTEGER,
    human_framing TEXT,
    bridge_verdict TEXT, -- 'same_intent' | 'related_but_broad' | 'wrong_intent'
    domain_override_json TEXT NOT NULL DEFAULT '{}',
    note TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'app', -- 'app' | 'weave_ui' (a person) | 'mcp' (an agent's suggestion)
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_human_annotations_call_id
    ON human_annotations(weave_call_id);

CREATE TABLE IF NOT EXISTS calibration_versions (
    version_id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    min_embedding_score REAL NOT NULL DEFAULT 0.78,
    min_token_score REAL NOT NULL DEFAULT 0.48,
    embedding_veto_floor REAL NOT NULL DEFAULT 0.70,
    domain_overrides_json TEXT NOT NULL DEFAULT '{}',
    framing_few_shots_json TEXT NOT NULL DEFAULT '[]',
    canary_prompt_ids_json TEXT NOT NULL DEFAULT '[]',
    cohort_dataset_refs_json TEXT NOT NULL DEFAULT '{}',
    eval_summary_json TEXT NOT NULL DEFAULT '{}',
    weave_eval_url TEXT NOT NULL DEFAULT '',
    regression_blocked INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Evaluation settings shared by every calibration version (pinned canary prompts, Weave
-- dataset refs). They live here so that a calibration_versions row is never edited after
-- it is created, apart from the is_active flag.
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def get_db_path() -> str:
    path = get_settings().resolved_sqlite_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    existing = {
        str(r["name"])
        for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if col not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(SCHEMA_SQL)
        conn.execute("DROP TABLE IF EXISTS gsc_page_snapshots")
        conn.execute("DELETE FROM gsc_rows WHERE page_url = ''")
        # Non-destructive migrations for existing SQLite databases
        _ensure_column(conn, "prompt_runs", "queried_text", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "prompt_runs", "explicit_list_rank", "INTEGER")
        _ensure_column(conn, "prompt_runs", "mention_order", "INTEGER")
        _ensure_column(conn, "prompt_runs", "competitor_mention_count", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "prompt_runs", "rank_display", "TEXT")
        _ensure_column(conn, "prompt_runs", "framing", "TEXT NOT NULL DEFAULT 'not_mentioned'")
        _ensure_column(conn, "prompt_runs", "framing_rationale", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "prompt_runs", "framing_votes_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, "prompt_runs", "weave_call_id", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "prompt_runs", "weave_trace_url", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "keyword_signals", "aio_brand_mentioned", "INTEGER")

        cal_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM calibration_versions").fetchone()["cnt"]
        if cal_cnt == 0:
            conn.execute(
                """
                INSERT INTO calibration_versions (
                    version_id, label, min_embedding_score, min_token_score,
                    embedding_veto_floor, domain_overrides_json, framing_few_shots_json,
                    is_active
                )
                VALUES (0, 'v0 (Factory Baseline)', 0.78, 0.48, 0.70, '{}', '[]', 1)
                """
            )

        cur = conn.execute("SELECT COUNT(*) AS cnt FROM brand_profile")
        if cur.fetchone()["cnt"] == 0:
            conn.execute(
                """
                INSERT INTO brand_profile (id, name, domain, aliases_json, competitors_json, location, gl, hl)
                VALUES (1, 'My Brand', 'example.com', '[]', '[]', 'United States', 'us', 'en')
                """
            )


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(get_db_path(), timeout=20.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def jloads(raw: Any, fallback: Any) -> Any:
    if raw is None:
        return fallback
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return fallback


def get_brand_profile() -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM brand_profile WHERE id = 1").fetchone()
    if not row:
        init_db()
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM brand_profile WHERE id = 1").fetchone()
    assert row is not None
    return {
        "name": row["name"],
        "domain": row["domain"],
        "aliases": jloads(row["aliases_json"], []),
        "competitors": jloads(row["competitors_json"], []),
        "gsc_site_url": row["gsc_site_url"],
        "location": row["location"],
        "gl": row["gl"],
        "hl": row["hl"],
        "updated_at": row["updated_at"],
    }


def save_brand_profile(payload: dict[str, Any]) -> dict[str, Any]:
    current = get_brand_profile()
    name = str(payload.get("name", current["name"])).strip() or "My Brand"
    domain = str(payload.get("domain", current["domain"])).strip() or "example.com"
    aliases = payload.get("aliases", current["aliases"])
    competitors = payload.get("competitors", current["competitors"])
    gsc_site_url = str(payload.get("gsc_site_url", current["gsc_site_url"])).strip()
    location = str(payload.get("location", current["location"])).strip() or "United States"
    gl = str(payload.get("gl", current["gl"])).strip().lower() or "us"
    hl = str(payload.get("hl", current["hl"])).strip().lower() or "en"

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE brand_profile
            SET name = ?,
                domain = ?,
                aliases_json = ?,
                competitors_json = ?,
                gsc_site_url = ?,
                location = ?,
                gl = ?,
                hl = ?,
                updated_at = datetime('now')
            WHERE id = 1
            """,
            (
                name,
                domain,
                json.dumps(aliases),
                json.dumps(competitors),
                gsc_site_url,
                location,
                gl,
                hl,
            ),
        )
    return get_brand_profile()


def get_app_state(key: str, fallback: Any = None) -> Any:
    with get_conn() as conn:
        row = conn.execute("SELECT value_json FROM app_state WHERE key = ?", (key,)).fetchone()
    return jloads(row["value_json"], fallback) if row else fallback


def set_app_state(key: str, value: Any) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_state (key, value_json, updated_at) VALUES (?, ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = datetime('now')
            """,
            (key, json.dumps(value)),
        )


def get_domain_overrides() -> dict[str, str]:
    """Human domain-category corrections, read from the grades that carry them.

    A correction is a statement by the grader about one domain, not a learned setting, so it
    applies as soon as the grade is saved, stops applying when the grade is undone, and is the
    same under every calibration version. The most recent grade wins for a given domain.
    Only grades made by a person count: an agent's suggestion (source 'mcp') changes nothing
    until a person confirms it.
    """
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT domain_override_json FROM human_annotations
            WHERE domain_override_json NOT IN ('', '{}') AND source != 'mcp'
            ORDER BY updated_at ASC, id ASC
            """
        ).fetchall()
    merged: dict[str, str] = {}
    for r in rows:
        for dom, cat in jloads(r["domain_override_json"], {}).items():
            merged[str(dom)] = str(cat)
    return merged


def _serialize_calibration_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "version_id": int(row["version_id"]),
        "label": str(row["label"]),
        "min_embedding_score": float(row["min_embedding_score"]),
        "min_token_score": float(row["min_token_score"]),
        "embedding_veto_floor": float(row["embedding_veto_floor"]),
        # Record of the corrections in force when this version was created. Live behaviour
        # comes from get_domain_overrides(), never from this snapshot.
        "domain_overrides_at_creation": jloads(row["domain_overrides_json"], {}),
        "framing_few_shots": jloads(row["framing_few_shots_json"], []),
        "canary_prompt_ids": jloads(row["canary_prompt_ids_json"], []),
        "cohort_dataset_refs": jloads(row["cohort_dataset_refs_json"], {}),
        "eval_summary": jloads(row["eval_summary_json"], {}),
        "weave_eval_url": str(row["weave_eval_url"] or ""),
        "regression_blocked": bool(row["regression_blocked"]),
        "is_active": bool(row["is_active"]),
        "created_at": str(row["created_at"]),
    }


def get_active_calibration() -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM calibration_versions WHERE is_active = 1 ORDER BY version_id DESC LIMIT 1"
        ).fetchone()
        if not row:
            row = conn.execute(
                "SELECT * FROM calibration_versions ORDER BY version_id ASC LIMIT 1"
            ).fetchone()
    if not row:
        init_db()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM calibration_versions WHERE is_active = 1 ORDER BY version_id DESC LIMIT 1"
            ).fetchone()
    assert row is not None
    return _serialize_calibration_row(row)


def list_calibration_versions() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM calibration_versions ORDER BY version_id DESC"
        ).fetchall()
    return [_serialize_calibration_row(r) for r in rows]

