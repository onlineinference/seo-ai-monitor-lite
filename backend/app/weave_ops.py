from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
from typing import Any

import weave
from openai import AsyncOpenAI
from weave.flow.annotation_spec import AnnotationSpec

from app.config import get_settings, redact_secrets
from app.db import (
    get_active_calibration,
    get_app_state,
    get_brand_profile,
    get_conn,
    get_domain_overrides,
    jloads,
    list_calibration_versions,
    set_app_state,
)
from app.scorer import score_surface_response

logger = logging.getLogger(__name__)

VALID_FRAMINGS = (
    "recommended_leader",
    "viable_alternative",
    "neutral_mention",
    "negative_caveat",
    "not_mentioned",
)
VALID_BRIDGE_VERDICTS = ("same_intent", "related_but_broad", "wrong_intent")
VALID_DOMAIN_CATEGORIES = (
    "owned",
    "competitor",
    "ugc_community",
    "review_directory",
    "editorial",
    "local_pack",
)

_weave_client: Any = None
_weave_project_key: str = ""
_published_spec_uris: dict[str, str] = {}


def _surface_call_display(call: Any) -> str:
    inputs = getattr(call, "inputs", {}) or {}
    surface = str(inputs.get("surface") or "surface")
    prompt = str(inputs.get("prompt_text") or "")[:58]
    return f"[{surface}] {prompt}"


def _bridge_call_display(call: Any) -> str:
    inputs = getattr(call, "inputs", {}) or {}
    src = str(inputs.get("source_text") or "")[:34]
    gsc = str(inputs.get("candidate_gsc_query") or "")[:30]
    return f"[bridge] {src} -> {gsc}"


def ensure_weave_ready() -> Any:
    """Initializes W&B Weave and publishes scoped AnnotationSpec schemas once per process."""
    global _weave_client, _weave_project_key
    settings = get_settings()
    api_key = settings.wandb_api_key.strip()
    if not api_key:
        return None

    target_project = settings.weave_project_path
    if _weave_client is not None and _weave_project_key == target_project:
        return _weave_client

    try:
        os.environ["WANDB_API_KEY"] = api_key
        client = weave.init(target_project)
        _weave_client = client
        _weave_project_key = target_project
        _publish_annotation_specs(client)
        return client
    except Exception as exc:
        logger.warning("Weave initialization skipped: %s", redact_secrets(exc))
        return None


def _weave_project_id(client: Any) -> str:
    """Returns 'entity/project' for the active Weave client.

    Weave versions differ on whether this is a `project_id` property or a `_project_id()`
    method, so both are tried before falling back to the configured path.
    """
    for attr in ("project_id", "_project_id"):
        val = getattr(client, attr, None) if client is not None else None
        if callable(val):
            try:
                val = val()
            except Exception:
                val = None
        if isinstance(val, str) and val.strip():
            return val.strip()
    return get_settings().weave_project_path


def _same_weave_project(a: str, b: str) -> bool:
    """Compares two 'entity/project' paths; when either has no entity, only the project is compared."""
    a, b = a.strip().strip("/"), b.strip().strip("/")
    if "/" in a and "/" in b:
        return a == b
    return a.rsplit("/", 1)[-1] == b.rsplit("/", 1)[-1]


def reconcile_weave_project() -> dict[str, Any] | None:
    """Drops stored links into Weave when the app has been pointed at a different Weave project.

    Runs, grades and bridge traces each keep the id of the Weave call they were logged to. Those
    ids mean nothing in another project: feedback pushed to them is lost and the "Rate in Weave"
    links open the old project. So when WANDB_PROJECT changes, the links are cleared and each
    item is logged afresh in the new project the next time it is traced or graded. The data
    itself (runs, grades, calibration versions, the pinned canary prompts) is kept, and nothing
    in the old Weave project is deleted.

    Returns a summary when a switch was handled, otherwise None.
    """
    settings = get_settings()
    if not settings.wandb_api_key.strip():
        return None
    configured = settings.weave_project_path

    stored = get_app_state("weave_project")
    recorded = stored
    if not recorded:
        # Databases from before the project was recorded: read it off a stored trace link
        with get_conn() as conn:
            row = conn.execute(
                """
                SELECT weave_trace_url AS url FROM prompt_runs WHERE weave_trace_url != ''
                UNION ALL
                SELECT weave_trace_url AS url FROM bridge_match_traces WHERE weave_trace_url != ''
                LIMIT 1
                """
            ).fetchone()
        found = re.search(r"wandb\.ai/([^/?#]+/[^/?#]+)/", str(row["url"])) if row else None
        recorded = found.group(1) if found else ""

    if not recorded or _same_weave_project(str(recorded), configured):
        if stored != configured:
            set_app_state("weave_project", configured)
        return None

    with get_conn() as conn:
        runs = conn.execute(
            "UPDATE prompt_runs SET weave_call_id = '', weave_trace_url = '' "
            "WHERE weave_call_id != '' OR weave_trace_url != ''"
        ).rowcount
        traces = conn.execute("DELETE FROM bridge_match_traces").rowcount
        # updated_at is left alone: the grade itself has not changed
        grades = conn.execute(
            "UPDATE human_annotations SET weave_call_id = '', weave_feedback_ids_json = '[]' "
            "WHERE weave_call_id != '' OR weave_feedback_ids_json NOT IN ('', '[]')"
        ).rowcount
    # An empty map (not a missing key) so the pin is not read back from an old version row
    set_app_state("cohort_dataset_refs", {})
    set_app_state("weave_project", configured)
    summary = {
        "from_project": str(recorded),
        "to_project": configured,
        "runs_unlinked": int(runs),
        "bridge_traces_removed": int(traces),
        "grades_unlinked": int(grades),
    }
    set_app_state("weave_project_switch", summary)
    logger.warning("Weave project changed, stored Weave links cleared: %s", summary)
    return summary


def get_weave_urls() -> dict[str, str]:
    settings = get_settings()
    if not settings.wandb_api_key.strip():
        return {"project_url": "", "traces_url": "", "evaluations_url": ""}
    proj_id = _weave_project_id(ensure_weave_ready())
    base = f"https://wandb.ai/{proj_id}/weave"
    return {
        "project_url": base,
        "traces_url": f"{base}/traces",
        "evaluations_url": f"{base}/evaluations",
    }


def _publish_annotation_specs(client: Any) -> None:
    """Publishes multi-aspect AnnotationSpecs scoped via op_scope to our 2 judged ops."""
    global _published_spec_uris
    proj_id = _weave_project_id(client)

    surface_scope = [f"weave:///{proj_id}/op/seo_monitor.judge_surface_answer:*"]
    bridge_scope = [f"weave:///{proj_id}/op/seo_monitor.match_search_bridge:*"]

    specs = [
        (
            "mention_rank_ok",
            AnnotationSpec(
                name="mention_rank_ok",
                description="Did the scorer accurately detect brand mention and list rank/order?",
                field_schema={"type": "boolean"},
                op_scope=surface_scope,
            ),
        ),
        (
            "citation_bucket_ok",
            AnnotationSpec(
                name="citation_bucket_ok",
                description="Are cited domains categorized into the right bucket (owned/competitor/UGC/directory/editorial)?",
                field_schema={"type": "boolean"},
                op_scope=surface_scope,
            ),
        ),
        (
            "human_framing",
            AnnotationSpec(
                name="human_framing",
                description="Ground-truth brand framing in this AI answer.",
                field_schema={"type": "string", "enum": list(VALID_FRAMINGS)},
                op_scope=surface_scope,
            ),
        ),
        (
            "scorer_note",
            AnnotationSpec(
                name="scorer_note",
                description="Why the scorer was wrong or what rule/few-shot should change.",
                field_schema={"type": "string", "maxLength": 280},
                op_scope=surface_scope,
            ),
        ),
        (
            "bridge_verdict",
            AnnotationSpec(
                name="bridge_verdict",
                description="Does this prompt or AI fan-out sub-query belong to this GSC keyword & page?",
                field_schema={"type": "string", "enum": list(VALID_BRIDGE_VERDICTS)},
                op_scope=bridge_scope,
            ),
        ),
        (
            "bridge_note",
            AnnotationSpec(
                name="bridge_note",
                description="Optional note on why this bridge match is valid or wrong.",
                field_schema={"type": "string", "maxLength": 280},
                op_scope=bridge_scope,
            ),
        ),
    ]

    for obj_id, spec in specs:
        try:
            ref = weave.publish(spec, name=obj_id)
            uri_fn = getattr(ref, "uri", None)
            _published_spec_uris[spec.name] = uri_fn() if callable(uri_fn) else str(ref)
        except Exception as exc:
            logger.debug("AnnotationSpec publish skipped for %s: %s", obj_id, exc)


def _heuristic_brand_framing(
    raw_markdown: str,
    scored: dict[str, Any],
    few_shots: list[dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Deterministic fallback framing classifier (also honors exact prompt few-shot corrections offline)."""
    if not scored.get("brand_mentioned"):
        return "not_mentioned", "Brand not mentioned in surface response."

    lower_md = raw_markdown.lower()
    for fs in few_shots or []:
        excerpt = str(fs.get("answer_excerpt") or "").strip().lower()[:80]
        target_label = str(fs.get("human_framing") or "")
        if excerpt and excerpt in lower_md and target_label in VALID_FRAMINGS:
            return target_label, f"Calibrated from human few-shot example ({fs.get('note') or 'exact pattern'})."

    caveat_terms = ("drawback", "expensive", "complaint", "strict", "downside", "limited", "warning", "avoid")
    leader_terms = ("top choice", "premier", "best overall", "gold standard", "most reputable", "leading", "standout")

    if any(t in lower_md for t in caveat_terms) and not scored.get("brand_cited"):
        return "negative_caveat", "Response highlights caveats or limitations without citing owned domain."
    if scored.get("explicit_list_rank") == 1 or any(t in lower_md for t in leader_terms):
        return "recommended_leader", "Brand is positioned #1 or praised with strong leadership cues."
    if (scored.get("competitor_mention_count") or 0) >= 1:
        return "viable_alternative", "Brand is recommended alongside peer competitors."
    return "neutral_mention", "Brand is referenced factually without strong comparative endorsement."


# Judge calls that fell back to the heuristic since the process started. Calibration reads
# this before and after a run: a comparison scored partly by the fallback is not a comparison
# of judge settings, so the run is rejected instead of being reported as a result.
_judge_failure_count = 0
_judge_last_error = ""

# The judge is asked for temperature 0. If the judge model rejects an explicit temperature,
# this is switched off once and later calls leave the parameter out.
_judge_accepts_temperature = True


def get_judge_settings() -> dict[str, Any]:
    """How the framing judge is run, for display next to any number it produces."""
    settings = get_settings()
    return {
        "model": settings.judge_model or "gpt-5.4-mini",
        "passes": max(1, int(settings.judge_passes or 1)),
        "temperature": 0 if _judge_accepts_temperature else None,
    }


def _majority_framing(labels: list[str]) -> tuple[str, dict[str, int]]:
    """The label most passes chose, plus the vote count per label.

    A tie goes to the label that appeared first in pass order, so the same set of replies
    always gives the same result.
    """
    votes: dict[str, int] = {}
    for label in labels:
        votes[label] = votes.get(label, 0) + 1
    top = max(votes.values())
    winner = next(label for label in labels if votes[label] == top)
    return winner, votes


async def judge_brand_framing(
    *,
    prompt_text: str,
    raw_markdown: str,
    scored: dict[str, Any],
    brand: dict[str, Any],
    few_shots: list[dict[str, Any]] | None = None,
) -> tuple[str, str, dict[str, int]]:
    """Judges one answer several times and returns (majority label, rationale, votes).

    The judge does not always give the same label twice, so a single pass is a sample, not a
    measurement. Raises only when every pass failed; a partial failure is logged and the
    passes that answered decide.
    """
    passes = get_judge_settings()["passes"]
    results = await asyncio.gather(
        *(
            _llm_brand_framing(
                prompt_text=prompt_text,
                raw_markdown=raw_markdown,
                scored=scored,
                brand=brand,
                few_shots=few_shots,
            )
            for _ in range(passes)
        ),
        return_exceptions=True,
    )
    answered = [r for r in results if not isinstance(r, BaseException)]
    failed = [r for r in results if isinstance(r, BaseException)]
    if not answered:
        raise failed[-1]
    if failed:
        logger.warning(
            "Framing judge: %d of %d passes failed (%s); the label comes from the rest",
            len(failed),
            passes,
            redact_secrets(failed[-1]),
        )
    label, votes = _majority_framing([lb for lb, _ in answered])
    rationale = next(why for lb, why in answered if lb == label)
    return label, rationale, votes


async def classify_brand_framing_detail(
    *,
    prompt_text: str,
    raw_markdown: str,
    scored: dict[str, Any],
    brand: dict[str, Any],
    few_shots: list[dict[str, Any]] | None = None,
) -> tuple[str, str, dict[str, int]]:
    """LLM-as-a-Judge framing classifier, returning (label, rationale, votes per label).

    Falls back to the deterministic heuristic when there is no API key or every judge pass
    fails, so a scan never stops on a judge error. The failure is logged and counted. Votes
    are empty whenever the judge did not answer.
    """
    global _judge_failure_count, _judge_last_error
    if not scored.get("brand_mentioned") or not raw_markdown.strip():
        return "not_mentioned", "Brand was not mentioned in the surface response.", {}

    # Inside a Weave evaluation the few-shots arrive as Weave's traced list type, which
    # cannot be sliced. Everything downstream works on plain lists and dicts.
    few_shots = [dict(fs) for fs in (few_shots or [])]

    if not get_settings().openai_api_key.strip():
        return (*_heuristic_brand_framing(raw_markdown, scored, few_shots), {})

    try:
        return await judge_brand_framing(
            prompt_text=prompt_text,
            raw_markdown=raw_markdown,
            scored=scored,
            brand=brand,
            few_shots=few_shots,
        )
    except Exception as exc:
        _judge_failure_count += 1
        _judge_last_error = redact_secrets(exc)
        logger.warning("LLM framing judge failed, heuristic used instead: %s", _judge_last_error)
        return (*_heuristic_brand_framing(raw_markdown, scored, few_shots), {})


async def classify_brand_framing(
    *,
    prompt_text: str,
    raw_markdown: str,
    scored: dict[str, Any],
    brand: dict[str, Any],
    few_shots: list[dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """classify_brand_framing_detail without the vote counts."""
    label, rationale, _votes = await classify_brand_framing_detail(
        prompt_text=prompt_text,
        raw_markdown=raw_markdown,
        scored=scored,
        brand=brand,
        few_shots=few_shots,
    )
    return label, rationale


async def _llm_brand_framing(
    *,
    prompt_text: str,
    raw_markdown: str,
    scored: dict[str, Any],
    brand: dict[str, Any],
    few_shots: list[dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """One judge call. Raises if the call fails or the reply is not a usable framing label."""
    global _judge_accepts_temperature
    settings = get_settings()
    few_shot_block = ""
    if few_shots:
        lines = [
            "\nHUMAN CALIBRATION CORRECTIONS FOR THIS BRAND (follow these precedents closely):"
        ]
        for idx, fs in enumerate(few_shots[:6], start=1):
            lines.append(
                f"{idx}. Prompt: \"{fs.get('prompt_text', '')[:120]}\"\n"
                f"   Answer snippet: \"{fs.get('answer_excerpt', '')[:220]}\"\n"
                f"   Previous wrong label: {fs.get('wrong_framing')} -> Correct human label: {fs.get('human_framing')}\n"
                f"   Human grader note: {fs.get('note') or 'Match human label criteria.'}"
            )
        few_shot_block = "\n".join(lines) + "\n"

    sys_prompt = (
        "You are an objective SEO & AI Search brand framing evaluator.\n"
        "Classify how the target brand is framed in the AI answer into strictly one of:\n"
        "- recommended_leader: Explicitly praised as the #1 pick, premier specialist, or clear leader.\n"
        "- viable_alternative: Recommended positively as one of several good options for the user's need.\n"
        "- neutral_mention: Listed briefly, directory-style, or factually without endorsement.\n"
        "- negative_caveat: Framed primarily around limitations, complaints, high fees, or restrictions.\n"
        + few_shot_block
        + 'Return strict JSON: {"framing": "viable_alternative", "rationale": "One concise sentence."}'
    )

    brand_name = brand.get("name", "Brand")
    aliases = ", ".join(brand.get("aliases") or [])
    user_msg = (
        f"Target Brand: {brand_name} (domain: {brand.get('domain', '')}, aliases: {aliases})\n"
        f"Deterministic signals: rank_display={scored.get('rank_display')}, "
        f"brand_cited={scored.get('brand_cited')}, competitors={scored.get('competitor_mention_count')}\n"
        f"User Prompt: {prompt_text}\n\n"
        f"AI Answer:\n{raw_markdown[:3600]}"
    )

    client = AsyncOpenAI(api_key=settings.openai_api_key)
    request: dict[str, Any] = {
        "model": settings.judge_model or "gpt-5.4-mini",
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_msg},
        ],
        "max_completion_tokens": 160,
    }
    if _judge_accepts_temperature:
        request["temperature"] = 0
    try:
        resp = await client.chat.completions.create(**request)
    except Exception as exc:
        if "temperature" not in request or "temperature" not in str(exc).lower():
            raise
        # This judge model does not take an explicit temperature. Run it at its default from
        # now on; the majority vote over several passes still applies.
        _judge_accepts_temperature = False
        logger.warning(
            "Judge model %s rejected temperature=0; using its default temperature", request["model"]
        )
        request.pop("temperature")
        resp = await client.chat.completions.create(**request)
    content = resp.choices[0].message.content or ""
    parsed = json.loads(content) if content.strip() else {}
    label = str(parsed.get("framing") or "").strip()
    if label not in VALID_FRAMINGS or label == "not_mentioned":
        # An empty or off-list reply is a failed judgment, not a neutral one
        raise ValueError(
            f"framing judge returned no usable label "
            f"(finish_reason={resp.choices[0].finish_reason}, reply={content[:80]!r})"
        )
    return label, str(parsed.get("rationale") or "").strip()[:260]


# ============================================================================
# COARSE JUDGED OP #1: Surface Answer Scoring + Calibrated Brand Framing
# ============================================================================
@weave.op(
    name="seo_monitor.judge_surface_answer",
    call_display_name=_surface_call_display,
)
async def judge_surface_answer(
    *,
    prompt_text: str,
    surface: str,
    raw_markdown: str,
    citations: list[dict[str, Any]],
    organic_top10: list[dict[str, Any]],
    brand: dict[str, Any],
    calibration_version: int = 0,
    domain_overrides: dict[str, str] | None = None,
    framing_few_shots: list[dict[str, Any]] | None = None,
    stored_judgment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Scores one AI answer and judges how it frames the brand.

    `stored_judgment` is set when a run that was judged earlier is logged to Weave after the
    fact (so a person can grade it there). The framing the app already shows is recorded as
    is. Judging again would replace the label the person is grading with a fresh one, and the
    judge does not always return the same label twice.
    """
    scored = score_surface_response(
        raw_markdown=raw_markdown,
        citations=citations,
        organic_top10=organic_top10,
        brand=brand,
        domain_overrides=domain_overrides or {},
    )
    stored_label = str((stored_judgment or {}).get("framing") or "")
    if scored.get("brand_mentioned") and stored_label in VALID_FRAMINGS and stored_label != "not_mentioned":
        framing = stored_label
        rationale = str((stored_judgment or {}).get("framing_rationale") or "")
        votes = dict((stored_judgment or {}).get("framing_votes") or {})
    else:
        framing, rationale, votes = await classify_brand_framing_detail(
            prompt_text=prompt_text,
            raw_markdown=raw_markdown,
            scored=scored,
            brand=brand,
            few_shots=framing_few_shots or [],
        )
    scored["framing"] = framing
    scored["framing_rationale"] = rationale
    # How many judge passes chose each label; empty when the judge did not answer
    scored["framing_votes"] = votes
    scored["calibration_version"] = calibration_version
    return scored


async def execute_surface_judgment(
    *,
    prompt_text: str,
    surface: str,
    raw_markdown: str,
    citations: list[dict[str, Any]],
    organic_top10: list[dict[str, Any]],
    brand: dict[str, Any],
    cal: dict[str, Any] | None = None,
    stored_judgment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Runs judge_surface_answer and attaches weave_call_id + weave_trace_url when Weave is enabled.

    Pass `stored_judgment` to log an already-judged run without judging it again.
    """
    active_cal = cal or get_active_calibration()
    client = ensure_weave_ready()
    kwargs: dict[str, Any] = {
        "prompt_text": prompt_text,
        "surface": surface,
        "raw_markdown": raw_markdown,
        "citations": citations,
        "organic_top10": organic_top10,
        "brand": brand,
        "calibration_version": int(active_cal["version_id"]),
        "domain_overrides": get_domain_overrides(),
        "framing_few_shots": active_cal.get("framing_few_shots") or [],
    }
    if stored_judgment:
        kwargs["stored_judgment"] = stored_judgment

    weave_call_id = ""
    weave_trace_url = ""
    if client is not None and hasattr(judge_surface_answer, "call"):
        try:
            scored, call = await judge_surface_answer.call(**kwargs)
            weave_call_id = str(getattr(call, "id", "") or "")
            weave_trace_url = str(getattr(call, "ui_url", "") or "")
            if not weave_trace_url and weave_call_id:
                proj = _weave_project_id(client)
                weave_trace_url = f"https://wandb.ai/{proj}/r/call/{weave_call_id}"
        except Exception as exc:
            logger.warning("Weave trace call fallback: %s", redact_secrets(exc))
            scored = await judge_surface_answer(**kwargs)
    else:
        scored = await judge_surface_answer(**kwargs)

    return {
        **scored,
        "weave_call_id": weave_call_id,
        "weave_trace_url": weave_trace_url,
    }


# ============================================================================
# COARSE JUDGED OP #2: Search Console Bridge Match Decision
# ============================================================================
@weave.op(
    name="seo_monitor.match_search_bridge",
    call_display_name=_bridge_call_display,
)
def match_search_bridge(
    *,
    source_text: str,
    source_kind: str,
    candidate_gsc_query: str,
    top_page: str,
    match_method: str,
    similarity: float,
    token_similarity: float,
    embedding_cosine: float | None,
    calibration_version: int = 0,
    min_embedding_score: float = 0.78,
    min_token_score: float = 0.48,
    embedding_veto_floor: float = 0.70,
) -> dict[str, Any]:
    """Records one link the production matcher made, so a human can grade it in Weave.

    The decision itself is taken by bridge._GscMatchIndex.match. This op only logs that
    decision with the scores and thresholds behind it; it must not re-derive it, or the
    trace could disagree with what the app actually showed.
    """
    return {
        "candidate_gsc_query": candidate_gsc_query,
        "top_page": top_page,
        "match_method": match_method,
        "score": round(similarity, 3),
        "token_similarity": round(token_similarity, 4),
        "embedding_cosine": round(embedding_cosine, 4) if embedding_cosine is not None else None,
        "calibration_version": calibration_version,
    }


def make_bridge_target_key(source_text: str, candidate_query: str) -> str:
    return f"bridge:{source_text.strip().lower()}::{candidate_query.strip().lower()}"


def ensure_bridge_trace_logged(
    *,
    source_text: str,
    source_kind: str,
    candidate_gsc_query: str,
    top_page: str,
    match_method: str,
    similarity: float,
    token_similarity: float,
    embedding_cosine: float | None,
    cal: dict[str, Any] | None = None,
    force_trace: bool = False,
) -> tuple[str, str]:
    """Logs a unique bridge match to Weave once per calibration version and caches its call ID."""
    src_norm = source_text.strip().lower()
    q_norm = candidate_gsc_query.strip().lower()
    if not src_norm or not q_norm or (src_norm == q_norm and not force_trace):
        return "", ""

    active_cal = cal or get_active_calibration()
    ver = int(active_cal["version_id"])

    with get_conn() as conn:
        cached = conn.execute(
            """
            SELECT weave_call_id, weave_trace_url
            FROM bridge_match_traces
            WHERE source_norm = ? AND normalized_query = ? AND scorer_version = ?
            """,
            (src_norm, q_norm, ver),
        ).fetchone()
    if cached and cached["weave_call_id"]:
        return str(cached["weave_call_id"]), str(cached["weave_trace_url"])

    client = ensure_weave_ready()
    weave_call_id = ""
    weave_trace_url = ""
    if client is not None and hasattr(match_search_bridge, "call"):
        try:
            _, call = match_search_bridge.call(
                source_text=source_text,
                source_kind=source_kind,
                candidate_gsc_query=candidate_gsc_query,
                top_page=top_page,
                match_method=match_method,
                similarity=similarity,
                token_similarity=token_similarity,
                embedding_cosine=embedding_cosine,
                calibration_version=ver,
                min_embedding_score=float(active_cal["min_embedding_score"]),
                min_token_score=float(active_cal["min_token_score"]),
                embedding_veto_floor=float(active_cal["embedding_veto_floor"]),
            )
            weave_call_id = str(getattr(call, "id", "") or "")
            weave_trace_url = str(getattr(call, "ui_url", "") or "")
            if not weave_trace_url and weave_call_id:
                proj = _weave_project_id(client)
                weave_trace_url = f"https://wandb.ai/{proj}/r/call/{weave_call_id}"
        except Exception as exc:
            logger.debug("Bridge Weave trace skipped: %s", redact_secrets(exc))

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO bridge_match_traces (
                source_norm, normalized_query, scorer_version, source_text, source_kind,
                matched_query, top_page, match_method, similarity, embedding_cosine,
                weave_call_id, weave_trace_url
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_norm, normalized_query, scorer_version) DO UPDATE SET
                weave_call_id = CASE WHEN excluded.weave_call_id != '' THEN excluded.weave_call_id ELSE bridge_match_traces.weave_call_id END,
                weave_trace_url = CASE WHEN excluded.weave_trace_url != '' THEN excluded.weave_trace_url ELSE bridge_match_traces.weave_trace_url END
            """,
            (
                src_norm,
                q_norm,
                ver,
                source_text,
                source_kind,
                candidate_gsc_query,
                top_page,
                match_method,
                similarity,
                embedding_cosine,
                weave_call_id,
                weave_trace_url,
            ),
        )
    return weave_call_id, weave_trace_url


# ============================================================================
# BI-DIRECTIONAL HUMAN FEEDBACK + UNDO / PURGE
# ============================================================================
# Weave makes new feedback visible about a second after it is created, and a purge sent before
# then removes nothing and reports no error. A grade saved within this many seconds is treated
# as possibly not visible yet: its purge is sent at once and then repeated in the background,
# so undoing a grade straight after saving it does not leave the annotation behind in Weave.
FRESH_GRADE_SECONDS = 15
_PURGE_RECHECK_DELAYS = (2.0, 5.0)


def _grade_is_fresh(annotation_row: Any) -> bool:
    """True when the stored grade was saved or changed in the last few seconds."""
    if not annotation_row:
        return False
    with get_conn() as conn:
        age = conn.execute(
            "SELECT (julianday('now') - julianday(?)) * 86400.0 AS age",
            (str(annotation_row["updated_at"] or ""),),
        ).fetchone()["age"]
    return age is None or float(age) < FRESH_GRADE_SECONDS


def _recheck_purged_feedback(call: Any, feedback_ids: list[str]) -> None:
    """Purges again any of the given feedback objects that became visible after the first purge."""
    for delay in _PURGE_RECHECK_DELAYS:
        time.sleep(delay)
        try:
            # refresh() always asks the server; execute() would return a cached list
            still_there = {str(fb.id) for fb in call.feedback.refresh()} & set(feedback_ids)
            for fid in still_there:
                call.feedback.purge(fid)
        except Exception as exc:
            logger.warning("Weave feedback purge re-check failed: %s", redact_secrets(exc))
            return


def _purge_weave_feedback(call: Any, feedback_ids: list[Any], *, recheck: bool) -> int:
    """Purges feedback objects from a Weave call by id. Returns how many were sent for purging."""
    ids = [str(fid) for fid in feedback_ids if fid]
    sent = 0
    for fid in ids:
        try:
            call.feedback.purge(fid)
            sent += 1
        except Exception as exc:
            logger.warning("Weave feedback purge failed: %s", redact_secrets(exc))
    if recheck and ids:
        threading.Thread(target=_recheck_purged_feedback, args=(call, ids), daemon=True).start()
    return sent


def _push_feedback_to_weave_call(
    weave_call_id: str,
    prior_feedback_ids: list[str],
    fields: list[tuple[str, Any]],
    prior_is_fresh: bool = False,
) -> list[str]:
    client = ensure_weave_ready()
    if client is None or not weave_call_id:
        return []

    new_ids: list[str] = []
    try:
        if hasattr(client, "flush"):
            client.flush()
        call = client.get_call(weave_call_id)
        _purge_weave_feedback(call, prior_feedback_ids, recheck=prior_is_fresh)

        for spec_name, val in fields:
            if val is None or val == "":
                continue
            spec_uri = _published_spec_uris.get(spec_name)
            kwargs: dict[str, Any] = {
                "feedback_type": f"wandb.annotation.{spec_name}",
                "payload": {"value": val},
            }
            if spec_uri:
                kwargs["annotation_ref"] = spec_uri
            fb_res = call.feedback.add(**kwargs)
            fid = str(getattr(fb_res, "id", "") or (fb_res if isinstance(fb_res, str) else ""))
            if fid:
                new_ids.append(fid)
    except Exception as exc:
        logger.warning("Weave call.feedback.add failed: %s", redact_secrets(exc))
    return new_ids


def _refresh_stored_citation_categories(domain_overrides: dict[str, str]) -> None:
    """Re-categorizes stored citations across prompt_runs immediately when domain_overrides change."""
    brand = get_brand_profile()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, raw_markdown, citations_json, organic_top10_json FROM prompt_runs"
        ).fetchall()
        for r in rows:
            cits = jloads(r["citations_json"], [])
            if not cits:
                continue
            scored = score_surface_response(
                raw_markdown=str(r["raw_markdown"] or ""),
                citations=cits,
                organic_top10=jloads(r["organic_top10_json"], []),
                brand=brand,
                domain_overrides=domain_overrides,
            )
            conn.execute(
                "UPDATE prompt_runs SET brand_cited = ?, citations_json = ? WHERE id = ?",
                (1 if scored["brand_cited"] else 0, json.dumps(scored["citations"]), int(r["id"])),
            )


# A grade made by a person is treated as correct: it replaces the judge's label wherever the
# app shows or counts framing, hides or confirms bridge links, and is what the judge and the
# matcher are scored against. A grade submitted by an agent over MCP is only a suggestion.
AGENT_SOURCE = "mcp"
_HUMAN_GRADES_SQL = f"source != '{AGENT_SOURCE}'"


def _refuse_agent_overwrite(source: str, existing: Any) -> None:
    if source == AGENT_SOURCE and existing is not None and str(existing["source"] or "app") != AGENT_SOURCE:
        raise ValueError(
            "A person has already graded this item. An agent's suggestion cannot replace a human grade."
        )


async def record_human_feedback(payload: dict[str, Any]) -> dict[str, Any]:
    """Saves a grade to SQLite and, for a person's grade, pushes it to W&B Weave as annotations."""
    target_type = str(payload.get("target_type") or "surface_run")
    note = str(payload.get("note") or "").strip()[:280]
    cal = get_active_calibration()
    # 'app' is a person grading in the UI. 'mcp' is an agent's suggestion: it is stored and
    # listed, but it corrects nothing, is not sent to Weave and is never used for calibration.
    source = str(payload.get("source") or "app")
    if source not in ("app", AGENT_SOURCE):
        raise ValueError(f"Unsupported grade source: {source}")

    if target_type == "surface_run":
        run_id = int(payload.get("prompt_run_id") or 0)
        if run_id <= 0:
            raise ValueError("prompt_run_id is required for surface_run feedback")

        with get_conn() as conn:
            rrow = conn.execute(
                """
                SELECT pr.*, p.prompt_text
                FROM prompt_runs pr
                JOIN prompts p ON p.id = pr.prompt_id
                WHERE pr.id = ?
                """,
                (run_id,),
            ).fetchone()
            existing = conn.execute(
                "SELECT * FROM human_annotations WHERE target_key = ?",
                (f"run:{run_id}",),
            ).fetchone()

        if not rrow:
            raise ValueError(f"Prompt run {run_id} not found")
        _refuse_agent_overwrite(source, existing)

        weave_call_id = str(rrow["weave_call_id"] or "")
        weave_trace_url = str(rrow["weave_trace_url"] or "")

        # If this historical run wasn't traced in Weave yet, trace it on-demand so feedback binds to a
        # real Call. The stored judgment is logged as is: the grade is about the label on screen.
        if not weave_call_id and source != AGENT_SOURCE and ensure_weave_ready() is not None:
            brand = get_brand_profile()
            judged = await execute_surface_judgment(
                prompt_text=str(rrow["prompt_text"]),
                surface=str(rrow["surface"]),
                raw_markdown=str(rrow["raw_markdown"]),
                citations=jloads(rrow["citations_json"], []),
                organic_top10=jloads(rrow["organic_top10_json"], []),
                brand=brand,
                cal=cal,
                stored_judgment={
                    "framing": str(rrow["framing"] or ""),
                    "framing_rationale": str(rrow["framing_rationale"] or ""),
                    "framing_votes": jloads(rrow["framing_votes_json"], {}),
                },
            )
            weave_call_id = judged["weave_call_id"]
            weave_trace_url = judged["weave_trace_url"]
            with get_conn() as conn:
                conn.execute(
                    """
                    UPDATE prompt_runs
                    SET framing = ?, framing_rationale = ?, weave_call_id = ?, weave_trace_url = ?
                    WHERE id = ?
                    """,
                    (
                        judged["framing"],
                        judged["framing_rationale"],
                        weave_call_id,
                        weave_trace_url,
                        run_id,
                    ),
                )

        m_ok = payload.get("mention_rank_ok")
        c_ok = payload.get("citation_bucket_ok")
        h_framing = payload.get("human_framing")
        if h_framing and h_framing not in VALID_FRAMINGS:
            raise ValueError(f"Invalid human_framing: {h_framing}")

        dom_override = payload.get("domain_override") or {}
        clean_dom_ov: dict[str, str] = {}
        if isinstance(dom_override, dict):
            for d_k, d_cat in dom_override.items():
                dk = str(d_k or "").strip().lower().removeprefix("www.")
                if dk and str(d_cat) in VALID_DOMAIN_CATEGORIES:
                    clean_dom_ov[dk] = str(d_cat)

        prior_fids = jloads(existing["weave_feedback_ids_json"], []) if existing else []
        new_fids = prior_fids
        if source != AGENT_SOURCE:
            new_fids = await asyncio.to_thread(
                _push_feedback_to_weave_call,
                weave_call_id,
                prior_fids,
                [
                    ("mention_rank_ok", bool(m_ok) if m_ok is not None else None),
                    ("citation_bucket_ok", bool(c_ok) if c_ok is not None else None),
                    ("human_framing", h_framing),
                    ("scorer_note", note),
                ],
                _grade_is_fresh(existing),
            )

        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO human_annotations (
                    target_type, target_key, prompt_run_id, source_text, weave_call_id,
                    weave_feedback_ids_json, mention_rank_ok, citation_bucket_ok,
                    human_framing, domain_override_json, note, source, updated_at
                )
                VALUES ('surface_run', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(target_key) DO UPDATE SET
                    weave_call_id = CASE WHEN excluded.weave_call_id != '' THEN excluded.weave_call_id ELSE human_annotations.weave_call_id END,
                    weave_feedback_ids_json = excluded.weave_feedback_ids_json,
                    mention_rank_ok = excluded.mention_rank_ok,
                    citation_bucket_ok = excluded.citation_bucket_ok,
                    human_framing = excluded.human_framing,
                    domain_override_json = excluded.domain_override_json,
                    note = excluded.note,
                    source = excluded.source,
                    updated_at = datetime('now')
                """,
                (
                    f"run:{run_id}",
                    run_id,
                    str(rrow["prompt_text"]),
                    weave_call_id,
                    json.dumps(new_fids),
                    (1 if m_ok else 0) if m_ok is not None else None,
                    (1 if c_ok else 0) if c_ok is not None else None,
                    h_framing,
                    json.dumps(clean_dom_ov),
                    note,
                    source,
                ),
            )

        # The correction is live from the saved grade onwards (see get_domain_overrides);
        # the calibration version row is deliberately left untouched.
        had_dom_ov = bool(existing and jloads(existing["domain_override_json"], {}))
        if clean_dom_ov or had_dom_ov:
            _refresh_stored_citation_categories(get_domain_overrides())

        out_surf = get_annotation_by_key(f"run:{run_id}") or {}
        out_surf["weave_trace_url"] = weave_trace_url
        return out_surf

    if target_type == "bridge_match":
        source_text = str(payload.get("source_text") or "").strip()
        candidate_query = str(payload.get("candidate_query") or "").strip()
        verdict = str(payload.get("bridge_verdict") or "").strip()
        if not source_text or not candidate_query:
            raise ValueError("source_text and candidate_query are required for bridge_match feedback")
        if verdict not in VALID_BRIDGE_VERDICTS:
            raise ValueError(f"bridge_verdict must be one of {VALID_BRIDGE_VERDICTS}")

        tkey = make_bridge_target_key(source_text, candidate_query)
        with get_conn() as conn:
            existing = conn.execute(
                "SELECT * FROM human_annotations WHERE target_key = ?",
                (tkey,),
            ).fetchone()
        _refuse_agent_overwrite(source, existing)

        from app.bridge import _token_similarity, compute_pair_embedding_cosine

        prior_fids = jloads(existing["weave_feedback_ids_json"], []) if existing else []
        new_fids = prior_fids
        weave_call_id, weave_trace_url = "", ""
        if source != AGENT_SOURCE:
            tok_sim = _token_similarity(source_text, candidate_query)
            emb_cos = compute_pair_embedding_cosine(source_text, candidate_query)
            weave_call_id, weave_trace_url = await asyncio.to_thread(
                ensure_bridge_trace_logged,
                source_text=source_text,
                source_kind=str(payload.get("source_kind") or "fanout"),
                candidate_gsc_query=candidate_query,
                top_page=str(payload.get("top_page") or ""),
                match_method=str(payload.get("match_method") or "token"),
                similarity=float(payload.get("similarity") or tok_sim),
                token_similarity=tok_sim,
                embedding_cosine=emb_cos,
                cal=cal,
                force_trace=True,
            )
            new_fids = await asyncio.to_thread(
                _push_feedback_to_weave_call,
                weave_call_id,
                prior_fids,
                [
                    ("bridge_verdict", verdict),
                    ("bridge_note", note),
                ],
                _grade_is_fresh(existing),
            )

        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO human_annotations (
                    target_type, target_key, source_text, candidate_query,
                    weave_call_id, weave_feedback_ids_json, bridge_verdict,
                    note, source, updated_at
                )
                VALUES ('bridge_match', ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(target_key) DO UPDATE SET
                    weave_call_id = CASE WHEN excluded.weave_call_id != '' THEN excluded.weave_call_id ELSE human_annotations.weave_call_id END,
                    weave_feedback_ids_json = excluded.weave_feedback_ids_json,
                    bridge_verdict = excluded.bridge_verdict,
                    note = excluded.note,
                    source = excluded.source,
                    updated_at = datetime('now')
                """,
                (
                    tkey,
                    source_text,
                    candidate_query,
                    weave_call_id,
                    json.dumps(new_fids),
                    verdict,
                    note,
                    source,
                ),
            )
        out_bridge = get_annotation_by_key(tkey) or {}
        out_bridge["weave_trace_url"] = weave_trace_url
        return out_bridge

    raise ValueError(f"Unsupported target_type: {target_type}")


def undo_human_feedback(annotation_id: int) -> dict[str, Any]:
    """Deletes a human grade locally AND purges its feedback UUIDs from W&B Weave."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM human_annotations WHERE id = ?",
            (annotation_id,),
        ).fetchone()
    if not row:
        raise ValueError(f"Annotation {annotation_id} not found")

    weave_call_id = str(row["weave_call_id"] or "")
    fids = jloads(row["weave_feedback_ids_json"], [])
    dom_ov = jloads(row["domain_override_json"], {})

    purged_in_weave = 0
    client = ensure_weave_ready()
    if client is not None and weave_call_id and fids:
        try:
            call = client.get_call(weave_call_id)
            purged_in_weave = _purge_weave_feedback(call, fids, recheck=_grade_is_fresh(row))
        except Exception as exc:
            logger.warning("Weave feedback purge skipped: %s", redact_secrets(exc))

    with get_conn() as conn:
        conn.execute("DELETE FROM human_annotations WHERE id = ?", (annotation_id,))

    # Removing the grade removes its domain correction; re-categorize stored citations to match
    if dom_ov:
        _refresh_stored_citation_categories(get_domain_overrides())

    return {
        "deleted_id": annotation_id,
        "target_key": str(row["target_key"]),
        "purged_in_weave": purged_in_weave,
    }


def get_annotation_by_key(target_key: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM human_annotations WHERE target_key = ?",
            (target_key,),
        ).fetchone()
    if not row:
        return None
    return _serialize_annotation(row)


def _serialize_annotation(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "target_type": str(row["target_type"]),
        "target_key": str(row["target_key"]),
        "prompt_run_id": row["prompt_run_id"],
        "source_text": str(row["source_text"] or ""),
        "candidate_query": str(row["candidate_query"] or ""),
        "weave_call_id": str(row["weave_call_id"] or ""),
        "mention_rank_ok": bool(row["mention_rank_ok"]) if row["mention_rank_ok"] is not None else None,
        "citation_bucket_ok": bool(row["citation_bucket_ok"]) if row["citation_bucket_ok"] is not None else None,
        "human_framing": row["human_framing"],
        "bridge_verdict": row["bridge_verdict"],
        "domain_override": jloads(row["domain_override_json"], {}),
        "note": str(row["note"] or ""),
        "source": str(row["source"] or "app"),
        "updated_at": str(row["updated_at"]),
    }


def list_human_annotations(limit: int = 100) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM human_annotations ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_serialize_annotation(r) for r in rows]


def load_annotations_lookup() -> tuple[dict[int, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Fast lookup of (surface_annotations_by_run_id, bridge_annotations_by_target_key)."""
    surface_by_run: dict[int, dict[str, Any]] = {}
    bridge_by_key: dict[str, dict[str, Any]] = {}
    with get_conn() as conn:
        # Agent suggestions are left out: only a person's grade overrides the judge or a match
        rows = conn.execute(f"SELECT * FROM human_annotations WHERE {_HUMAN_GRADES_SQL}").fetchall()
    for r in rows:
        item = _serialize_annotation(r)
        if item["target_type"] == "surface_run" and item["prompt_run_id"]:
            surface_by_run[int(item["prompt_run_id"])] = item
        elif item["target_type"] == "bridge_match":
            bridge_by_key[item["target_key"]] = item
    return surface_by_run, bridge_by_key


_ANNOTATION_FIELDS = (
    "mention_rank_ok",
    "citation_bucket_ok",
    "human_framing",
    "scorer_note",
    "bridge_verdict",
    "bridge_note",
)


def _fetch_weave_annotations(client: Any) -> dict[str, list[dict[str, Any]]]:
    """Human annotations in the Weave project, grouped by the call they were made on.

    Asks Weave for the annotations themselves rather than listing calls and reading their
    feedback: the number of calls grows with every scan and evaluation, the number of grades
    does not, and a grade on a call beyond a page limit would otherwise never be seen.
    """
    query = {
        "$expr": {
            "$in": [
                {"$getField": "feedback_type"},
                [{"$literal": f"wandb.annotation.{name}"} for name in _ANNOTATION_FIELDS],
            ]
        }
    }
    items = sorted(
        client.get_feedback(query=query, limit=20000),
        key=lambda fb: str(getattr(fb, "created_at", "") or ""),
    )
    by_call: dict[str, list[dict[str, Any]]] = {}
    for fb in items:
        call_id = str(getattr(fb, "weave_ref", "") or "").rsplit("/", 1)[-1]
        if not call_id:
            continue
        by_call.setdefault(call_id, []).append(
            {
                "id": str(getattr(fb, "id", "") or ""),
                "feedback_type": str(getattr(fb, "feedback_type", "") or ""),
                "payload": dict(getattr(fb, "payload", None) or {}),
            }
        )
    return by_call


def _drop_agent_suggestion(conn: Any, existing: Any) -> Any:
    """Removes an agent's suggestion that a person's Weave grade is about to replace.

    The upserts below merge a Weave grade into the stored row field by field, which is right
    when the stored row is the same person's earlier grade. Merging into an agent's suggestion
    would keep whatever the person did not fill in (the agent's framing, note or domain
    correction) and relabel it as theirs. Returns the row to merge into, or None.
    """
    if existing is not None and str(existing["source"] or "") == AGENT_SOURCE:
        conn.execute("DELETE FROM human_annotations WHERE id = ?", (int(existing["id"]),))
        return None
    return existing


def sync_annotations_from_weave() -> dict[str, int]:
    """Pulls human annotations entered directly in the W&B Weave UI back into SQLite.

    The counts are grades that were new or different in Weave. Grades the app pushed there
    itself come back unchanged and are not counted or rewritten.
    """
    client = ensure_weave_ready()
    if client is None:
        return {"synced_surface": 0, "synced_bridge": 0}

    try:
        if hasattr(client, "flush"):
            client.flush()
        annotations_by_call = _fetch_weave_annotations(client)
    except Exception as exc:
        logger.warning("Weave feedback sync skipped: %s", redact_secrets(exc))
        return {"synced_surface": 0, "synced_bridge": 0}

    with get_conn() as conn:
        run_by_call = {
            str(r["weave_call_id"]): (int(r["id"]), str(r["prompt_text"]))
            for r in conn.execute(
                """
                SELECT pr.id, pr.weave_call_id, p.prompt_text
                FROM prompt_runs pr
                JOIN prompts p ON p.id = pr.prompt_id
                WHERE pr.weave_call_id != ''
                """
            ).fetchall()
        }
        bridge_by_call = {
            str(r["weave_call_id"]): (str(r["source_text"]), str(r["matched_query"]))
            for r in conn.execute(
                "SELECT weave_call_id, source_text, matched_query FROM bridge_match_traces WHERE weave_call_id != ''"
            ).fetchall()
        }

    synced_surface = 0
    synced_bridge = 0

    for cid, fb_list in annotations_by_call.items():
        # Oldest first, so when a field was annotated more than once the latest value is kept
        parsed_vals: dict[str, Any] = {}
        fids: list[str] = []
        for fb in fb_list:
            field_name = fb["feedback_type"].removeprefix("wandb.annotation.")
            val = fb["payload"].get("value")
            if val is not None and val != "":
                parsed_vals[field_name] = val
                if fb["id"]:
                    fids.append(fb["id"])

        if not parsed_vals:
            continue

        if cid in run_by_call:
            run_id, ptxt = run_by_call[cid]
            m_ok = parsed_vals.get("mention_rank_ok")
            c_ok = parsed_vals.get("citation_bucket_ok")
            h_framing = parsed_vals.get("human_framing")
            note = str(parsed_vals.get("scorer_note") or "")
            new_m = (1 if m_ok else 0) if isinstance(m_ok, bool) else None
            new_c = (1 if c_ok else 0) if isinstance(c_ok, bool) else None
            new_f = h_framing if h_framing in VALID_FRAMINGS else None
            if new_m is None and new_c is None and new_f is None and not note:
                continue
            with get_conn() as conn:
                existing = _drop_agent_suggestion(
                    conn,
                    conn.execute(
                        "SELECT * FROM human_annotations WHERE target_key = ?", (f"run:{run_id}",)
                    ).fetchone(),
                )
                if (
                    existing
                    and (new_m is None or new_m == existing["mention_rank_ok"])
                    and (new_c is None or new_c == existing["citation_bucket_ok"])
                    and (new_f is None or new_f == existing["human_framing"])
                    and (not note or note == existing["note"])
                ):
                    # Weave holds the grade the app already has (usually its own, pushed earlier)
                    conn.execute(
                        "UPDATE human_annotations SET weave_feedback_ids_json = ? WHERE id = ?",
                        (json.dumps(fids), int(existing["id"])),
                    )
                    continue
                conn.execute(
                    """
                    INSERT INTO human_annotations (
                        target_type, target_key, prompt_run_id, source_text, weave_call_id,
                        weave_feedback_ids_json, mention_rank_ok, citation_bucket_ok,
                        human_framing, note, source, updated_at
                    )
                    VALUES ('surface_run', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'weave_ui', datetime('now'))
                    ON CONFLICT(target_key) DO UPDATE SET
                        weave_feedback_ids_json = excluded.weave_feedback_ids_json,
                        mention_rank_ok = COALESCE(excluded.mention_rank_ok, human_annotations.mention_rank_ok),
                        citation_bucket_ok = COALESCE(excluded.citation_bucket_ok, human_annotations.citation_bucket_ok),
                        human_framing = COALESCE(excluded.human_framing, human_annotations.human_framing),
                        note = CASE WHEN excluded.note != '' THEN excluded.note ELSE human_annotations.note END,
                        source = 'weave_ui',
                        updated_at = datetime('now')
                    """,
                    (
                        f"run:{run_id}",
                        run_id,
                        ptxt,
                        cid,
                        json.dumps(fids),
                        new_m,
                        new_c,
                        new_f,
                        note,
                    ),
                )
            synced_surface += 1
        elif cid in bridge_by_call:
            src_txt, mq = bridge_by_call[cid]
            verdict = parsed_vals.get("bridge_verdict")
            if verdict not in VALID_BRIDGE_VERDICTS:
                continue
            note = str(parsed_vals.get("bridge_note") or "")
            tkey = make_bridge_target_key(src_txt, mq)
            with get_conn() as conn:
                existing = _drop_agent_suggestion(
                    conn,
                    conn.execute(
                        "SELECT * FROM human_annotations WHERE target_key = ?", (tkey,)
                    ).fetchone(),
                )
                if (
                    existing
                    and verdict == existing["bridge_verdict"]
                    and (not note or note == existing["note"])
                ):
                    conn.execute(
                        "UPDATE human_annotations SET weave_feedback_ids_json = ? WHERE id = ?",
                        (json.dumps(fids), int(existing["id"])),
                    )
                    continue
                conn.execute(
                    """
                    INSERT INTO human_annotations (
                        target_type, target_key, source_text, candidate_query,
                        weave_call_id, weave_feedback_ids_json, bridge_verdict,
                        note, source, updated_at
                    )
                    VALUES ('bridge_match', ?, ?, ?, ?, ?, ?, ?, 'weave_ui', datetime('now'))
                    ON CONFLICT(target_key) DO UPDATE SET
                        weave_feedback_ids_json = excluded.weave_feedback_ids_json,
                        bridge_verdict = excluded.bridge_verdict,
                        note = CASE WHEN excluded.note != '' THEN excluded.note ELSE human_annotations.note END,
                        source = 'weave_ui',
                        updated_at = datetime('now')
                    """,
                    (tkey, src_txt, mq, cid, json.dumps(fids), verdict, note),
                )
            synced_bridge += 1

    return {"synced_surface": synced_surface, "synced_bridge": synced_bridge}


# ============================================================================
# CANARY COMPARISON SET + META-EVALUATION CALIBRATION + ROLLBACK
# ============================================================================
def ensure_canary_prompt_ids(size: int = 12) -> list[int]:
    """Pins a balanced 12-prompt Canary slice across Cited, Mention-Only, Omitted, and Fan-Out prompts.

    The pin is stored once for the whole app, not per calibration version, so every version is
    compared on the same prompts and no version row is edited after creation.
    """
    pinned = get_app_state("canary_prompt_ids")
    if pinned is None:
        # Databases from before app_state kept the pin on the active version row
        pinned = get_active_calibration().get("canary_prompt_ids") or []
    existing_ids = [int(x) for x in pinned if int(x) > 0]
    with get_conn() as conn:
        valid_ids = {int(r["id"]) for r in conn.execute("SELECT id FROM prompts").fetchall()}
        kept = [pid for pid in existing_ids if pid in valid_ids]
        if len(kept) >= min(size, len(valid_ids)) and kept:
            if get_app_state("canary_prompt_ids") != kept[:size]:
                set_app_state("canary_prompt_ids", kept[:size])
            return kept[:size]

        rows = conn.execute(
            """
            SELECT
                p.id,
                MAX(COALESCE(pr.brand_cited, 0)) AS any_cited,
                MAX(COALESCE(pr.brand_mentioned, 0)) AS any_mentioned,
                MAX(CASE WHEN pr.fanout_queries_json != '[]' THEN 1 ELSE 0 END) AS has_fanout
            FROM prompts p
            LEFT JOIN prompt_runs pr ON pr.prompt_id = p.id
            GROUP BY p.id
            ORDER BY p.id ASC
            """
        ).fetchall()

    cited_b = [int(r["id"]) for r in rows if r["any_cited"]]
    mention_only_b = [int(r["id"]) for r in rows if r["any_mentioned"] and not r["any_cited"]]
    fanout_omitted_b = [int(r["id"]) for r in rows if not r["any_mentioned"] and r["has_fanout"]]
    other_b = [int(r["id"]) for r in rows if not r["any_mentioned"] and not r["has_fanout"]]

    picked: list[int] = []
    per_bucket = max(1, size // 4)
    for bucket in (cited_b, mention_only_b, fanout_omitted_b, other_b):
        for pid in bucket[:per_bucket]:
            if pid not in picked:
                picked.append(pid)
    for r in rows:
        pid = int(r["id"])
        if len(picked) >= size:
            break
        if pid not in picked:
            picked.append(pid)

    if picked:
        set_app_state("canary_prompt_ids", picked)
    return picked


class SurfaceScorerCandidateModel(weave.Model):
    """Wraps a candidate Surface Judge configuration as a weave.Model for Weave Evaluations."""

    version_label: str
    calibration_version: int = 0
    domain_overrides: dict[str, str] = {}
    framing_few_shots: list[dict[str, Any]] = []

    @weave.op()
    async def predict(
        self,
        prompt_text: str,
        surface: str,
        raw_markdown: str,
        citations: list[dict[str, Any]],
        brand: dict[str, Any],
    ) -> dict[str, Any]:
        return await judge_surface_answer(
            prompt_text=prompt_text,
            surface=surface,
            raw_markdown=raw_markdown,
            citations=citations,
            organic_top10=[],
            brand=brand,
            calibration_version=self.calibration_version,
            domain_overrides=self.domain_overrides,
            framing_few_shots=self.framing_few_shots,
        )


# Bridge thresholds are only re-tuned once there are enough graded pairs to tune on one half
# and score on the other. Below this, a single grade could swing a site-wide setting.
MIN_BRIDGE_LABELS_FOR_SWEEP = 12
MIN_BRIDGE_LABELS_PER_VERDICT = 3
BRIDGE_THRESHOLD_GRID: tuple[tuple[float, float, float], ...] = tuple(
    (emb, tok, veto)
    for emb in (0.74, 0.78, 0.81, 0.84)
    for tok in (0.45, 0.48, 0.54, 0.60, 0.68)
    for veto in (0.66, 0.70, 0.74, 0.78)
)

# Held for the duration of one calibration run so that the Weave evaluation and the threshold
# sweep score the same production matcher instance (a weave.Model field cannot hold it).
_calibration_matcher: Any = None


class BridgeMatcherCandidateModel(weave.Model):
    """Runs the production bridge matcher under candidate thresholds for Weave Evaluations."""

    version_label: str
    min_embedding_score: float = 0.78
    min_token_score: float = 0.48
    embedding_veto_floor: float = 0.70

    @weave.op()
    def predict(self, source_text: str, candidate_query: str) -> dict[str, Any]:
        from app.bridge import build_bridge_matcher, predict_bridge_link

        matcher = _calibration_matcher or build_bridge_matcher()
        return predict_bridge_link(
            matcher,
            source_text,
            candidate_query,
            min_embedding_score=self.min_embedding_score,
            min_token_score=self.min_token_score,
            embedding_veto_floor=self.embedding_veto_floor,
        )


@weave.op()
def surface_human_agreement_scorer(
    human_framing: str | None,
    is_holdout: bool,
    output: dict[str, Any],
) -> dict[str, Any]:
    if not human_framing:
        return {}
    matched = output.get("framing") == human_framing
    res: dict[str, Any] = {"framing_agreement": matched}
    if is_holdout:
        res["holdout_framing_agreement"] = matched
    return res


@weave.op()
def bridge_human_agreement_scorer(
    human_verdict: str,
    is_holdout: bool,
    output: dict[str, Any],
) -> dict[str, Any]:
    if human_verdict == "related_but_broad":
        return {}
    expected_accept = human_verdict == "same_intent"
    actual_accept = bool(output.get("accepted"))
    res: dict[str, Any] = {
        "bridge_decision_agreement": actual_accept == expected_accept,
        "true_positive": expected_accept and actual_accept,
        "false_positive": (not expected_accept) and actual_accept,
        "false_negative": expected_accept and (not actual_accept),
    }
    if is_holdout:
        res["holdout_bridge_decision_agreement"] = actual_accept == expected_accept
    return res


BridgeThresholds = tuple[float, float, float]  # (min_embedding, min_token, veto_floor)


def _split_bridge_labels(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Splits graded pairs into (tuning, holdout) halves, balanced within each verdict.

    Pairs are ordered by a hash of their key and dealt out alternately, so the split does not
    depend on grading order and both halves see same_intent and wrong_intent examples.
    """
    tuning: list[dict[str, Any]] = []
    holdout: list[dict[str, Any]] = []
    for verdict in ("same_intent", "wrong_intent"):
        group = sorted(
            (r for r in rows if r["human_verdict"] == verdict),
            key=lambda r: hashlib.sha1(
                make_bridge_target_key(r["source_text"], r["candidate_query"]).encode("utf-8")
            ).hexdigest(),
        )
        for pos, r in enumerate(group):
            (holdout if pos % 2 == 1 else tuning).append(r)
    return tuning, holdout


def _bridge_label_metrics(
    rows: list[dict[str, Any]],
    thresholds: BridgeThresholds,
    matcher: Any,
) -> dict[str, float]:
    """Agreement between the production matcher and human same/wrong-intent grades."""
    from app.bridge import predict_bridge_link

    tp = fp = fn = tn = 0
    for r in rows:
        pred = predict_bridge_link(
            matcher,
            r["source_text"],
            r["candidate_query"],
            min_embedding_score=thresholds[0],
            min_token_score=thresholds[1],
            embedding_veto_floor=thresholds[2],
        )["accepted"]
        truth = r["human_verdict"] == "same_intent"
        if pred and truth:
            tp += 1
        elif pred and not truth:
            fp += 1
        elif truth:
            fn += 1
        else:
            tn += 1
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    return {
        "f1": round(f1, 4),
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "agreement": round((tp + tn) / len(rows), 4) if rows else 0.0,
    }


def _sweep_bridge_thresholds(
    tuning_rows: list[dict[str, Any]],
    current: BridgeThresholds,
    matcher: Any,
) -> BridgeThresholds:
    """Picks the thresholds with the best F1 on the tuning half (then precision, then agreement).

    Ties go to whichever candidate is closest to the current thresholds, so a setting only
    moves when the grades give a reason to move it.
    """

    def _rank(cand: BridgeThresholds) -> tuple[float, float, float, float]:
        m = _bridge_label_metrics(tuning_rows, cand, matcher)
        distance = sum(abs(a - b) for a, b in zip(cand, current))
        return (m["f1"], m["precision"], m["agreement"], -round(distance, 4))

    return max(sorted({current, *BRIDGE_THRESHOLD_GRID}), key=_rank)


# Framing few-shots are only learned once there are enough graded answers to learn from one
# half and score on the other. Below this, the only possible score is on the examples the
# judge was just shown, which always looks like an improvement.
MIN_FRAMING_LABELS_FOR_FEWSHOTS = 6


def _framing_gate(
    before_runs: list[float],
    after: float,
    scored_count: int,
) -> dict[str, Any]:
    """Decides whether new few-shots made the judge agree with people more, less, or neither.

    The active judge is scored twice. The gap between those two scores is how much the number
    moves when nothing has changed, so a candidate has to beat the active judge by more than
    that gap, and by at least one answer, before the change counts. The same margin applies
    downwards before a change is called a regression.
    """
    before = sum(before_runs) / len(before_runs)
    noise = max(before_runs) - min(before_runs)
    min_gain = max(noise, 1.0 / scored_count if scored_count else 1.0)
    gain = after - before
    # Scores arrive rounded to four decimals, so "one answer better" (say 0.6667 -> 1.0 of
    # three) can fall a hair short of 1/3. The slack is far smaller than one answer.
    slack = 2e-4
    if gain >= min_gain - slack:
        outcome = "improved"
    elif gain <= -(min_gain - slack):
        outcome = "regressed"
    else:
        outcome = "inconclusive"
    return {
        "outcome": outcome,
        "before": round(before, 4),
        "after": round(after, 4),
        "noise": round(noise, 4),
        "min_gain": round(min_gain, 4),
    }


async def run_calibration_cycle(*, force_promote: bool = False) -> dict[str, Any]:
    """
    1. Syncs grades made in the Weave UI,
    2. Scores the active judge and matcher against the human grades (people are the reference),
    3. Proposes new few-shots and thresholds, scored on grades they were not learned from,
    4. Adopts each part only if it measurably helps; creates no version when nothing changed.
    """
    sync_stats = sync_annotations_from_weave()
    active_cal = get_active_calibration()
    brand = get_brand_profile()
    canary_ids = ensure_canary_prompt_ids(12)
    judge_failures_at_start = _judge_failure_count

    with get_conn() as conn:
        surf_ann_rows = conn.execute(
            f"""
            SELECT ha.*, pr.surface, pr.raw_markdown, pr.citations_json, pr.framing AS current_framing, p.prompt_text AS full_prompt
            FROM human_annotations ha
            JOIN prompt_runs pr ON pr.id = ha.prompt_run_id
            JOIN prompts p ON p.id = pr.prompt_id
            WHERE ha.target_type = 'surface_run' AND ha.{_HUMAN_GRADES_SQL}
            ORDER BY ha.id ASC
            """
        ).fetchall()
        bridge_ann_rows = conn.execute(
            f"""
            SELECT * FROM human_annotations
            WHERE target_type = 'bridge_match' AND {_HUMAN_GRADES_SQL}
            ORDER BY id ASC
            """
        ).fetchall()
        max_ver_row = conn.execute("SELECT MAX(version_id) AS mv FROM calibration_versions").fetchone()
        next_ver = int(max_ver_row["mv"] or 0) + 1

    # Human domain corrections are already live for every version, so both sides of the
    # comparison score with the same set and only the learned settings differ.
    live_dom_ov = get_domain_overrides()

    # Golden surface set: every answer a person labelled. With enough of them, every second
    # one is held out, few-shots are learned from the rest, and the held-out half is the score.
    labeled_framing_rows = [r for r in surf_ann_rows if r["human_framing"] in VALID_FRAMINGS]
    active_few_shots = list(active_cal.get("framing_few_shots") or [])
    use_holdout = len(labeled_framing_rows) >= MIN_FRAMING_LABELS_FOR_FEWSHOTS
    framing_learning_skipped_reason = (
        ""
        if use_holdout
        else (
            f"Judge examples left unchanged: learning them needs at least "
            f"{MIN_FRAMING_LABELS_FOR_FEWSHOTS} graded answers so half can be held out "
            f"(have {len(labeled_framing_rows)})."
        )
    )

    surface_eval_rows: list[dict[str, Any]] = []
    learned_few_shots: list[dict[str, Any]] = []

    for idx, r in enumerate(labeled_framing_rows):
        is_holdout = bool(use_holdout and idx % 2 == 1)
        raw_md = str(r["raw_markdown"] or "")
        h_label = str(r["human_framing"])
        cur_label = str(r["current_framing"] or "neutral_mention")
        surface_eval_rows.append(
            {
                "prompt_run_id": int(r["prompt_run_id"]),
                "prompt_text": str(r["full_prompt"]),
                "surface": str(r["surface"]),
                "raw_markdown": raw_md,
                "citations": jloads(r["citations_json"], []),
                "brand": brand,
                "human_framing": h_label,
                "is_holdout": is_holdout,
            }
        )
        if use_holdout and not is_holdout and (cur_label != h_label or str(r["note"] or "").strip()):
            learned_few_shots.append(
                {
                    "prompt_text": str(r["full_prompt"])[:160],
                    "answer_excerpt": raw_md[:240],
                    "wrong_framing": cur_label,
                    "human_framing": h_label,
                    "note": str(r["note"] or ""),
                }
            )

    if not learned_few_shots:
        candidate_few_shots = active_few_shots
    else:
        # Prioritize examples with explanatory notes, keep up to 6
        learned_few_shots.sort(key=lambda x: 1 if x.get("note") else 0, reverse=True)
        candidate_few_shots = learned_few_shots[:6]
    framing_changed = candidate_few_shots != active_few_shots

    # Build Golden Bridge Dataset, then tune thresholds on one half and score them on the other.
    # Every decision here comes from the production matcher (bridge._GscMatchIndex).
    global _calibration_matcher
    from app.bridge import (
        _token_similarity,
        build_bridge_matcher,
        compute_pair_embedding_cosine,
        count_fanout_links,
    )

    matcher = build_bridge_matcher()
    cur_thresholds: BridgeThresholds = (
        float(active_cal["min_embedding_score"]),
        float(active_cal["min_token_score"]),
        float(active_cal["embedding_veto_floor"]),
    )

    bridge_eval_rows: list[dict[str, Any]] = []
    stale_bridge_labels = 0
    for br in bridge_ann_rows:
        stxt = str(br["source_text"])
        cq = str(br["candidate_query"])
        if cq.strip().lower() not in matcher.exact_map:
            # The graded GSC query is no longer in the synced data, so no threshold could
            # reproduce or reject this link and the grade cannot be scored.
            stale_bridge_labels += 1
            continue
        bridge_eval_rows.append(
            {
                "source_text": stxt,
                "candidate_query": cq,
                "token_similarity": _token_similarity(stxt, cq),
                "embedding_cosine": compute_pair_embedding_cosine(stxt, cq),
                "human_verdict": str(br["bridge_verdict"]),
                "is_holdout": False,
            }
        )

    strict_bridge_rows = [
        r for r in bridge_eval_rows if r["human_verdict"] in ("same_intent", "wrong_intent")
    ]
    n_same = sum(1 for r in strict_bridge_rows if r["human_verdict"] == "same_intent")
    n_wrong = len(strict_bridge_rows) - n_same

    bridge_sweep_skipped_reason = ""
    bridge_tuning_rows: list[dict[str, Any]] = []
    bridge_holdout_rows: list[dict[str, Any]] = []
    if (
        len(strict_bridge_rows) < MIN_BRIDGE_LABELS_FOR_SWEEP
        or min(n_same, n_wrong) < MIN_BRIDGE_LABELS_PER_VERDICT
    ):
        bridge_sweep_skipped_reason = (
            f"Thresholds left unchanged: re-tuning needs at least {MIN_BRIDGE_LABELS_FOR_SWEEP} "
            f"same-intent/wrong-intent grades with {MIN_BRIDGE_LABELS_PER_VERDICT} of each "
            f"(have {n_same} same-intent, {n_wrong} wrong-intent)."
        )
    else:
        bridge_tuning_rows, bridge_holdout_rows = _split_bridge_labels(strict_bridge_rows)
        for r in bridge_holdout_rows:
            r["is_holdout"] = True

    if bridge_sweep_skipped_reason:
        best_thresholds = cur_thresholds
        # Informational only: how the unchanged thresholds agree with the grades so far
        bridge_before = _bridge_label_metrics(strict_bridge_rows, cur_thresholds, matcher)
        bridge_after = bridge_before
    else:
        # The sweep runs the full matcher a few thousand times, so keep it off the event loop
        best_thresholds = await asyncio.to_thread(
            _sweep_bridge_thresholds, bridge_tuning_rows, cur_thresholds, matcher
        )
        bridge_before = _bridge_label_metrics(bridge_holdout_rows, cur_thresholds, matcher)
        bridge_after = _bridge_label_metrics(bridge_holdout_rows, best_thresholds, matcher)
    best_emb, best_tok, best_veto = best_thresholds
    bridge_changed = best_thresholds != cur_thresholds

    # What the change does to the whole bridge, beyond the graded pairs
    links_before = await asyncio.to_thread(
        count_fanout_links,
        matcher,
        min_embedding_score=cur_thresholds[0],
        min_token_score=cur_thresholds[1],
        embedding_veto_floor=cur_thresholds[2],
    )
    links_after = (
        links_before
        if not bridge_changed
        else await asyncio.to_thread(
            count_fanout_links,
            matcher,
            min_embedding_score=best_emb,
            min_token_score=best_tok,
            embedding_veto_floor=best_veto,
        )
    )

    # Score the active judge against the human grades, and the candidate too when its examples
    # differ. Logged as Weave Evaluations when Weave is connected, scored locally otherwise.
    active_surf_model = SurfaceScorerCandidateModel(
        version_label=active_cal["label"],
        calibration_version=int(active_cal["version_id"]),
        domain_overrides=live_dom_ov,
        framing_few_shots=active_few_shots,
    )
    cand_label = f"v{next_ver} (Human-Calibrated)"
    cand_surf_model = SurfaceScorerCandidateModel(
        version_label=cand_label,
        calibration_version=next_ver,
        domain_overrides=live_dom_ov,
        framing_few_shots=candidate_few_shots,
    )

    weave_eval_url = get_weave_urls()["evaluations_url"]
    surface_weave_eval: Any = None
    if surface_eval_rows and ensure_weave_ready() is not None:
        try:
            ds_ref = weave.publish(weave.Dataset(name="golden-surface-judgments", rows=surface_eval_rows))
            surface_weave_eval = weave.Evaluation(
                name="seo-surface-judge-calibration",
                dataset=ds_ref,
                scorers=[surface_human_agreement_scorer],
            )
        except Exception as exc:
            logger.warning("Online Weave surface evaluation fallback to local: %s", redact_secrets(exc))

    async def _score_framing(model: Any, display_name: str) -> tuple[float, float | None]:
        """(agreement on every graded answer, agreement on the held-out half or None)."""
        nonlocal surface_weave_eval
        if surface_weave_eval is not None:
            try:
                res = await surface_weave_eval.evaluate(model, __weave={"display_name": display_name})
                sc = res.get("surface_human_agreement_scorer") or {}
                overall = float((sc.get("framing_agreement") or {}).get("true_fraction", 0.0))
                held = (
                    float((sc.get("holdout_framing_agreement") or {}).get("true_fraction", 0.0))
                    if use_holdout
                    else None
                )
                return overall, held
            except Exception as exc:
                logger.warning("Online Weave surface evaluation fallback to local: %s", redact_secrets(exc))
                surface_weave_eval = None
        hits = held_hits = held_total = 0
        for row in surface_eval_rows:
            pred = await model.predict(
                row["prompt_text"], row["surface"], row["raw_markdown"], row["citations"], row["brand"]
            )
            ok = pred["framing"] == row["human_framing"]
            hits += int(ok)
            if row["is_holdout"]:
                held_total += 1
                held_hits += int(ok)
        return (
            round(hits / len(surface_eval_rows), 4),
            round(held_hits / held_total, 4) if held_total else None,
        )

    surf_before_acc = 1.0
    surf_after_acc = 1.0
    holdout_before_acc: float | None = None
    holdout_after_acc: float | None = None
    holdout_count = sum(1 for r in surface_eval_rows if r["is_holdout"])
    framing_gate: dict[str, Any] = {
        "outcome": "no_grades"
        if not surface_eval_rows
        else ("too_few_grades" if framing_learning_skipped_reason else "unchanged"),
        "noise": None,
        "min_gain": None,
    }

    def _refuse_if_judge_failed() -> None:
        judge_failures = _judge_failure_count - judge_failures_at_start
        if judge_failures:
            raise RuntimeError(
                f"The framing judge failed on {judge_failures} judgment(s) during this calibration run "
                f"and the rule-based fallback answered instead ({_judge_last_error}). The comparison is "
                f"not valid, so no version was created. Fix the judge error and run calibration again."
            )

    if surface_eval_rows:
        active_display = f"Surface Judge | {active_cal['label']}"
        first_overall, first_held = await _score_framing(active_surf_model, active_display)
        # Stop here rather than spend the remaining judge calls on a run that cannot count
        _refuse_if_judge_failed()
        surf_before_acc = surf_after_acc = first_overall
        holdout_before_acc = holdout_after_acc = first_held
        if framing_changed:
            # Learning requires a holdout, so the held-out half is always the score here
            second_overall, second_held = await _score_framing(
                active_surf_model, f"{active_display} (repeat, to measure judge noise)"
            )
            surf_after_acc, holdout_after_acc = await _score_framing(
                cand_surf_model, f"Surface Judge | {cand_label}"
            )
            surf_before_acc = (first_overall + second_overall) / 2
            framing_gate = _framing_gate(
                [float(first_held or 0.0), float(second_held or 0.0)],
                float(holdout_after_acc or 0.0),
                holdout_count,
            )
            holdout_before_acc = framing_gate["before"]

    if bridge_eval_rows and ensure_weave_ready() is not None:
        _calibration_matcher = matcher
        try:
            b_ds = weave.publish(weave.Dataset(name="golden-bridge-matches", rows=bridge_eval_rows))
            b_ev = weave.Evaluation(
                name="seo-bridge-matcher-calibration",
                dataset=b_ds,
                scorers=[bridge_human_agreement_scorer],
            )
            await b_ev.evaluate(
                BridgeMatcherCandidateModel(
                    version_label=active_cal["label"],
                    min_embedding_score=float(active_cal["min_embedding_score"]),
                    min_token_score=float(active_cal["min_token_score"]),
                    embedding_veto_floor=float(active_cal["embedding_veto_floor"]),
                ),
                __weave={"display_name": f"Bridge Matcher | {active_cal['label']}"},
            )
            if bridge_changed:
                await b_ev.evaluate(
                    BridgeMatcherCandidateModel(
                        version_label=cand_label,
                        min_embedding_score=best_emb,
                        min_token_score=best_tok,
                        embedding_veto_floor=best_veto,
                    ),
                    __weave={"display_name": f"Bridge Matcher | {cand_label}"},
                )
        except Exception as exc:
            logger.warning("Online Weave bridge eval skipped: %s", redact_secrets(exc))
        finally:
            _calibration_matcher = None

    # Fast 12-Prompt Canary Comparison on stored runs (shows concrete flips without running all 226 prompts!)
    # Re-judging is only informative when the framing judge itself changed. With identical
    # few-shots any difference would be LLM run-to-run noise, not an effect of calibration.
    judge_changed = framing_changed
    canary_flips: list[dict[str, Any]] = []
    if canary_ids and judge_changed:
        placeholders = ",".join("?" for _ in canary_ids)
        with get_conn() as conn:
            c_runs = conn.execute(
                f"""
                SELECT pr.id, pr.surface, pr.raw_markdown, pr.citations_json, pr.framing AS old_framing,
                       pr.brand_cited AS old_cited, p.prompt_text
                FROM prompt_runs pr
                JOIN prompts p ON p.id = pr.prompt_id
                WHERE pr.prompt_id IN ({placeholders})
                ORDER BY pr.id DESC
                LIMIT 24
                """,
                tuple(canary_ids),
            ).fetchall()
        for cr in c_runs:
            pa = await cand_surf_model.predict(
                str(cr["prompt_text"]),
                str(cr["surface"]),
                str(cr["raw_markdown"]),
                jloads(cr["citations_json"], []),
                brand,
            )
            if pa["framing"] != cr["old_framing"] or bool(pa["brand_cited"]) != bool(cr["old_cited"]):
                canary_flips.append(
                    {
                        "prompt_run_id": int(cr["id"]),
                        "surface": str(cr["surface"]),
                        "prompt_text": str(cr["prompt_text"])[:110],
                        "before_framing": str(cr["old_framing"]),
                        "after_framing": pa["framing"],
                        "before_cited": bool(cr["old_cited"]),
                        "after_cited": bool(pa["brand_cited"]),
                    }
                )

    _refuse_if_judge_failed()

    # Gate. Each part is decided on its own, so a gain in one cannot hide a loss in the other
    # and a rejected part does not hold the other back.
    #  - Judge examples are adopted only when they beat the active judge on held-out grades by
    #    more than the judge's own run-to-run noise.
    #  - Bridge thresholds are adopted when they were re-tuned and do not score worse on the
    #    held-out grades (the matcher is deterministic, so there is no noise to allow for).
    surface_regressed = framing_changed and framing_gate["outcome"] == "regressed"
    framing_accepted = framing_changed and framing_gate["outcome"] == "improved"
    bridge_regressed = bool(
        not bridge_sweep_skipped_reason and bridge_after["f1"] < (bridge_before["f1"] - 0.001)
    )
    bridge_accepted = bridge_changed and not bridge_regressed
    no_change = not framing_changed and not bridge_changed

    if no_change:
        gate_outcome = "no_change"
        promoted = False
    elif force_promote:
        gate_outcome = "forced"
        promoted = True
    elif framing_accepted or bridge_accepted:
        gate_outcome = "promoted"
        promoted = True
    else:
        gate_outcome = "blocked"
        promoted = False
    regression_blocked = gate_outcome == "blocked"

    # A blocked or forced version records the full proposal. A promoted one records only the
    # parts that passed; the part that did not keeps the active setting.
    keep_all = gate_outcome in ("blocked", "forced")
    version_few_shots = candidate_few_shots if (keep_all or framing_accepted) else active_few_shots
    version_thresholds = best_thresholds if (keep_all or bridge_accepted) else cur_thresholds

    eval_summary = {
        "compared_against_version": active_cal["version_id"],
        "compared_against_label": active_cal["label"],
        "judge_settings": get_judge_settings(),
        "rated_surface_count": len(surface_eval_rows),
        "rated_bridge_count": len(bridge_eval_rows),
        "surface_framing_agreement_before": round(surf_before_acc, 4),
        "surface_framing_agreement_after": round(surf_after_acc, 4),
        "holdout_agreement_before": round(holdout_before_acc, 4) if holdout_before_acc is not None else None,
        "holdout_agreement_after": round(holdout_after_acc, 4) if holdout_after_acc is not None else None,
        "framing_holdout_count": holdout_count,
        # no_grades | too_few_grades | unchanged | improved | inconclusive | regressed
        "framing_outcome": framing_gate["outcome"],
        # Gap between two scores of the active judge on the same held-out grades, and the
        # gain a candidate needed to count as an improvement. None when nothing was compared.
        "framing_noise": framing_gate["noise"],
        "framing_min_gain": framing_gate["min_gain"],
        "framing_learning_skipped_reason": framing_learning_skipped_reason,
        "framing_few_shots_proposed": len(candidate_few_shots) if framing_changed else 0,
        "framing_few_shots_adopted": bool(framing_changed and (framing_accepted or gate_outcome == "forced")),
        "surface_regressed": bool(surface_regressed),
        # Scored on the held-out half when thresholds were re-tuned, otherwise on every
        # scoreable grade under the unchanged thresholds (see bridge_sweep_skipped_reason)
        "bridge_f1_before": bridge_before["f1"],
        "bridge_f1_after": bridge_after["f1"],
        "bridge_precision_before": bridge_before["precision"],
        "bridge_precision_after": bridge_after["precision"],
        "bridge_regressed": bool(bridge_regressed),
        "bridge_sweep_skipped_reason": bridge_sweep_skipped_reason,
        "bridge_tuning_count": len(bridge_tuning_rows),
        "bridge_holdout_count": len(bridge_holdout_rows),
        "bridge_stale_label_count": stale_bridge_labels,
        "bridge_thresholds_before": list(cur_thresholds),
        "bridge_thresholds_after": list(best_thresholds),
        "bridge_thresholds_adopted": bool(bridge_changed and (bridge_accepted or gate_outcome == "forced")),
        "fanout_total": links_before["fanouts"],
        "fanout_links_before": links_before["linked"],
        "fanout_links_after": links_after["linked"],
        "canary_judge_changed": judge_changed,
        "canary_prompt_count": len(canary_ids),
        "canary_flips": canary_flips[:10],
        "weave_synced": sync_stats,
        # no_change | promoted | blocked | forced
        "gate_outcome": gate_outcome,
        "promoted": promoted,
        "regression_blocked": regression_blocked,
    }

    if no_change:
        # The grades gave no reason to move a setting, so there is nothing to version. The
        # scores above still say how well the active settings agree with the people who graded.
        return {
            "new_version_id": None,
            "no_change": True,
            "promoted": False,
            "regression_blocked": False,
            "active_calibration": active_cal,
            "eval_summary": eval_summary,
            "weave_eval_url": weave_eval_url,
        }

    with get_conn() as conn:
        if promoted:
            conn.execute("UPDATE calibration_versions SET is_active = 0")
        conn.execute(
            """
            INSERT INTO calibration_versions (
                version_id, label, min_embedding_score, min_token_score,
                embedding_veto_floor, domain_overrides_json, framing_few_shots_json,
                canary_prompt_ids_json, cohort_dataset_refs_json, eval_summary_json,
                weave_eval_url, regression_blocked, is_active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                next_ver,
                cand_label,
                version_thresholds[0],
                version_thresholds[1],
                version_thresholds[2],
                # The next three are records of what was in force at creation, kept for audit
                json.dumps(live_dom_ov),
                json.dumps(version_few_shots),
                json.dumps(canary_ids),
                json.dumps(get_app_state("cohort_dataset_refs", {})),
                json.dumps(eval_summary),
                weave_eval_url,
                1 if regression_blocked else 0,
                1 if promoted else 0,
            ),
        )

    return {
        "new_version_id": next_ver,
        "no_change": False,
        "promoted": promoted,
        "regression_blocked": regression_blocked,
        "active_calibration": get_active_calibration(),
        "eval_summary": eval_summary,
        "weave_eval_url": weave_eval_url,
    }


def activate_calibration_version(version_id: int) -> dict[str, Any]:
    """1-click rollback or promotion to any historical calibration_versions snapshot.

    Switching version restores that version's learned settings exactly: the bridge thresholds
    and the framing few-shots. Individual human corrections (wrong_intent blocks, domain
    categories, framing overrides) are not part of a version; they stay until the grade
    itself is undone.
    """
    with get_conn() as conn:
        target = conn.execute(
            "SELECT * FROM calibration_versions WHERE version_id = ?",
            (version_id,),
        ).fetchone()
        if not target:
            raise ValueError(f"Calibration version v{version_id} not found")
        conn.execute("UPDATE calibration_versions SET is_active = 0")
        conn.execute(
            "UPDATE calibration_versions SET is_active = 1 WHERE version_id = ?",
            (version_id,),
        )

    return get_active_calibration()


# ============================================================================
# LIVE COHORT / CANARY PROMPT RE-RUN WEAVE EVALUATION (PINNED DATASET REF)
# ============================================================================
def _get_or_pin_cohort_dataset(prompt_rows: list[dict[str, Any]]) -> Any:
    """Reuses the exact Weave Dataset ref for an identical prompt_id cohort so Compare UI unlocks."""
    sorted_ids = sorted(int(r["id"]) for r in prompt_rows)
    cohort_hash = hashlib.sha1(",".join(map(str, sorted_ids)).encode("utf-8")).hexdigest()[:10]
    det_rows = [
        {
            "prompt_id": int(r["id"]),
            "prompt_text": str(r["prompt_text"]),
            "seed_query": str(r["seed_query"] or ""),
            "intent_type": str(r["intent_type"] or "evaluation"),
        }
        for r in sorted(prompt_rows, key=lambda x: int(x["id"]))
    ]

    refs_map = get_app_state("cohort_dataset_refs")
    if refs_map is None:
        # Databases from before app_state kept these refs on the active version row
        refs_map = get_active_calibration().get("cohort_dataset_refs") or {}
    refs_map = dict(refs_map)
    saved_uri = refs_map.get(cohort_hash)
    if saved_uri:
        try:
            return weave.ref(saved_uri).get()
        except Exception:
            pass

    ds = weave.Dataset(name=f"prompt-cohort-{len(det_rows)}p-{cohort_hash}", rows=det_rows)
    pub_ref = weave.publish(ds)
    uri_fn = getattr(pub_ref, "uri", None)
    uri_str = uri_fn() if callable(uri_fn) else str(pub_ref)
    refs_map[cohort_hash] = uri_str
    set_app_state("cohort_dataset_refs", refs_map)
    return pub_ref


@weave.op()
def cohort_visibility_scorer(output: dict[str, Any]) -> dict[str, Any]:
    surfaces = output.get("surfaces") or {}
    if not surfaces:
        return {}
    runs = list(surfaces.values())
    mentioned = sum(1 for r in runs if r.get("brand_mentioned"))
    cited = sum(1 for r in runs if r.get("brand_cited"))
    pos_framing = sum(
        1 for r in runs if r.get("framing") in ("recommended_leader", "viable_alternative")
    )
    comp_cits = sum(
        1
        for r in runs
        for c in (r.get("citations") or [])
        if c.get("category") == "competitor"
    )
    n = len(runs)
    return {
        "any_surface_mentioned": mentioned > 0,
        "any_surface_cited": cited > 0,
        "surface_mention_rate": round(mentioned / n, 4),
        "surface_citation_rate": round(cited / n, 4),
        "positive_framing_rate": round(pos_framing / n, 4),
        "competitor_citation_count": comp_cits,
    }


class StoredCohortSnapshotModel(weave.Model):
    """Evaluates already-stored SQLite runs under a specific calibration version (Before Re-Run baseline)."""

    version_label: str
    calibration_version: int

    @weave.op()
    async def predict(self, prompt_id: int, prompt_text: str) -> dict[str, Any]:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT pr.*
                FROM prompt_runs pr
                JOIN (
                    SELECT surface, MAX(id) AS max_id
                    FROM prompt_runs
                    WHERE prompt_id = ?
                    GROUP BY surface
                ) latest ON latest.max_id = pr.id
                """,
                (prompt_id,),
            ).fetchall()
        surface_grades, _ = load_annotations_lookup()
        surfaces_out: dict[str, Any] = {}
        for r in rows:
            # Where a person graded the run, their label is the framing, not the judge's
            grade = surface_grades.get(int(r["id"])) or {}
            surfaces_out[str(r["surface"])] = {
                "brand_mentioned": bool(r["brand_mentioned"]),
                "brand_cited": bool(r["brand_cited"]),
                "framing": str(grade.get("human_framing") or r["framing"] or "not_mentioned"),
                "citations": jloads(r["citations_json"], []),
            }
        return {"prompt_id": prompt_id, "prompt_text": prompt_text, "surfaces": surfaces_out}


class LiveCohortRunnerModel(weave.Model):
    """Executes live surfaces + active calibrated judgment and saves results inside a Weave Evaluation."""

    version_label: str
    calibration_version: int
    surfaces: list[str]

    @weave.op()
    async def predict(self, prompt_id: int, prompt_text: str) -> dict[str, Any]:
        from app.surfaces import run_and_save_prompt_surfaces

        res = await run_and_save_prompt_surfaces(prompt_id, self.surfaces)
        by_surf = {r["surface"]: r for r in (res.get("saved_runs") or res.get("runs") or [])}
        return {"prompt_id": prompt_id, "prompt_text": prompt_text, "surfaces": by_surf}


async def log_cohort_weave_evaluation(
    *,
    prompt_ids: list[int],
    surfaces: list[str] | None = None,
    mode: str = "live",  # 'stored_snapshot' | 'live'
    eval_tag: str = "",
) -> dict[str, Any]:
    """Logs a comparable Weave Evaluation on a pinned Dataset ref (either Stored Baseline or Live Re-Run)."""
    from app.surfaces import SURFACE_RUNNERS, available_surfaces

    if not prompt_ids:
        prompt_ids = ensure_canary_prompt_ids(12)

    placeholders = ",".join("?" for _ in prompt_ids)
    with get_conn() as conn:
        p_rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM prompts WHERE id IN ({placeholders}) ORDER BY id ASC",
                tuple(prompt_ids),
            ).fetchall()
        ]
    if not p_rows:
        raise ValueError("No matching prompts found for cohort evaluation")

    cal = get_active_calibration()
    chosen_surfaces = [s for s in (surfaces or available_surfaces()) if s in SURFACE_RUNNERS]
    client = ensure_weave_ready()

    if client is None:
        if mode == "live":
            from app.surfaces import run_and_save_prompt_surfaces

            for pr in p_rows:
                await run_and_save_prompt_surfaces(int(pr["id"]), chosen_surfaces)
        return {
            "weave_active": False,
            "prompt_count": len(p_rows),
            "mode": mode,
            "weave_eval_url": "",
        }

    ds_ref = _get_or_pin_cohort_dataset(p_rows)
    ev = weave.Evaluation(
        name=f"prompt-cohort-{len(p_rows)}p",
        dataset=ds_ref,
        scorers=[cohort_visibility_scorer],
    )

    tag_suffix = f" ({eval_tag})" if eval_tag else ""
    if mode == "stored_snapshot":
        model_obj: weave.Model = StoredCohortSnapshotModel(
            version_label=cal["label"],
            calibration_version=int(cal["version_id"]),
        )
        disp = f"Stored Baseline | {cal['label']}{tag_suffix}"
    else:
        model_obj = LiveCohortRunnerModel(
            version_label=cal["label"],
            calibration_version=int(cal["version_id"]),
            surfaces=chosen_surfaces,
        )
        disp = f"Live Re-Run | {cal['label']}{tag_suffix}"

    summary = await ev.evaluate(model_obj, __weave={"display_name": disp})
    eval_url = get_weave_urls()["evaluations_url"]
    return {
        "weave_active": True,
        "mode": mode,
        "display_name": disp,
        "prompt_count": len(p_rows),
        "summary": summary,
        "weave_eval_url": eval_url,
    }


async def backfill_stored_runs_to_weave(
    *,
    limit: int = 36,
    snapshot_baseline_eval: bool = True,
) -> dict[str, Any]:
    """
    Scores stored SQLite prompt_runs (prioritizing the 12 Canary prompts) through judge_surface_answer
    and logs non-exact bridge matches without spending any SerpApi or web_search credits.
    """
    cal = get_active_calibration()
    brand = get_brand_profile()
    canary_ids = ensure_canary_prompt_ids(12)

    canary_order = (
        f"CASE WHEN pr.prompt_id IN ({','.join(map(str, canary_ids))}) THEN 0 ELSE 1 END,"
        if canary_ids
        else ""
    )
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT pr.*, p.prompt_text
            FROM prompt_runs pr
            JOIN prompts p ON p.id = pr.prompt_id
            ORDER BY {canary_order} pr.id DESC
            LIMIT ?
            """,
            (max(1, min(limit, 300)),),
        ).fetchall()

    updated = 0
    for r in rows:
        judged = await execute_surface_judgment(
            prompt_text=str(r["prompt_text"]),
            surface=str(r["surface"]),
            raw_markdown=str(r["raw_markdown"]),
            citations=jloads(r["citations_json"], []),
            organic_top10=jloads(r["organic_top10_json"], []),
            brand=brand,
            cal=cal,
        )
        with get_conn() as conn:
            conn.execute(
                """
                UPDATE prompt_runs
                SET brand_cited = ?, citations_json = ?, framing = ?, framing_rationale = ?,
                    framing_votes_json = ?,
                    weave_call_id = CASE WHEN ? != '' THEN ? ELSE weave_call_id END,
                    weave_trace_url = CASE WHEN ? != '' THEN ? ELSE weave_trace_url END
                WHERE id = ?
                """,
                (
                    1 if judged["brand_cited"] else 0,
                    json.dumps(judged["citations"]),
                    judged["framing"],
                    judged["framing_rationale"],
                    json.dumps(judged.get("framing_votes") or {}),
                    judged["weave_call_id"],
                    judged["weave_call_id"],
                    judged["weave_trace_url"],
                    judged["weave_trace_url"],
                    int(r["id"]),
                ),
            )
        updated += 1

    # Also trace up to 25 non-exact bridge matches so Weave Traces has bridge candidates ready to grade
    from app.bridge import get_keyword_bridge, trace_sample_bridge_matches

    traced_bridge = trace_sample_bridge_matches(limit=25)
    _ = get_keyword_bridge(only_connected=True, limit=25)

    snap_eval = None
    if snapshot_baseline_eval and canary_ids and ensure_weave_ready() is not None:
        try:
            snap_eval = await log_cohort_weave_evaluation(
                prompt_ids=canary_ids,
                mode="stored_snapshot",
                eval_tag="Canary Snapshot",
            )
        except Exception as exc:
            logger.debug("Baseline cohort snapshot skipped: %s", redact_secrets(exc))

    return {
        "rescored_surface_runs": updated,
        "traced_bridge_matches": traced_bridge,
        "canary_prompt_ids": canary_ids,
        "baseline_cohort_eval": snap_eval,
        "weave_urls": get_weave_urls(),
    }


# A run that mentions the brand can never be judged 'not_mentioned', so this combination only
# occurs on runs stored before the framing judge existed (the column defaulted to it).
_UNJUDGED_FRAMING_WHERE = (
    "pr.brand_mentioned = 1 AND pr.raw_markdown != '' AND pr.framing = 'not_mentioned'"
)


async def rejudge_unjudged_framing(*, limit: int = 60, concurrency: int = 4) -> dict[str, Any]:
    """Judges framing for stored runs that mention the brand but never went through the judge.

    Uses the stored answer text, so it spends OpenAI judge calls only (no SerpApi or web
    search). A run whose judge call fails is left untouched and reported, never given a
    fallback label, so the caller can run this again for as long as a pass judges something.
    """
    if not get_settings().openai_api_key.strip():
        raise ValueError("OPENAI_API_KEY is required to re-judge framing")

    brand = get_brand_profile()
    dom_ov = get_domain_overrides()
    few_shots = get_active_calibration().get("framing_few_shots") or []
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT pr.id, pr.raw_markdown, pr.citations_json, pr.organic_top10_json, p.prompt_text
            FROM prompt_runs pr
            JOIN prompts p ON p.id = pr.prompt_id
            WHERE {_UNJUDGED_FRAMING_WHERE}
            ORDER BY pr.id ASC
            LIMIT ?
            """,
            (max(1, min(limit, 300)),),
        ).fetchall()

    slots = asyncio.Semaphore(max(1, concurrency))
    judged = 0
    no_longer_mentioned = 0
    errors: list[str] = []

    async def _one(r: Any) -> None:
        nonlocal judged, no_longer_mentioned
        raw_md = str(r["raw_markdown"])
        scored = score_surface_response(
            raw_markdown=raw_md,
            citations=jloads(r["citations_json"], []),
            organic_top10=jloads(r["organic_top10_json"], []),
            brand=brand,
            domain_overrides=dom_ov,
        )
        if not scored.get("brand_mentioned"):
            # The brand profile changed since this run was stored; there is nothing to frame
            no_longer_mentioned += 1
            return
        try:
            async with slots:
                # Same procedure as a scan: several passes, majority label
                label, rationale, votes = await judge_brand_framing(
                    prompt_text=str(r["prompt_text"]),
                    raw_markdown=raw_md,
                    scored=scored,
                    brand=brand,
                    few_shots=few_shots,
                )
        except Exception as exc:
            errors.append(redact_secrets(exc))
            return
        with get_conn() as conn:
            conn.execute(
                "UPDATE prompt_runs SET framing = ?, framing_rationale = ?, framing_votes_json = ? WHERE id = ?",
                (label, rationale, json.dumps(votes), int(r["id"])),
            )
        judged += 1

    await asyncio.gather(*(_one(r) for r in rows))

    with get_conn() as conn:
        remaining = conn.execute(
            f"SELECT COUNT(*) AS c FROM prompt_runs pr WHERE {_UNJUDGED_FRAMING_WHERE}"
        ).fetchone()["c"]
    if errors:
        logger.warning("Framing re-judge: %d of %d runs failed: %s", len(errors), len(rows), errors[0])
    return {
        "selected": len(rows),
        "judged": judged,
        "failed": len(errors),
        "first_error": errors[0] if errors else "",
        "no_longer_mentioned": no_longer_mentioned,
        "remaining": int(remaining),
    }


def get_weave_calibration_state() -> dict[str, Any]:
    active = get_active_calibration()
    versions = list_calibration_versions()
    annotations = list_human_annotations(limit=60)
    with get_conn() as conn:
        annotation_total = int(
            conn.execute(
                f"SELECT COUNT(*) AS c FROM human_annotations WHERE {_HUMAN_GRADES_SQL}"
            ).fetchone()["c"]
        )
        agent_total = int(
            conn.execute(
                f"SELECT COUNT(*) AS c FROM human_annotations WHERE NOT ({_HUMAN_GRADES_SQL})"
            ).fetchone()["c"]
        )
    canary_ids = ensure_canary_prompt_ids(12)
    urls = get_weave_urls()
    return {
        "weave_configured": bool(get_settings().wandb_api_key.strip()),
        "weave_project": get_settings().weave_project_path,
        "weave_urls": urls,
        "active_calibration": active,
        "versions": versions,
        # Live human domain corrections; the same under every calibration version
        "domain_overrides": get_domain_overrides(),
        # `annotations` is only the latest page; the count covers all grades made by people.
        # Agent suggestions (source 'mcp') are listed with them but counted separately.
        "annotation_count": annotation_total,
        "agent_suggestion_count": agent_total,
        "annotations": annotations,
        "judge_settings": get_judge_settings(),
        "min_framing_labels_for_fewshots": MIN_FRAMING_LABELS_FOR_FEWSHOTS,
        "canary_prompt_ids": canary_ids,
    }


def list_weave_disagreements() -> list[dict[str, Any]]:
    """Returns human-graded items where the scorer disagreed or a correction note was left (for MCP / coding agents).

    An agent's own suggestions are left out: they are not a person's verdict, and an agent
    reading this list would otherwise be shown its earlier guesses as if a person had made them.
    """
    out: list[dict[str, Any]] = []
    with get_conn() as conn:
        s_rows = conn.execute(
            f"""
            SELECT ha.*, pr.surface, pr.framing AS model_framing, pr.rank_display, p.prompt_text AS full_prompt
            FROM human_annotations ha
            LEFT JOIN prompt_runs pr ON pr.id = ha.prompt_run_id
            LEFT JOIN prompts p ON p.id = pr.prompt_id
            WHERE ha.{_HUMAN_GRADES_SQL}
            ORDER BY ha.id DESC
            """
        ).fetchall()
    for r in s_rows:
        is_disagreement = (
            r["mention_rank_ok"] == 0
            or r["citation_bucket_ok"] == 0
            or (r["human_framing"] and r["model_framing"] and r["human_framing"] != r["model_framing"])
            or r["bridge_verdict"] == "wrong_intent"
            or bool(str(r["note"] or "").strip())
        )
        if is_disagreement:
            out.append(
                {
                    **_serialize_annotation(r),
                    "surface": r["surface"],
                    "model_framing": r["model_framing"],
                    "rank_display": r["rank_display"],
                }
            )
    return out
