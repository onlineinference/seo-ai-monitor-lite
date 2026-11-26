import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  Compass,
  KeyRound,
  RefreshCw,
  TrendingDown,
  Zap,
} from "lucide-react";
import { api, ApiStatus, BrandProfile } from "../api";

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

  const { data: oppsData, isLoading } = useQuery({
    queryKey: ["opportunities"],
    queryFn: api.getOpportunities,
  });

  const apiSyncMut = useMutation({
    mutationFn: () => api.syncGscApi(daysWindow),
    onSuccess: (res) => {
      setSyncError(null);
      setSyncMessage(
        `Synced ${res.rows_ingested.toLocaleString()} Search Console rows (${res.distinct_queries.toLocaleString()} queries, ${res.distinct_pages.toLocaleString()} pages across ${res.pages_fetched} API page(s)) from ${res.site_url} (${res.start_date} → ${res.end_date}).`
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
                        {opp.type.replaceAll("_", " ")}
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
