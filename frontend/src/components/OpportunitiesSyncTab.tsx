import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowUpRight,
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
      setSyncMessage(
        `Imported ${res.rows_ingested.toLocaleString()} rows (${res.distinct_queries} queries, ${res.distinct_pages} pages) from ${res.filename}.`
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
        `Synced ${res.rows_ingested.toLocaleString()} Search Console rows from ${res.site_url}.`
      );
      qc.invalidateQueries();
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
      {/* Data Sync Card: Drag-and-Drop CSV + Optional Live GSC API */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="text-sm font-semibold text-white flex items-center gap-2">
              <FileSpreadsheet className="w-4 h-4 text-emerald-400" />
              Option A: Upload Search Console CSV / ZIP (Zero Auth)
            </div>
            <span className="text-[11px] text-slate-400">
              {status.gsc_row_count.toLocaleString()} rows in SQLite
            </span>
          </div>
          <p className="text-xs text-slate-400 leading-relaxed">
            Drop in a Search Console export (`.zip` or `.csv` with `query`, `page`, `clicks`, `impressions`, `ctr`, `position`, and optional `date` for CTR drop detection). Try `sample_data/sample_gsc_export.csv` to test!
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
            Pulls the last 28 days of daily `date + query + page` rows via `GOOGLE_APPLICATION_CREDENTIALS` so period-over-period CTR cannibalization updates automatically.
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
            Computed automatically from GSC deltas, URL joins &amp; ChatGPT fan-out matches
          </span>
        </div>

        {isLoading ? (
          <div className="p-8 text-xs text-slate-500">Computing opportunities...</div>
        ) : opportunities.length === 0 ? (
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-8 text-center text-xs text-slate-400">
            Import Search Console data and run prompts across AI Overviews, AI Mode &amp; ChatGPT to surface prioritized opportunities.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {opportunities.map((opp: any, idx: number) => {
              const Icon =
                opp.type === "aio_ctr_cannibalization"
                  ? TrendingDown
                  : opp.type === "striking_distance_fanout"
                  ? Zap
                  : AlertTriangle;
              const badgeColor =
                opp.type === "aio_ctr_cannibalization"
                  ? "bg-rose-500/15 text-rose-300 border-rose-500/30"
                  : opp.type === "striking_distance_fanout"
                  ? "bg-indigo-500/15 text-indigo-300 border-indigo-500/30"
                  : "bg-amber-500/15 text-amber-300 border-amber-500/30";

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
                    <div className="pt-1 flex justify-end">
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
