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
    source_mode TEXT NOT NULL DEFAULT 'granular', -- 'granular' | 'zip_snapshot'
    PRIMARY KEY (date, query, page_url)
);

CREATE INDEX IF NOT EXISTS idx_gsc_norm_query ON gsc_rows(normalized_query);
CREATE INDEX IF NOT EXISTS idx_gsc_canon_url ON gsc_rows(canonical_url);

CREATE TABLE IF NOT EXISTS gsc_page_snapshots (
    canonical_url TEXT PRIMARY KEY,
    page_url TEXT NOT NULL,
    clicks INTEGER NOT NULL DEFAULT 0,
    impressions INTEGER NOT NULL DEFAULT 0,
    ctr REAL NOT NULL DEFAULT 0.0,
    position REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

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
        # Non-destructive migrations for existing SQLite databases
        _ensure_column(conn, "prompt_runs", "queried_text", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "prompt_runs", "explicit_list_rank", "INTEGER")
        _ensure_column(conn, "prompt_runs", "mention_order", "INTEGER")
        _ensure_column(conn, "prompt_runs", "competitor_mention_count", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "prompt_runs", "rank_display", "TEXT")
        _ensure_column(conn, "gsc_rows", "source_mode", "TEXT NOT NULL DEFAULT 'granular'")
        _ensure_column(conn, "keyword_signals", "aio_brand_mentioned", "INTEGER")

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
