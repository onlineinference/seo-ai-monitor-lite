from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "gclid",
    "fbclid",
    "msclkid",
    "srsltid",
    "ref",
}

UGC_DOMAINS = {
    "reddit.com",
    "quora.com",
    "stackoverflow.com",
    "stackexchange.com",
    "github.com",
    "news.ycombinator.com",
    "youtube.com",
    "medium.com",
    "substack.com",
}

REVIEW_DIRECTORY_DOMAINS = {
    "g2.com",
    "capterra.com",
    "trustradius.com",
    "trustpilot.com",
    "gartner.com",
    "forrester.com",
    "clutch.co",
    "tripadvisor.com",
    "yelp.com",
}


def canonicalize_url(raw_url: str) -> str:
    if not raw_url:
        return ""
    try:
        parsed = urlparse(raw_url.strip())
        if not parsed.scheme:
            parsed = urlparse("https://" + raw_url.strip())
        scheme = "https" if parsed.scheme in ("http", "https") else parsed.scheme
        netloc = parsed.netloc.lower().removeprefix("www.")
        path = parsed.path or "/"
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
        clean_qs = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if k.lower() not in TRACKING_PARAMS and not k.lower().startswith("utm_")
        ]
        return urlunparse((scheme, netloc, path, "", urlencode(sorted(clean_qs)), ""))
    except Exception:
        return raw_url.strip()


def extract_domain(raw_url: str, fallback_title: str = "") -> str:
    if raw_url:
        try:
            netloc = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}").netloc.lower()
            netloc = netloc.removeprefix("www.")
            if netloc:
                return netloc
        except Exception:
            pass
    if fallback_title and "." in fallback_title and " " not in fallback_title.strip():
        return fallback_title.strip().lower().removeprefix("www.")
    return "unknown"


def is_local_pack_url(raw_url: str) -> bool:
    if not raw_url:
        return False
    try:
        parsed = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}")
        host = parsed.netloc.lower().removeprefix("www.")
        path = parsed.path.lower()
        if host in ("maps.google.com", "maps.app.goo.gl"):
            return True
        if host == "google.com" and path.startswith(("/maps", "/searchviewer", "/local", "/viewer/place")):
            return True
    except Exception:
        pass
    return False


def classify_domain_category(
    domain: str,
    owned_domain: str,
    competitor_domains: set[str],
    url: str = "",
    domain_overrides: dict[str, str] | None = None,
) -> str:
    if url and is_local_pack_url(url):
        return "local_pack"
    d = domain.lower().removeprefix("www.")
    if domain_overrides is None:
        try:
            from app.config import get_settings
            from app.db import get_active_calibration

            if get_settings().resolved_sqlite_path().exists():
                domain_overrides = get_active_calibration().get("domain_overrides") or {}
        except Exception:
            domain_overrides = {}
    if domain_overrides:
        for ov_dom, ov_cat in domain_overrides.items():
            clean_ov = extract_domain(ov_dom)
            if clean_ov and clean_ov != "unknown" and (d == clean_ov or d.endswith(f".{clean_ov}")):
                return str(ov_cat)
    owned = extract_domain(owned_domain)
    if owned and owned != "unknown" and (d == owned or d.endswith(f".{owned}")):
        return "owned"
    for comp in competitor_domains:
        cd = extract_domain(comp)
        if cd and cd != "unknown" and (d == cd or d.endswith(f".{cd}")):
            return "competitor"
    if any(d == u or d.endswith(f".{u}") for u in UGC_DOMAINS):
        return "ugc_community"
    if any(d == r or d.endswith(f".{r}") for r in REVIEW_DIRECTORY_DOMAINS):
        return "review_directory"
    return "editorial"


def _compile_patterns(terms: list[str]) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    for raw in terms:
        cleaned = (raw or "").strip()
        if not cleaned:
            continue
        patterns.append(re.compile(rf"(?i)(?<![a-z0-9]){re.escape(cleaned)}(?![a-z0-9])"))
    return patterns


def _first_offset(text: str, patterns: list[re.Pattern[str]]) -> int | None:
    best: int | None = None
    for pat in patterns:
        m = pat.search(text)
        if m and (best is None or m.start() < best):
            best = m.start()
    return best


def _numbered_list_rank(text: str, patterns: list[re.Pattern[str]]) -> int | None:
    numbered_re = re.compile(r"^\s*(?:#+\s*)?(\d{1,2})[\.\)]\s+(.+)$", re.MULTILINE)
    for match in numbered_re.finditer(text):
        if any(p.search(match.group(2)) for p in patterns):
            return int(match.group(1))
    return None


def score_surface_response(
    *,
    raw_markdown: str,
    citations: list[dict[str, Any]],
    organic_top10: list[dict[str, Any]],
    brand: dict[str, Any],
    domain_overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Deterministic brand mention, explicit list rank vs. mention order, citation category, and organic rank."""
    if domain_overrides is None:
        try:
            from app.db import get_active_calibration

            domain_overrides = get_active_calibration().get("domain_overrides") or {}
        except Exception:
            domain_overrides = {}
    owned_domain = extract_domain(brand.get("domain", ""))
    aliases = [str(a) for a in (brand.get("aliases") or []) if a]
    competitors = brand.get("competitors") or []

    brand_terms = [t for t in [brand.get("name", ""), owned_domain, *aliases] if t and t != "unknown"]
    brand_patterns = _compile_patterns(brand_terms)

    first_off = _first_offset(raw_markdown, brand_patterns)
    brand_mentioned = first_off is not None
    explicit_list_rank = _numbered_list_rank(raw_markdown, brand_patterns) if brand_mentioned else None

    entity_offsets: list[tuple[str, int]] = []
    if first_off is not None:
        entity_offsets.append(("__brand__", first_off))

    comp_domains: set[str] = set()
    competitors_mentioned: list[dict[str, Any]] = []
    for comp in competitors:
        cname = str(comp.get("name") or "").strip()
        cdom = extract_domain(str(comp.get("domain") or ""))
        if cdom and cdom != "unknown":
            comp_domains.add(cdom)
        cterms = [t for t in [cname, cdom, *(comp.get("aliases") or [])] if t and t != "unknown"]
        cpats = _compile_patterns(cterms)
        coff = _first_offset(raw_markdown, cpats)
        if coff is not None:
            competitors_mentioned.append(
                {
                    "name": cname or cdom,
                    "domain": cdom,
                    "explicit_list_rank": _numbered_list_rank(raw_markdown, cpats),
                    "_offset": coff,
                }
            )
            entity_offsets.append((cname or cdom, coff))

    entity_offsets.sort(key=lambda pair: pair[1])
    order_map = {name: idx + 1 for idx, (name, _) in enumerate(entity_offsets)}
    comp_count = len(competitors_mentioned)

    mention_order: int | None = None
    rank_display: str | None = None
    if brand_mentioned:
        mention_order = order_map.get("__brand__", 1)
        if explicit_list_rank is not None:
            rank_display = f"List #{explicit_list_rank}"
        elif comp_count > 0:
            rank_display = f"Order {mention_order}/{comp_count + 1}"

    for cm in competitors_mentioned:
        cm["mention_order"] = order_map.get(cm["name"], 1)
        cm.pop("_offset", None)

    categorized_citations: list[dict[str, Any]] = []
    owned_citation_count = 0
    for idx, cit in enumerate(citations):
        raw_url = str(cit.get("url") or cit.get("canonical_url") or "")
        canon = canonicalize_url(raw_url)
        dom = extract_domain(raw_url, str(cit.get("title") or ""))
        category = classify_domain_category(
            dom,
            owned_domain,
            comp_domains,
            url=raw_url,
            domain_overrides=domain_overrides,
        )
        if category == "owned":
            owned_citation_count += 1
        categorized_citations.append(
            {
                "index": int(cit.get("index") or (idx + 1)),
                "url": raw_url,
                "canonical_url": canon,
                "domain": dom,
                "title": str(cit.get("title") or ""),
                "snippet": str(cit.get("snippet") or ""),
                "category": category,
            }
        )

    brand_organic_position: int | None = None
    for org in organic_top10:
        odom = extract_domain(str(org.get("link") or org.get("domain") or ""))
        if owned_domain and owned_domain != "unknown" and (
            odom == owned_domain or odom.endswith(f".{owned_domain}")
        ):
            brand_organic_position = int(org.get("position") or 1)
            break

    return {
        "brand_mentioned": brand_mentioned,
        "brand_rank": explicit_list_rank,  # Only populated when explicitly ranked in a numbered list
        "explicit_list_rank": explicit_list_rank,
        "mention_order": mention_order,
        "competitor_mention_count": comp_count,
        "rank_display": rank_display,
        "brand_cited": owned_citation_count > 0,
        "owned_citation_count": owned_citation_count,
        "brand_organic_position": brand_organic_position,
        "competitors_mentioned": competitors_mentioned,
        "citations": categorized_citations,
    }
