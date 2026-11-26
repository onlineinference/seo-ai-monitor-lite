from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.db import get_conn, init_db, save_brand_profile
from app.gsc import ingest_gsc_upload
from app.scorer import score_surface_response


def load_demo_project() -> dict[str, Any]:
    """Loads a realistic SEO SaaS demo brand, GSC dataset, SERP keyword signals, and 3-surface prompt runs."""
    init_db()
    with get_conn() as conn:
        conn.execute("DELETE FROM prompt_runs")
        conn.execute("DELETE FROM prompts")
        conn.execute("DELETE FROM gsc_rows")
        conn.execute("DELETE FROM gsc_page_snapshots")
        conn.execute("DELETE FROM keyword_signals")

    brand = save_brand_profile(
        {
            "name": "Acme SEO Cloud",
            "domain": "acme-seo.io",
            "aliases": ["Acme SEO", "Acme Crawler"],
            "competitors": [
                {"name": "Screaming Frog", "domain": "screamingfrog.co.uk", "aliases": []},
                {"name": "Lumar", "domain": "lumar.io", "aliases": ["DeepCrawl"]},
                {"name": "Botify", "domain": "botify.com", "aliases": []},
            ],
            "gsc_site_url": "sc-domain:acme-seo.io",
            "location": "United States",
            "gl": "us",
            "hl": "en",
        }
    )

    sample_csv = Path(__file__).resolve().parents[2] / "sample_data" / "sample_gsc_export.csv"
    if sample_csv.is_file():
        ingest_gsc_upload(sample_csv.read_bytes(), sample_csv.name)

    demo_signals = [
        (
            "technical seo audit checklist",
            "technical seo audit checklist",
            1,
            1,
            1,
            3,
            ["ahrefs.com", "semrush.com", "acme-seo.io", "backlinko.com"],
            [
                "How do you run a complete technical SEO audit?",
                "How often should you run a technical SEO audit?",
                "What tools are needed for a technical SEO checklist?",
            ],
            ["enterprise technical seo checklist", "technical seo audit template"],
            [
                "technical seo audit checklist 2026",
                "technical seo audit checklist for ecommerce",
                "technical seo audit checklist free template",
            ],
            ["ai_overview", "people_also_ask", "discussions_and_forums"],
        ),
        (
            "how to track ai overviews in search console",
            "how to track ai overviews in search console",
            1,
            0,
            0,
            2,
            ["developers.google.com", "acme-seo.io", "searchengineland.com", "reddit.com"],
            [
                "Does Google Search Console show AI Overview clicks separately?",
                "Why are Search Console impressions up and clicks down?",
            ],
            ["google ai mode search console", "ai overviews ctr impact"],
            [
                "how to track ai overviews in search console regex",
                "how to filter ai mode traffic in gsc",
            ],
            ["ai_overview", "people_also_ask"],
        ),
        (
            "best enterprise seo crawler tools",
            "best enterprise seo crawler tools",
            0,
            0,
            0,
            6,
            ["g2.com", "screamingfrog.co.uk", "lumar.io", "botify.com", "acme-seo.io"],
            [
                "What is the difference between cloud SEO crawlers and desktop crawlers?",
                "Which SEO crawler handles JavaScript rendering best?",
            ],
            ["screaming frog vs lumar", "cloud seo crawler log analysis"],
            [
                "best enterprise seo crawler tools for large sites",
                "best cloud seo crawler vs screaming frog",
            ],
            ["people_also_ask", "discussions_and_forums"],
        ),
    ]

    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO keyword_signals (
                normalized_query, query, has_ai_overview, aio_brand_cited, aio_brand_mentioned,
                brand_organic_position, top_organic_domains_json,
                paa_questions_json, related_searches_json, autocomplete_json, serp_features_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    nq, q, aio, cited, mentioned, pos,
                    json.dumps(doms), json.dumps(paa), json.dumps(rel), json.dumps(ac), json.dumps(feats),
                )
                for nq, q, aio, cited, mentioned, pos, doms, paa, rel, ac, feats in demo_signals
            ],
        )

    demo_prompts = [
        (
            "What are the best cloud technical SEO crawlers for auditing large JavaScript sites?",
            "best_for",
            "best enterprise seo crawler tools",
            "gsc_derived",
            {
                "ai_overview": {
                    "has_aio": True,
                    "queried": "best enterprise seo crawler tools",
                    "md": (
                        "For auditing large JavaScript-heavy websites, teams typically combine cloud crawlers with headless Chromium rendering:\n\n"
                        "- **Lumar**: Enterprise cloud crawling with CI/CD QA checks.\n"
                        "- **Botify**: Enterprise crawl + log correlation for massive URL footprints.\n"
                        "- **Screaming Frog**: Industry-standard desktop crawler with headless Chrome rendering."
                    ),
                    "citations": [
                        {"url": "https://www.lumar.io/platform/website-intelligence/", "title": "Lumar Technical SEO"},
                        {"url": "https://www.screamingfrog.co.uk/seo-spider/", "title": "Screaming Frog SEO Spider"},
                        {"url": "https://www.reddit.com/r/TechSEO/comments/cloud_crawlers", "title": "Cloud crawlers for JS sites - r/TechSEO"},
                    ],
                    "organic": [
                        {"position": 1, "title": "Best Enterprise SEO Crawlers", "link": "https://www.g2.com/categories/seo-auditing"},
                        {"position": 4, "title": "JavaScript SEO Rendering Guide", "link": "https://acme-seo.io/guides/javascript-seo-rendering"},
                        {"position": 6, "title": "Enterprise SEO Crawlers Compared", "link": "https://acme-seo.io/comparisons/enterprise-seo-crawlers"},
                    ],
                },
                "ai_mode": {
                    "has_aio": True,
                    "queried": "What are the best cloud technical SEO crawlers for auditing large JavaScript sites?",
                    "md": (
                        "1. **Botify** — Strong for sites over 1M URLs needing log-file monitoring.\n"
                        "2. **Acme SEO Cloud** — Fast cloud JS rendering and automated internal link graph audits.\n"
                        "3. **Lumar** — Comprehensive technical health dashboards."
                    ),
                    "citations": [
                        {"url": "https://www.botify.com/platform", "title": "Botify Platform"},
                        {"url": "https://acme-seo.io/guides/javascript-seo-rendering", "title": "JS Rendering SEO - Acme SEO"},
                    ],
                    "organic": [],
                },
                "chatgpt": {
                    "has_aio": True,
                    "queried": "What are the best cloud technical SEO crawlers for auditing large JavaScript sites?",
                    "md": (
                        "Here are the leading cloud-based technical SEO crawlers for JavaScript-heavy sites:\n\n"
                        "1. **Lumar (formerly DeepCrawl)** — Strong enterprise scheduling and rendered DOM diffs.\n"
                        "2. **Botify** — Pairs cloud crawling with Search Console and server log insights.\n"
                        "3. **Screaming Frog (Cloud VM setup)** — Frequently run on cloud instances by technical SEOs.\n"
                        "4. **Acme SEO Cloud** — Gaining traction for fast headless rendering and internal link graph modeling."
                    ),
                    "citations": [
                        {"url": "https://www.lumar.io/", "title": "Lumar"},
                        {"url": "https://www.g2.com/categories/technical-seo", "title": "Best Technical SEO Software - G2"},
                        {"url": "https://www.reddit.com/r/bigseo/comments/enterprise_crawlers", "title": "Enterprise SEO Crawlers - Reddit"},
                    ],
                    "fanout": [
                        "best enterprise seo crawler tools",
                        "screaming frog alternatives cloud crawler",
                        "javascript rendering seo crawler comparison",
                    ],
                    "organic": [],
                },
            },
        ),
        (
            "How can I tell if Google AI Overviews are cannibalizing my organic clicks in Search Console?",
            "implementation",
            "how to track ai overviews in search console",
            "gsc_derived",
            {
                "ai_overview": {
                    "has_aio": True,
                    "queried": "how to track ai overviews in search console",
                    "md": (
                        "Google Search Console lumps AI Overview and AI Mode impressions into standard **Web** search totals. "
                        "To spot cannibalization, compare 14-day periods for informational queries where **impressions remain steady or climb while CTR drops 20%+** at a stable impression-weighted position, then verify SERP AI Overview presence."
                    ),
                    "citations": [
                        {"url": "https://developers.google.com/search/docs/appearance/ai-features", "title": "AI Features and Your Website | Google Search Central"},
                        {"url": "https://searchengineland.com/ai-overviews-ctr-study", "title": "AI Overviews CTR Impact Study"},
                    ],
                    "organic": [
                        {"position": 1, "title": "AI Features and Your Website", "link": "https://developers.google.com/search/docs/appearance/ai-features"},
                        {"position": 2, "title": "How to Track AI Overviews in Search Console", "link": "https://acme-seo.io/blog/track-ai-overviews-gsc"},
                    ],
                },
                "ai_mode": {
                    "has_aio": True,
                    "queried": "How can I tell if Google AI Overviews are cannibalizing my organic clicks in Search Console?",
                    "md": (
                        "Because Search Console does not offer a dedicated AI Overview filter, SEO teams detect zero-click cannibalization by isolating non-branded informational queries with widening impression-to-click decoupling at stable rank and cross-checking live SERP snapshots."
                    ),
                    "citations": [
                        {"url": "https://developers.google.com/search/docs/appearance/ai-features", "title": "Google Search Central"},
                        {"url": "https://www.reddit.com/r/SEO/comments/gsc_decoupling_aio", "title": "The Great Decoupling in GSC - Reddit"},
                    ],
                    "organic": [],
                },
                "chatgpt": {
                    "has_aio": True,
                    "queried": "How can I tell if Google AI Overviews are cannibalizing my organic clicks in Search Console?",
                    "md": (
                        "Google records AI Overview clicks and impressions inside the regular **Web** search type in Search Console rather than breaking them out separately.\n\n"
                        "Practical workflow (detailed in guides from **Acme SEO Cloud** and Search Engine Land):\n"
                        "1. Export query + page daily metrics and flag queries where impressions hold steady at stable position while CTR drops >20%.\n"
                        "2. Check whether those queries trigger an AI Overview and whether your URL is cited in the reference cards."
                    ),
                    "citations": [
                        {"url": "https://acme-seo.io/blog/track-ai-overviews-gsc", "title": "How to Track AI Overviews in GSC - Acme SEO"},
                        {"url": "https://developers.google.com/search/docs/appearance/ai-features", "title": "Google Search Central"},
                    ],
                    "fanout": [
                        "how to track ai overviews in search console",
                        "google search console ai overviews ctr drop",
                    ],
                    "organic": [],
                },
            },
        ),
        (
            "What belongs in a modern technical SEO audit checklist for programmatic sites?",
            "evaluation",
            "technical seo audit checklist",
            "gsc_derived",
            {
                "ai_overview": {
                    "has_aio": True,
                    "queried": "technical seo audit checklist",
                    "md": (
                        "A modern programmatic technical SEO checklist covers crawl budget efficiency, index bloat pruning, canonical tag consistency, internal link depth, Core Web Vitals, and structured data validation. **Acme SEO Cloud** recommends pairing server log sampling with automated orphan-page checks."
                    ),
                    "citations": [
                        {"url": "https://acme-seo.io/guides/technical-seo-audit", "title": "Technical SEO Audit Checklist - Acme SEO"},
                        {"url": "https://acme-seo.io/guides/programmatic-seo-architecture", "title": "Programmatic SEO Architecture"},
                    ],
                    "organic": [
                        {"position": 3, "title": "Technical SEO Audit Checklist", "link": "https://acme-seo.io/guides/technical-seo-audit"},
                    ],
                },
                "ai_mode": {
                    "has_aio": True,
                    "queried": "What belongs in a modern technical SEO audit checklist for programmatic sites?",
                    "md": (
                        "Focus on 5 pillars for programmatic SEO sites: (1) Crawl vs. index ratios, (2) Thin/duplicate template consolidation, (3) Hub-and-spoke internal linking, (4) JS hydration parity, and (5) Log-verified Googlebot frequency."
                    ),
                    "citations": [
                        {"url": "https://acme-seo.io/guides/technical-seo-audit", "title": "Technical SEO Audit Checklist"},
                    ],
                    "organic": [],
                },
                "chatgpt": {
                    "has_aio": True,
                    "queried": "What belongs in a modern technical SEO audit checklist for programmatic sites?",
                    "md": (
                        "For large programmatic sites, prioritize:\n"
                        "1. **Indexation & Crawl Budget** (log file analysis + parameter rules)\n"
                        "2. **Internal Link Graph Depth** (keeping money templates within 3 clicks)\n"
                        "3. **Template Quality Thresholds** (preventing thin near-duplicate pages)\n"
                        "4. **Rendered HTML Parity** (verifying critical links & copy exist pre-JS or render cleanly)"
                    ),
                    "citations": [
                        {"url": "https://www.screamingfrog.co.uk/technical-seo-audit/", "title": "Screaming Frog Audit Guide"},
                    ],
                    "fanout": [
                        "technical seo audit checklist",
                        "programmatic seo internal linking",
                        "log file analysis for seo",
                    ],
                    "organic": [],
                },
            },
        ),
    ]

    with get_conn() as conn:
        for p_text, intent, seed_q, src, surfaces_map in demo_prompts:
            cur = conn.execute(
                "INSERT INTO prompts (prompt_text, intent_type, seed_query, source) VALUES (?, ?, ?, ?)",
                (p_text, intent, seed_q, src),
            )
            pid = int(cur.lastrowid)
            for s_name, s_data in surfaces_map.items():
                scored = score_surface_response(
                    raw_markdown=s_data["md"],
                    citations=s_data["citations"],
                    organic_top10=s_data.get("organic", []),
                    brand=brand,
                )
                conn.execute(
                    """
                    INSERT INTO prompt_runs (
                        prompt_id, surface, model_version, queried_text, raw_markdown, has_surface_answer,
                        brand_mentioned, brand_rank, explicit_list_rank, mention_order,
                        competitor_mention_count, rank_display, brand_cited, brand_organic_position,
                        citations_json, fanout_queries_json, organic_top10_json,
                        paa_questions_json, serp_features_json, latency_ms
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        s_name,
                        "gpt-5.4-mini" if s_name == "chatgpt" else f"serpapi-{s_name}",
                        s_data["queried"],
                        s_data["md"],
                        1 if s_data["has_aio"] else 0,
                        1 if scored["brand_mentioned"] else 0,
                        scored["brand_rank"],
                        scored["explicit_list_rank"],
                        scored["mention_order"],
                        scored["competitor_mention_count"],
                        scored["rank_display"],
                        1 if scored["brand_cited"] else 0,
                        scored["brand_organic_position"],
                        json.dumps(scored["citations"]),
                        json.dumps(s_data.get("fanout", [])),
                        json.dumps(s_data.get("organic", [])),
                        json.dumps([]),
                        json.dumps(["ai_overview", "people_also_ask"] if s_name == "ai_overview" else [s_name]),
                        1150,
                    ),
                )

    return {"status": "demo_loaded", "brand": brand}
