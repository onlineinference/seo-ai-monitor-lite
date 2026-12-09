import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  Compass,
  ExternalLink,
  History,
  KeyRound,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Sparkles,
  TrendingDown,
  Zap,
} from "lucide-react";
import { api, ApiStatus, BrandProfile } from "../api";

// The type ids name a suspected cause; the labels say only what was observed
const OPPORTUNITY_LABELS: Record<string, string> = {
  aio_ctr_cannibalization: "CTR drop · AI Overview present",
  suspected_zero_click_drop: "CTR drop · cause not checked",
  striking_distance_fanout: "AI fan-out query · striking distance",
  high_seo_zero_ai_page: "Ranks in search · no AI citations",
};

export function OpportunitiesSyncTab({
  status,
  brand,
  onEditBrand,
  onGoToPrompts,
}: {
  status: ApiStatus;
  brand: BrandProfile;
  onEditBrand: () => void;
  onGoToPrompts: () => void;
}) {
  const qc = useQueryClient();
  const [daysWindow, setDaysWindow] = useState<number>(28);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [calResult, setCalResult] = useState<any | null>(null);

  const { data: oppsData, isLoading } = useQuery({
    queryKey: ["opportunities"],
    queryFn: api.getOpportunities,
  });

  const { data: weaveState } = useQuery({
    queryKey: ["weave-state"],
    queryFn: api.getWeaveState,
  });

  const backfillMut = useMutation({
    mutationFn: () => api.backfillWeave(36, true),
    onSuccess: (res) => {
      setSyncError(null);
      setSyncMessage(
        `Published ${res.rescored_surface_runs} stored surface runs + ${res.traced_bridge_matches} Search Console bridge candidates to W&B Weave ($0 SERP cost)${
          res.baseline_cohort_eval?.weave_eval_url
            ? " and snapshotted the 12-Prompt Canary Baseline Evaluation!"
            : "."
        }`
      );
      qc.invalidateQueries({ queryKey: ["weave-state"] });
      qc.invalidateQueries({ queryKey: ["prompts"] });
      qc.invalidateQueries({ queryKey: ["bridge"] });
      qc.invalidateQueries({ queryKey: ["status"] });
    },
    onError: (err: Error) => setSyncError(err.message),
  });

  const calibrateMut = useMutation({
    mutationFn: (forcePromote: boolean) => api.runWeaveCalibrate(forcePromote),
    onSuccess: (res) => {
      setSyncError(null);
      setCalResult(res);
      const syncedCnt =
        (res.eval_summary?.weave_synced?.synced_surface || 0) +
        (res.eval_summary?.weave_synced?.synced_bridge || 0);
      const summary = res.eval_summary || {};
      if (res.no_change) {
        setSyncMessage(
          `No settings changed, so no new version was created. ${
            summary.framing_learning_skipped_reason || summary.bridge_sweep_skipped_reason ||
            "The grades gave no reason to move the judge examples or the bridge thresholds."
          }`
        );
      } else if (res.regression_blocked) {
        setSyncMessage(
          `Calibration recorded v${res.new_version_id} but did not promote it: ${
            summary.framing_outcome === "inconclusive"
              ? "the new judge examples did not beat the active judge by more than its own run-to-run noise"
              : "it scored worse on the held-out grades"
          }.`
        );
      } else {
        const parts = [
          summary.framing_few_shots_adopted ? "judge examples" : "",
          summary.bridge_thresholds_adopted ? "bridge thresholds" : "",
        ].filter(Boolean);
        setSyncMessage(
          `Promoted ${res.active_calibration?.label || `v${res.new_version_id}`} (${
            parts.join(" and ") || "settings"
          } updated). Synced ${syncedCnt} Weave UI grade(s).`
        );
      }
      qc.invalidateQueries();
    },
    onError: (err: Error) => setSyncError(err.message),
  });

  const rollbackMut = useMutation({
    mutationFn: (versionId: number) => api.rollbackWeaveVersion(versionId),
    onSuccess: (res) => {
      setSyncError(null);
      setSyncMessage(`Rolled back live scorer & bridge configuration to ${res.label}.`);
      qc.invalidateQueries();
    },
    onError: (err: Error) => setSyncError(err.message),
  });

  const undoGradeMut = useMutation({
    mutationFn: (annotationId: number) => api.undoWeaveFeedback(annotationId),
    onSuccess: () => {
      setSyncError(null);
      setSyncMessage("Reverted human grade and purged feedback from W&B Weave.");
      qc.invalidateQueries();
    },
    onError: (err: Error) => setSyncError(err.message),
  });

  const canaryRunMut = useMutation({
    mutationFn: () => api.runCanaryEval(),
    onSuccess: () => {
      setSyncError(null);
      setSyncMessage(
        "Started live 12-Prompt Canary scan with Pre-Run vs Post-Run W&B Weave Evaluation logging!"
      );
      qc.invalidateQueries({ queryKey: ["current-job"] });
      onGoToPrompts();
    },
    onError: (err: Error) => setSyncError(err.message),
  });

  const apiSyncMut = useMutation({
    mutationFn: () => api.syncGscApi(daysWindow),
    onSuccess: (res) => {
      setSyncError(null);
      setSyncMessage(
        `Synced ${res.rows_ingested.toLocaleString()} Search Console rows (${res.distinct_queries.toLocaleString()} queries, ${res.distinct_pages.toLocaleString()} pages across ${res.pages_fetched} API page(s)) from ${res.site_url} (${res.start_date} → ${res.end_date}).${
          res.truncated ? " The row limit was reached, so this is a partial copy of the window (see the notice below)." : ""
        }`
      );
      qc.invalidateQueries();
    },
    onError: (err: Error) => setSyncError(err.message),
  });

  const verifySerpMut = useMutation({
    mutationFn: (query: string) => api.enrichKeyword(query),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["opportunities"] });
      qc.invalidateQueries({ queryKey: ["bridge"] });
    },
    onError: (err: Error) => setSyncError(err.message),
  });

  const trackPromptMut = useMutation({
    mutationFn: (query: string) =>
      api.synthesizePrompts({ count: 2, seed_query: query, auto_save: true }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["prompts"] });
      onGoToPrompts();
    },
  });

  const opportunities = oppsData?.opportunities || [];
  const embedding = status.embedding_status;

  return (
    <div className="space-y-6">
      {/* Live Google Search Console API Sync Card */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1">
            <div className="text-sm font-semibold text-white flex items-center gap-2">
              <RefreshCw className="w-4 h-4 text-indigo-400" />
              Google Search Console API Sync (`date × query × page`)
            </div>
            <p className="text-xs text-slate-400 leading-relaxed max-w-3xl">
              Pulls granular daily `date × query × page` rows directly from the Search Console `searchAnalytics/query` endpoint (`25,000` rows per page via `startRow`, up to `100,000` rows) to power impression-weighted positions, page-level AI citation joins, and position-controlled CTR cannibalization alerts.
            </p>
          </div>

          <div className="flex items-center gap-2">
            <span className="text-[11px] text-slate-400 font-mono">
              {status.gsc_row_count.toLocaleString()} rows stored
            </span>
            {embedding && embedding.gsc_queries_total > 0 && (
              <span
                title="Search Console queries with a stored embedding. Queries without one can only be matched on shared words."
                className={`text-[11px] font-mono ${
                  embedding.gsc_queries_embedded < embedding.gsc_queries_total
                    ? "text-amber-300"
                    : "text-slate-400"
                }`}
              >
                · {embedding.gsc_queries_embedded.toLocaleString()} /{" "}
                {embedding.gsc_queries_total.toLocaleString()} queries embedded
              </span>
            )}
            <span
              className={`inline-flex items-center gap-1 text-[11px] px-2.5 py-1 rounded-md border ${
                status.gsc_api_configured
                  ? "border-emerald-500/30 bg-emerald-500/15 text-emerald-300"
                  : "border-amber-500/30 bg-amber-500/10 text-amber-300"
              }`}
            >
              {status.gsc_api_configured ? (
                <>
                  <CheckCircle2 className="w-3 h-3" /> Service Account Ready
                </>
              ) : (
                <>
                  <KeyRound className="w-3 h-3" /> Credentials Needed
                </>
              )}
            </span>
          </div>
        </div>

        {status.last_gsc_sync?.truncated && (
          <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-200">
            <strong>Partial Search Console data:</strong> the last sync ({status.last_gsc_sync.start_date} →{" "}
            {status.last_gsc_sync.end_date}) stopped at the {status.last_gsc_sync.row_limit.toLocaleString()}-row
            limit, so Search Console had more rows than were stored. Totals, CTR changes and opportunities below
            are computed from the stored part only. A shorter date range leaves less behind.
          </div>
        )}
        {embedding?.last_error && (
          <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-200">
            <strong>Embedding incomplete:</strong> {embedding.last_error}. Missing texts are retried on the next sync, scan, or restart.
          </div>
        )}
        {embedding && !embedding.last_error && embedding.gsc_queries_total > embedding.gsc_query_limit && (
          <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-200">
            Only the top {embedding.gsc_query_limit.toLocaleString()} queries by impressions are embedded. The rest are matched on shared words only.
          </div>
        )}

        {!status.gsc_api_configured && (
          <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3.5 text-xs text-slate-300 space-y-1">
            <div className="font-medium text-slate-200">
              One-Time Search Console API Setup:
            </div>
            <ol className="list-decimal pl-4 space-y-0.5 text-slate-400">
              <li>Enable the <strong>Google Search Console API</strong> in Google Cloud Console and create a Service Account JSON key.</li>
              <li>Add the service account&apos;s `client_email` as a <strong>Restricted</strong> user in <strong>Search Console &rarr; Settings &rarr; Users and permissions</strong>.</li>
              <li>Set `GOOGLE_APPLICATION_CREDENTIALS=/path/to/key.json` locally (or `GOOGLE_SERVICE_ACCOUNT_JSON` in Railway).</li>
            </ol>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2.5">
          <select
            value={daysWindow}
            onChange={(e) => setDaysWindow(Number(e.target.value))}
            className="px-3 py-2 text-xs rounded-lg bg-slate-950 border border-slate-800 text-slate-200"
          >
            <option value={14}>Last 14 days</option>
            <option value={28}>Last 28 days</option>
            <option value={90}>Last 90 days</option>
          </select>

          <button
            disabled={!status.gsc_api_configured || !brand.gsc_site_url || apiSyncMut.isPending}
            onClick={() => apiSyncMut.mutate()}
            className="px-4 py-2 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 text-white"
          >
            {apiSyncMut.isPending
              ? `Syncing ${daysWindow}d...`
              : `Sync ${brand.gsc_site_url || "Search Console API"}`}
          </button>

          <button
            onClick={onEditBrand}
            className="px-3 py-2 text-xs rounded-lg border border-slate-700 text-slate-300 hover:bg-slate-800"
          >
            {brand.gsc_site_url ? `Property: ${brand.gsc_site_url}` : "Select GSC Property"}
          </button>
        </div>
      </div>

      {syncMessage && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300">
          {syncMessage}
        </div>
      )}
      {syncError && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-950/30 px-4 py-2.5 text-xs text-rose-200">
          {syncError}
        </div>
      )}

      {/* W&B Weave Scorer Calibration, Canary Evaluation & Rollback Card */}
      <div className="rounded-xl border border-amber-500/30 bg-slate-900/75 p-5 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <div className="text-sm font-semibold text-white flex flex-wrap items-center gap-2">
              <Sparkles className="w-4 h-4 text-amber-400" />
              <span>W&amp;B Weave Human Rating, Calibration &amp; Rollback Loop</span>
              {weaveState?.active_calibration && (
                <span className="px-2 py-0.5 rounded bg-amber-500/20 border border-amber-500/35 text-[11px] text-amber-200 font-mono">
                  Active: {weaveState.active_calibration.label}
                </span>
              )}
            </div>
            <p className="text-xs text-slate-400 leading-relaxed max-w-3xl">
              Grade surface framing, citation buckets, or Search Console bridge matches either inline in Tabs 1–2 or directly inside W&amp;B Weave (`AnnotationSpec` scoped to `judge_surface_answer` &amp; `match_search_bridge`). Calibration tests Candidate `vK+1` against Active `vK` on Golden + Holdout + 12-Prompt Canary slices, blocks regressions automatically, and supports 1-click rollback.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            {weaveState?.weave_urls?.traces_url && (
              <a
                href={weaveState.weave_urls.traces_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-700 bg-slate-800 hover:bg-slate-700 text-amber-200"
              >
                Weave Traces <ExternalLink className="w-3 h-3" />
              </a>
            )}
            {weaveState?.weave_urls?.evaluations_url && (
              <a
                href={weaveState.weave_urls.evaluations_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-amber-500/40 bg-amber-500/15 hover:bg-amber-500/25 text-amber-200 font-medium"
              >
                Weave Evaluations <ExternalLink className="w-3 h-3" />
              </a>
            )}
            <span
              className={`inline-flex items-center gap-1 text-[11px] px-2.5 py-1 rounded-md border ${
                weaveState?.weave_configured
                  ? "border-emerald-500/30 bg-emerald-500/15 text-emerald-300"
                  : "border-slate-700 bg-slate-800 text-slate-300"
              }`}
            >
              {weaveState?.weave_configured
                ? `Connected (${weaveState.weave_project || "Weave"})`
                : "Local SQLite Mode (Set WANDB_API_KEY for Cloud Sync)"}
            </span>
          </div>
        </div>

        {/* Active Thresholds & Calibration Snapshot Strip */}
        {weaveState?.active_calibration && (
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5 text-xs">
            <div className="rounded-lg bg-slate-950/70 border border-slate-800 px-3 py-2">
              <div className="text-[10px] uppercase text-slate-500">Bridge Cosine Min</div>
              <div className="font-mono font-semibold text-white mt-0.5">
                {weaveState.active_calibration.min_embedding_score}
              </div>
            </div>
            <div className="rounded-lg bg-slate-950/70 border border-slate-800 px-3 py-2">
              <div className="text-[10px] uppercase text-slate-500">Token Overlap Min</div>
              <div className="font-mono font-semibold text-white mt-0.5">
                {weaveState.active_calibration.min_token_score}
              </div>
            </div>
            <div className="rounded-lg bg-slate-950/70 border border-slate-800 px-3 py-2">
              <div className="text-[10px] uppercase text-slate-500">Semantic Veto Floor</div>
              <div className="font-mono font-semibold text-white mt-0.5">
                {weaveState.active_calibration.embedding_veto_floor}
              </div>
            </div>
            <div className="rounded-lg bg-slate-950/70 border border-slate-800 px-3 py-2">
              <div className="text-[10px] uppercase text-slate-500">Domain Overrides</div>
              <div className="font-mono font-semibold text-emerald-300 mt-0.5">
                {Object.keys(weaveState.domain_overrides || {}).length} active
              </div>
            </div>
            <div className="rounded-lg bg-slate-950/70 border border-slate-800 px-3 py-2">
              <div className="text-[10px] uppercase text-slate-500">Human Grades</div>
              <div className="font-mono font-semibold text-amber-300 mt-0.5">
                {
                  (weaveState.annotations || []).filter(
                    (a: any) => a.target_type === "surface_run"
                  ).length
                }{" "}
                surf ·{" "}
                {
                  (weaveState.annotations || []).filter(
                    (a: any) => a.target_type === "bridge_match"
                  ).length
                }{" "}
                bridge
              </div>
            </div>
          </div>
        )}

        {/* 3 Action Buttons */}
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            disabled={!weaveState?.weave_configured || backfillMut.isPending}
            onClick={() => backfillMut.mutate()}
            title="Publishes stored Canary surface runs + 25 non-exact bridge matches to Weave and logs the Canary Baseline Evaluation ($0 SerpApi cost)"
            className="inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium rounded-lg border border-slate-700 bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-100"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${backfillMut.isPending ? "animate-spin" : ""}`} />
            {backfillMut.isPending
              ? "Publishing Stored Traces & Canary Eval..."
              : "1. Backfill Canary & Sample Traces to Weave ($0 SERP)"}
          </button>

          <button
            disabled={calibrateMut.isPending}
            onClick={() => calibrateMut.mutate(false)}
            className="inline-flex items-center gap-1.5 px-4 py-2 text-xs font-medium rounded-lg bg-amber-500 hover:bg-amber-400 disabled:opacity-40 text-slate-950"
          >
            <Sparkles className="w-3.5 h-3.5" />
            {calibrateMut.isPending
              ? "Evaluating Active vs Candidate..."
              : "2. Sync Ratings & Run Calibration Eval"}
          </button>

          <button
            disabled={canaryRunMut.isPending || status.available_surfaces.length === 0}
            onClick={() => canaryRunMut.mutate()}
            title={`Runs only the pinned ${(weaveState?.canary_prompt_ids || []).length || 12}-prompt Canary comparison set (~95% cheaper than all ${status.prompt_count} prompts) and logs Pre vs Post Weave Evaluations`}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium rounded-lg border border-indigo-500/40 bg-indigo-500/15 hover:bg-indigo-500/25 disabled:opacity-40 text-indigo-200"
          >
            <Play className="w-3.5 h-3.5" />
            3. Re-Run {(weaveState?.canary_prompt_ids || []).length || 12}-Prompt Canary Live
          </button>
        </div>

        {/* Latest Calibration Before-vs-After Summary */}
        {(calResult || weaveState?.active_calibration?.eval_summary?.compared_against_label) && (() => {
          const summary = calResult?.eval_summary || weaveState?.active_calibration?.eval_summary || {};
          const evalUrl = calResult?.weave_eval_url || weaveState?.active_calibration?.weave_eval_url || "";
          const blocked = Boolean(calResult?.regression_blocked ?? summary.regression_blocked);
          const labelName =
            calResult?.active_calibration?.label ||
            weaveState?.active_calibration?.label ||
            `v${calResult?.new_version_id ?? 0}`;

          return (
            <div className="rounded-lg border border-slate-800 bg-slate-950/80 p-3.5 space-y-2.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-amber-200">
                  Before ({summary.compared_against_label || "Baseline"}) vs After ({labelName})
                </span>
                {evalUrl && (
                  <a
                    href={evalUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 text-amber-300 hover:underline font-medium"
                  >
                    Compare Side-by-Side in W&amp;B Weave <ExternalLink className="w-3 h-3" />
                  </a>
                )}
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
                <div className="rounded bg-slate-900/80 border border-slate-800 p-2.5">
                  <div className="text-[10px] uppercase text-slate-400">Surface Framing Agreement</div>
                  {summary.rated_surface_count > 0 ? (
                    <div className="mt-1 font-mono text-slate-200">
                      {Math.round((summary.surface_framing_agreement_before || 0) * 100)}% &rarr;{" "}
                      <strong className="text-emerald-300">
                        {Math.round((summary.surface_framing_agreement_after || 0) * 100)}%
                      </strong>{" "}
                      <span className="text-[10px] text-slate-400">
                        ({summary.rated_surface_count} graded
                        {summary.holdout_agreement_after !== null && summary.holdout_agreement_after !== undefined
                          ? ` · Holdout ${Math.round(summary.holdout_agreement_after * 100)}%`
                          : " · judge examples are only learned once 6 answers are graded"}
                        )
                      </span>
                      {summary.framing_noise !== null && summary.framing_noise !== undefined && (
                        <div className="mt-1 text-[10px] text-slate-400 font-sans">
                          Judge noise between two runs: {Math.round(summary.framing_noise * 100)} pts · needed{" "}
                          {Math.round((summary.framing_min_gain || 0) * 100)} pts to count · result:{" "}
                          <strong className="text-slate-200">{summary.framing_outcome}</strong>
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="mt-1 text-slate-500">No surface grades yet</div>
                  )}
                </div>

                <div className="rounded bg-slate-900/80 border border-slate-800 p-2.5">
                  <div className="text-[10px] uppercase text-slate-400">GSC Bridge Match F1</div>
                  {summary.rated_bridge_count > 0 && summary.bridge_sweep_skipped_reason ? (
                    <div className="mt-1 text-slate-400">{summary.bridge_sweep_skipped_reason}</div>
                  ) : summary.rated_bridge_count > 0 ? (
                    <div className="mt-1 font-mono text-slate-200">
                      {(summary.bridge_f1_before ?? 0).toFixed(2)} &rarr;{" "}
                      <strong className="text-emerald-300">
                        {(summary.bridge_f1_after ?? 0).toFixed(2)}
                      </strong>{" "}
                      <span className="text-[10px] text-slate-400">
                        ({summary.rated_bridge_count} graded
                        {summary.bridge_holdout_count
                          ? ` · scored on ${summary.bridge_holdout_count} held out`
                          : ""}
                        )
                      </span>
                    </div>
                  ) : (
                    <div className="mt-1 text-slate-500">No bridge grades yet</div>
                  )}
                  {summary.fanout_total > 0 && (
                    <div className="mt-1 text-[10px] text-slate-400 font-mono">
                      Fan-outs linked to a GSC query: {summary.fanout_links_before.toLocaleString()} &rarr;{" "}
                      {summary.fanout_links_after.toLocaleString()} of {summary.fanout_total.toLocaleString()}
                    </div>
                  )}
                </div>

                <div className="rounded bg-slate-900/80 border border-slate-800 p-2.5">
                  <div className="text-[10px] uppercase text-slate-400">12-Prompt Canary Flips</div>
                  {summary.canary_judge_changed === false ? (
                    <div className="mt-1 text-slate-400">
                      Framing judge unchanged, so no Canary runs were re-judged
                    </div>
                  ) : (
                    <div className="mt-1 font-mono text-slate-200">
                      {(summary.canary_flips || []).length} surface run(s) flipped across{" "}
                      {summary.canary_prompt_count ?? 12} Canary prompts
                    </div>
                  )}
                </div>
              </div>

              {blocked && (
                <div className="rounded border border-rose-500/40 bg-rose-950/30 p-2.5 flex flex-wrap items-center justify-between gap-2 text-rose-200">
                  <div className="flex items-center gap-1.5">
                    <ShieldAlert className="w-4 h-4 text-rose-400 shrink-0" />
                    <span>
                      <strong>Regression Gate Held Promotion:</strong>{" "}
                      {summary.bridge_regressed && summary.surface_regressed
                        ? "Framing agreement and bridge F1 both fell below the active baseline."
                        : summary.bridge_regressed
                        ? "Bridge F1 on the held-out grades fell below the active baseline."
                        : "Framing agreement fell below the active baseline."}
                    </span>
                  </div>
                  <button
                    disabled={calibrateMut.isPending}
                    onClick={() => calibrateMut.mutate(true)}
                    className="px-2.5 py-1 rounded bg-rose-500/25 hover:bg-rose-500/40 border border-rose-500/40 text-rose-100 text-[11px] font-medium"
                  >
                    Force Promote Anyway
                  </button>
                </div>
              )}
            </div>
          );
        })()}

        {/* Version Rollback History + Recent Human Grades Undo */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 pt-1">
          <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 space-y-2 text-xs">
            <div className="font-semibold text-slate-200 flex items-center gap-1.5">
              <History className="w-3.5 h-3.5 text-indigo-400" />
              Calibration Versions &amp; 1-Click Rollback
            </div>
            <div className="divide-y divide-slate-800/70 max-h-44 overflow-y-auto pr-1">
              {(weaveState?.versions || []).map((v: any) => (
                <div key={v.version_id} className="py-1.5 flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="font-mono font-medium text-slate-100">
                        {v.label}
                      </span>
                      {v.is_active && (
                        <span className="px-1.5 py-0.5 rounded bg-emerald-500/20 text-emerald-300 text-[10px]">
                          Active
                        </span>
                      )}
                      {v.regression_blocked && !v.is_active && (
                        <span className="px-1.5 py-0.5 rounded bg-rose-500/20 text-rose-300 text-[10px]">
                          Blocked
                        </span>
                      )}
                    </div>
                    <div className="text-[10px] text-slate-500 font-mono">
                      emb &ge; {v.min_embedding_score} · tok &ge; {v.min_token_score} · veto &lt;{" "}
                      {v.embedding_veto_floor} · {(v.framing_few_shots || []).length} shots
                    </div>
                  </div>
                  {!v.is_active && (
                    <button
                      disabled={rollbackMut.isPending}
                      onClick={() => rollbackMut.mutate(v.version_id)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-amber-200 text-[11px] shrink-0"
                    >
                      <RotateCcw className="w-3 h-3" /> Rollback
                    </button>
                  )}
                </div>
              ))}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 space-y-2 text-xs">
            <div className="font-semibold text-slate-200 flex items-center justify-between">
              <span>Recent Human Grades (1-Click Undo + Weave Purge)</span>
              <span className="text-[10px] text-slate-500 font-normal">
                {(weaveState?.annotations || []).length} shown
              </span>
            </div>
            {!(weaveState?.annotations || []).length ? (
              <p className="text-[11px] text-slate-500">
                No grades recorded yet. Open any prompt in Tab 1 or expand a GSC bridge match in Tab 2 to grade results!
              </p>
            ) : (
              <div className="divide-y divide-slate-800/70 max-h-44 overflow-y-auto pr-1">
                {(weaveState?.annotations || []).map((ann: any) => (
                  <div key={ann.id} className="py-1.5 flex items-center justify-between gap-2">
                    <div className="min-w-0 text-[11px]">
                      <div className="text-slate-200 truncate">
                        {ann.target_type === "surface_run" ? (
                          <>
                            <span className="text-amber-300 font-mono">[run #{ann.prompt_run_id}]</span>{" "}
                            Framing &rarr; <strong>{ann.human_framing || "graded"}</strong>
                            {ann.source === "mcp" && (
                              <span
                                className="ml-1.5 px-1 py-0.5 rounded border border-slate-600 text-[9px] uppercase text-slate-400"
                                title="Suggested by an agent over MCP. It changes nothing until a person grades the same item."
                              >
                                agent suggestion
                              </span>
                            )}
                          </>
                        ) : (
                          <>
                            <span className="text-sky-300 font-mono">[bridge]</span>{" "}
                            &ldquo;{ann.source_text}&rdquo; &rarr; &ldquo;{ann.candidate_query}&rdquo; (
                            <strong>{ann.bridge_verdict}</strong>)
                            {ann.source === "mcp" && (
                              <span
                                className="ml-1.5 px-1 py-0.5 rounded border border-slate-600 text-[9px] uppercase text-slate-400"
                                title="Suggested by an agent over MCP. It changes nothing until a person grades the same item."
                              >
                                agent suggestion
                              </span>
                            )}
                          </>
                        )}
                      </div>
                      {ann.note && (
                        <div className="text-[10px] text-slate-500 truncate">{ann.note}</div>
                      )}
                    </div>
                    <button
                      disabled={undoGradeMut.isPending}
                      onClick={() => undoGradeMut.mutate(ann.id)}
                      title="Delete grade from SQLite and purge feedback from W&B Weave"
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-800 hover:bg-rose-950 text-slate-300 hover:text-rose-200 text-[10px] shrink-0"
                    >
                      <RotateCcw className="w-2.5 h-2.5" /> Undo
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Prioritized SEO <-> AI Opportunities */}
      <div className="space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-white">
            Prioritized SEO &harr; AI Search Opportunities ({opportunities.length})
          </h3>
          <span className="text-xs text-slate-400">
            Position-controlled (&le;1.5 rank slip, &ge;100 impr/period) · Evaluated across full dataset
          </span>
        </div>

        {isLoading ? (
          <div className="p-8 text-xs text-slate-500">Computing opportunities...</div>
        ) : opportunities.length === 0 ? (
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-8 text-center text-xs text-slate-400">
            Sync Google Search Console via the API above (or click Load Demo Project) and run prompts across AI Overviews, AI Mode &amp; OpenAI Web Search to surface prioritized opportunities.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {opportunities.map((opp: any, idx: number) => {
              const isConfirmedAio = opp.type === "aio_ctr_cannibalization";
              const isSuspectedDrop = opp.type === "suspected_zero_click_drop";
              const Icon =
                isConfirmedAio || isSuspectedDrop
                  ? TrendingDown
                  : opp.type === "striking_distance_fanout"
                  ? Zap
                  : AlertTriangle;
              const badgeColor = isConfirmedAio
                ? "bg-rose-500/15 text-rose-300 border-rose-500/30"
                : isSuspectedDrop
                ? "bg-amber-500/15 text-amber-300 border-amber-500/30"
                : opp.type === "striking_distance_fanout"
                ? "bg-indigo-500/15 text-indigo-300 border-indigo-500/30"
                : "bg-sky-500/15 text-sky-300 border-sky-500/30";

              return (
                <div
                  key={idx}
                  className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 flex flex-col justify-between space-y-3"
                >
                  <div className="space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <span
                        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] border ${badgeColor}`}
                      >
                        <Icon className="w-3 h-3" />
                        {OPPORTUNITY_LABELS[opp.type] ?? opp.type.replaceAll("_", " ")}
                      </span>
                      <span className="font-mono text-xs text-slate-300">
                        {opp.metric_badge} · Priority {opp.priority}
                      </span>
                    </div>
                    <h4 className="text-sm font-semibold text-white">{opp.title}</h4>
                    <p className="text-xs text-slate-300 leading-relaxed">{opp.summary}</p>
                    <div className="rounded-lg bg-slate-950/70 border border-slate-800 p-2.5 text-xs text-slate-400">
                      <strong className="text-slate-200">Next Step:</strong> {opp.action}
                    </div>
                  </div>

                  {opp.query && (
                    <div className="pt-1 flex justify-end gap-2">
                      {isSuspectedDrop && status.serpapi_configured && (
                        <button
                          disabled={verifySerpMut.isPending}
                          onClick={() => verifySerpMut.mutate(opp.query)}
                          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-sky-300 text-xs font-medium"
                        >
                          <Compass className="w-3.5 h-3.5" /> Verify AIO Live
                        </button>
                      )}
                      <button
                        disabled={trackPromptMut.isPending}
                        onClick={() => trackPromptMut.mutate(opp.query)}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-indigo-300 text-xs font-medium"
                      >
                        Generate Tracked Prompts <ArrowUpRight className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
