import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowUpRight,
  Compass,
  FileSpreadsheet,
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
  const fileRef = useRef<HTMLInputElement | null>(null);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [syncError, setSyncError] = useState<string | null>(null);

  const { data: oppsData, isLoading } = useQuery({
    queryKey: ["opportunities"],
    queryFn: api.getOpportunities,
  });

  const uploadMut = useMutation({
    mutationFn: (file: File) => api.uploadGscFile(file),
    onSuccess: (res) => {
      setSyncError(null);
      const modeNote =
        res.data_mode === "zip_aggregate_snapshot"
          ? " (Aggregate ZIP snapshot replaced cleanly; connect GSC API or upload a date+query+page CSV for CTR deltas)"
          : "";
      setSyncMessage(
        `Imported ${res.rows_ingested.toLocaleString()} rows (${res.distinct_queries} queries, ${res.distinct_pages} pages) from ${res.filename}${modeNote}.`
      );
      qc.invalidateQueries();
    },
    onError: (err: Error) => setSyncError(err.message),
  });

  const apiSyncMut = useMutation({
    mutationFn: () => api.syncGscApi(28),
    onSuccess: (res) => {
      setSyncError(null);
      setSyncMessage(
        `Synced ${res.rows_ingested.toLocaleString()} Search Console rows (${res.pages_fetched} API page(s)) from ${res.site_url}.`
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
      {/* Data Sync Card */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="text-sm font-semibold text-white flex items-center gap-2">
              <FileSpreadsheet className="w-4 h-4 text-emerald-400" />
              Option A: Upload Search Console CSV / ZIP (Zero Auth)
            </div>
            <span className="text-[11px] text-slate-400">
              {status.gsc_row_count.toLocaleString()} rows · {status.gsc_data_mode.replaceAll("_", " ")}
            </span>
          </div>
          <p className="text-xs text-slate-400 leading-relaxed">
            Accepts either a combined `date,query,page,clicks,impressions,ctr,position` CSV (enables CTR cannibalization + page attribution, e.g. `sample_data/sample_gsc_export.csv`) or a native GSC UI `.zip` export (replaces prior aggregate query/page snapshots cleanly).
          </p>
          <div>
            <input
              ref={fileRef}
              type="file"
              accept=".csv,.zip"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) uploadMut.mutate(f);
                e.target.value = "";
              }}
            />
            <button
              disabled={uploadMut.isPending}
              onClick={() => fileRef.current?.click()}
              className="px-4 py-2 text-xs font-medium rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white"
            >
              {uploadMut.isPending ? "Importing..." : "Choose GSC .csv or .zip"}
            </button>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="text-sm font-semibold text-white flex items-center gap-2">
              <RefreshCw className="w-4 h-4 text-indigo-400" />
              Option B: Live Google Search Console API Sync
            </div>
            <span
              className={`text-[11px] px-2 py-0.5 rounded ${
                status.gsc_api_configured
                  ? "bg-emerald-500/15 text-emerald-300"
                  : "bg-slate-800 text-slate-500"
              }`}
            >
              {status.gsc_api_configured ? "Service Account Ready" : "Optional"}
            </span>
          </div>
          <p className="text-xs text-slate-400 leading-relaxed">
            Paginates up to 100,000 daily `date × query × page` rows (`25,000` per page via `startRow`) over the last 28 days so impression-weighted positions and CTR deltas stay accurate.
          </p>
          <div className="flex items-center gap-2">
            <button
              disabled={!status.gsc_api_configured || !brand.gsc_site_url || apiSyncMut.isPending}
              onClick={() => apiSyncMut.mutate()}
              className="px-4 py-2 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 text-white"
            >
              {apiSyncMut.isPending ? "Syncing 28d..." : `Sync ${brand.gsc_site_url || "GSC API"}`}
            </button>
            <button
              onClick={onEditBrand}
              className="px-3 py-2 text-xs rounded-lg border border-slate-700 text-slate-300 hover:bg-slate-800"
            >
              Set Property URL
            </button>
          </div>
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
            Import Search Console data and run prompts across AI Overviews, AI Mode &amp; OpenAI Web Search to surface prioritized opportunities.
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
