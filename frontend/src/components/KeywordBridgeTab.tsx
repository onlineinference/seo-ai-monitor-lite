import { Fragment, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpRight,
  ChevronDown,
  ChevronRight,
  Compass,
  Info,
  Plus,
  RefreshCw,
  Search,
  Wand2,
} from "lucide-react";
import { api, ApiStatus } from "../api";

function SurfaceMiniBadges({ surfaces }: { surfaces?: Record<string, any> }) {
  if (!surfaces || Object.keys(surfaces).length === 0) {
    return <span className="text-[10px] text-slate-500">Not scanned yet</span>;
  }
  const labels: Record<string, string> = {
    ai_overview: "AIO",
    ai_mode: "AI Mode",
    chatgpt: "ChatGPT",
  };
  return (
    <div className="inline-flex flex-wrap gap-1">
      {(["ai_overview", "ai_mode", "chatgpt"] as const).map((k) => {
        const s = surfaces[k];
        if (!s) return null;
        const positive = s.brand_mentioned || s.brand_cited;
        return (
          <span
            key={k}
            className={`px-1.5 py-0.5 rounded text-[10px] border ${
              positive
                ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                : "bg-slate-800 text-slate-400 border-slate-700"
            }`}
          >
            {labels[k]}:{" "}
            {s.brand_cited ? "Cited" : s.brand_mentioned ? s.rank_display || "Mentioned" : "Omitted"}
          </span>
        );
      })}
    </div>
  );
}

export function KeywordBridgeTab({
  status,
  onGoToSync,
  onInspectPrompt,
}: {
  status: ApiStatus;
  onGoToSync: () => void;
  onInspectPrompt: (promptId: number) => void;
}) {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [onlyConnectedQueries, setOnlyConnectedQueries] = useState(false);
  const [onlyPromptPages, setOnlyPromptPages] = useState(true);
  const [expandedQuery, setExpandedQuery] = useState<string | null>(null);
  const [expandedPage, setExpandedPage] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ["bridge", search, onlyConnectedQueries],
    queryFn: () => api.getBridge(search || undefined, onlyConnectedQueries),
  });

  const enrichMut = useMutation({
    mutationFn: (query: string) => api.enrichKeyword(query),
    onSuccess: (res) => {
      setExpandedQuery(res.query);
      qc.invalidateQueries({ queryKey: ["bridge"] });
      qc.invalidateQueries({ queryKey: ["opportunities"] });
    },
  });

  const synthMut = useMutation({
    mutationFn: (seedQuery?: string) =>
      api.synthesizePrompts({ count: seedQuery ? 3 : 5, seed_query: seedQuery, auto_save: true }),
    onSuccess: (res) => {
      setNotice(`Generated and added ${res.saved_count} tracked prompts from Search Console & SERP signals!`);
      qc.invalidateQueries({ queryKey: ["prompts"] });
      qc.invalidateQueries({ queryKey: ["bridge"] });
      qc.invalidateQueries({ queryKey: ["status"] });
    },
  });

  if (isLoading || !data) {
    return <div className="p-8 text-xs text-slate-400">Loading Search Console &amp; SERP Keyword Bridge...</div>;
  }

  const displayedPages =
    onlyPromptPages && data.prompt_related_pages?.length > 0
      ? data.prompt_related_pages
      : onlyPromptPages
      ? data.prompt_related_pages || []
      : data.pages || [];

  return (
    <div className="space-y-6">
      {/* Action Header */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-white">
            Search Console Queries &amp; Pages &harr; Monitored Prompts &amp; AI Fan-Outs
          </h3>
          <p className="text-xs text-slate-400 mt-0.5">
            Click any query or landing page row to inspect the exact monitored prompts, `web_search` fan-out queries, and GSC query-to-page pairs behind it.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-500 absolute left-2.5 top-2" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search queries, URLs, or prompts..."
              className="pl-8 pr-3 py-1.5 text-xs rounded-lg bg-slate-950 border border-slate-800 text-slate-200 w-56"
            />
          </div>
          <button
            onClick={onGoToSync}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 text-slate-200"
          >
            <RefreshCw className="w-3.5 h-3.5" /> Sync GSC API
          </button>
          <button
            disabled={synthMut.isPending || status.gsc_row_count === 0}
            onClick={() => synthMut.mutate(undefined)}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white"
          >
            <Wand2 className="w-3.5 h-3.5" />
            {synthMut.isPending ? "Synthesizing..." : "Generate 5 Prompts from GSC"}
          </button>
        </div>
      </div>

      {data.data_mode === "single_day" && (
        <div className="rounded-lg border border-sky-500/30 bg-sky-950/25 px-4 py-2.5 text-xs text-sky-200 flex items-center gap-2">
          <Info className="w-4 h-4 text-sky-400 shrink-0" />
          <span>
            Only 1 date of Search Console data is stored right now. Sync a 28-day or 90-day window in Tab 3 to unlock period-over-period CTR cannibalization alerts.
          </span>
        </div>
      )}

      {notice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300">
          {notice}
        </div>
      )}

      {/* 1. GSC Queries + Connected Prompts & Fan-Outs Table */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-3">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              1. Search Console Queries &harr; Prompts &amp; Fan-Outs ({data.queries.length})
            </h4>
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-[11px]">
              <button
                onClick={() => setOnlyConnectedQueries(false)}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  !onlyConnectedQueries
                    ? "bg-slate-800 text-white font-medium"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                All GSC Queries ({data.total_queries.toLocaleString()})
              </button>
              <button
                onClick={() => setOnlyConnectedQueries(true)}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  onlyConnectedQueries
                    ? "bg-indigo-600 text-white font-medium"
                    : "text-indigo-300 hover:text-white"
                }`}
              >
                Prompt / Fan-Out Connected ({data.connected_query_count.toLocaleString()})
              </button>
            </div>
          </div>

          <span className="text-[11px] text-slate-400">
            Click any query row to view its mapped prompts, fan-out queries &amp; SERP signals
          </span>
        </div>

        <table className="w-full text-left border-collapse text-xs">
          <thead>
            <tr className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
              <th className="py-2.5 px-4">Query &amp; Top GSC Page</th>
              <th className="py-2.5 px-2 text-right">Clicks</th>
              <th className="py-2.5 px-2 text-right">Impr.</th>
              <th className="py-2.5 px-2 text-right">CTR (Δ)</th>
              <th className="py-2.5 px-2 text-right">Wtd Pos</th>
              <th className="py-2.5 px-3 text-center">SERP Signals</th>
              <th className="py-2.5 px-3 text-center">AI Bridge</th>
              <th className="py-2.5 px-4 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70">
            {data.queries.length === 0 ? (
              <tr>
                <td colSpan={8} className="py-8 text-center text-slate-500">
                  {onlyConnectedQueries
                    ? "No GSC queries matched current prompts or fan-outs yet."
                    : "No Search Console queries yet. Sync via the GSC API in Tab 3 or click Load Demo Project."}
                </td>
              </tr>
            ) : (
              data.queries.map((q: any) => {
                const isExpanded = expandedQuery === q.query;
                const hasSignals =
                  q.has_ai_overview !== null ||
                  q.paa_questions?.length > 0 ||
                  q.autocomplete?.length > 0;
                const mappedPrompts: any[] = q.mapped_prompts || [];
                const fanoutDetails: any[] = q.fanout_details || [];

                return (
                  <Fragment key={q.query}>
                    <tr
                      onClick={() => setExpandedQuery(isExpanded ? null : q.query)}
                      className="hover:bg-slate-800/40 cursor-pointer"
                    >
                      <td className="py-3 px-4 max-w-xs">
                        <div className="flex items-center gap-1.5 font-medium text-slate-100">
                          {isExpanded ? (
                            <ChevronDown className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
                          ) : (
                            <ChevronRight className="w-3.5 h-3.5 text-slate-500 shrink-0" />
                          )}
                          <span className="truncate">{q.query}</span>
                        </div>
                        {q.top_page && (
                          <div className="text-[11px] text-slate-500 truncate pl-5">
                            {q.top_page}
                          </div>
                        )}
                      </td>
                      <td className="py-3 px-2 text-right font-mono text-slate-200">
                        {q.clicks.toLocaleString()}
                      </td>
                      <td className="py-3 px-2 text-right font-mono text-slate-300">
                        {q.impressions.toLocaleString()}
                      </td>
                      <td className="py-3 px-2 text-right font-mono">
                        <span className="text-slate-200">{(q.ctr * 100).toFixed(1)}%</span>
                        {typeof q.ctr_delta_pct === "number" && (
                          <span
                            className={`ml-1.5 px-1.5 py-0.5 rounded text-[10px] ${
                              q.ctr_delta_pct <= -20
                                ? "bg-rose-500/20 text-rose-300"
                                : q.ctr_delta_pct > 5
                                ? "bg-emerald-500/15 text-emerald-300"
                                : "bg-slate-800 text-slate-400"
                            }`}
                          >
                            {q.ctr_delta_pct > 0 ? `+${q.ctr_delta_pct}%` : `${q.ctr_delta_pct}%`}
                          </span>
                        )}
                      </td>
                      <td className="py-3 px-2 text-right font-mono text-slate-300">
                        {q.avg_position}
                      </td>
                      <td className="py-3 px-3 text-center">
                        {hasSignals ? (
                          <div className="inline-flex flex-wrap justify-center gap-1">
                            {q.has_ai_overview !== null && (
                              <span
                                className={`px-2 py-0.5 rounded text-[10px] ${
                                  q.has_ai_overview
                                    ? q.aio_brand_cited
                                      ? "bg-emerald-500/20 text-emerald-300"
                                      : "bg-amber-500/20 text-amber-300"
                                    : "bg-slate-800 text-slate-400"
                                }`}
                              >
                                {q.has_ai_overview
                                  ? q.aio_brand_cited
                                    ? "AIO Cited"
                                    : q.aio_brand_mentioned
                                    ? "AIO Mention (No Link)"
                                    : "AIO (Omitted)"
                                  : "No AIO"}
                              </span>
                            )}
                            {q.brand_organic_position && (
                              <span className="px-1.5 py-0.5 rounded text-[10px] bg-sky-500/15 text-sky-300">
                                Org #{q.brand_organic_position}
                              </span>
                            )}
                          </div>
                        ) : (
                          <span className="text-[11px] text-slate-600">Not enriched</span>
                        )}
                      </td>
                      <td className="py-3 px-3 text-center">
                        <div className="inline-flex flex-wrap justify-center gap-1">
                          {q.fanout_hit_count > 0 && (
                            <span className="px-2 py-0.5 rounded text-[10px] bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
                              {q.fanout_hit_count}x Fan-Out
                            </span>
                          )}
                          {mappedPrompts.length > 0 && (
                            <span className="px-2 py-0.5 rounded text-[10px] bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                              {mappedPrompts.length} prompt(s)
                            </span>
                          )}
                        </div>
                      </td>
                      <td
                        className="py-3 px-4 text-right"
                        onClick={(e) => e.stopPropagation()}
                      >
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            disabled={enrichMut.isPending}
                            onClick={() => enrichMut.mutate(q.query)}
                            title="Fetch SERP AIO, Organic Top 10, PAA & Autocomplete signals"
                            className="inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-sky-300 text-[11px]"
                          >
                            <Compass className="w-3 h-3" /> Signals
                          </button>
                          <button
                            disabled={synthMut.isPending}
                            onClick={() => synthMut.mutate(q.query)}
                            title="Generate buyer prompts from this query"
                            className="inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-indigo-300 text-[11px]"
                          >
                            <Plus className="w-3 h-3" /> Prompts
                          </button>
                        </div>
                      </td>
                    </tr>

                    {isExpanded && (
                      <tr className="bg-slate-950/80">
                        <td colSpan={8} className="px-6 py-4 space-y-4">
                          {/* AI Bridge Details: Mapped Prompts + Observed Fan-Outs + Ranking Pages */}
                          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 text-xs">
                            <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3.5 space-y-2">
                              <div className="font-semibold text-emerald-300 flex items-center justify-between">
                                <span>Mapped Monitored Prompts ({mappedPrompts.length})</span>
                                <span className="text-[10px] font-normal text-slate-400">
                                  Matched via exact / embedding cosine / token overlap
                                </span>
                              </div>
                              {mappedPrompts.length === 0 ? (
                                <p className="text-slate-500 text-[11px]">
                                  No tracked prompt maps directly to &ldquo;{q.query}&rdquo; as its primary keyword yet. Click <strong>+ Prompts</strong> on the right to generate buyer prompts from it.
                                </p>
                              ) : (
                                <div className="divide-y divide-slate-800/80">
                                  {mappedPrompts.map((mp: any) => (
                                    <div key={mp.prompt_id} className="py-2 first:pt-0 last:pb-0 space-y-1.5">
                                      <div className="flex items-start justify-between gap-2">
                                        <span className="text-slate-100 font-medium leading-snug">
                                          {mp.prompt_text}
                                        </span>
                                        <button
                                          onClick={() => onInspectPrompt(mp.prompt_id)}
                                          className="inline-flex items-center gap-0.5 px-2 py-0.5 rounded bg-indigo-600/20 hover:bg-indigo-600/35 text-indigo-300 text-[11px] shrink-0"
                                        >
                                          Inspect <ArrowUpRight className="w-3 h-3" />
                                        </button>
                                      </div>
                                      <div className="flex flex-wrap items-center gap-2">
                                        <span className="px-1.5 py-0.5 rounded bg-slate-800 text-slate-400 font-mono text-[10px]">
                                          {mp.match_method} ({mp.similarity})
                                        </span>
                                        <SurfaceMiniBadges surfaces={mp.surfaces} />
                                      </div>
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>

                            <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3.5 space-y-2">
                              <div className="font-semibold text-indigo-300 flex items-center justify-between">
                                <span>Observed AI `web_search` Fan-Out Hits ({fanoutDetails.length})</span>
                                <span className="text-[10px] font-normal text-slate-400">
                                  Sub-queries emitted by AI while answering prompts
                                </span>
                              </div>
                              {fanoutDetails.length === 0 ? (
                                <p className="text-slate-500 text-[11px]">
                                  No observed OpenAI `web_search` fan-out queries have matched &ldquo;{q.query}&rdquo; yet. Run prompts in Tab 1 to capture live fan-out sub-queries.
                                </p>
                              ) : (
                                <div className="divide-y divide-slate-800/80">
                                  {fanoutDetails.map((fd: any, i: number) => (
                                    <div key={i} className="py-2 first:pt-0 last:pb-0 space-y-1">
                                      <div className="flex items-center justify-between gap-2">
                                        <span className="font-mono text-indigo-200">
                                          &ldquo;{fd.fanout_query}&rdquo;
                                        </span>
                                        <span className="px-1.5 py-0.5 rounded bg-slate-800 text-slate-400 font-mono text-[10px] shrink-0">
                                          {fd.match_method} ({fd.similarity})
                                        </span>
                                      </div>
                                      <div className="flex items-center justify-between gap-2 text-[11px] text-slate-400">
                                        <span className="truncate">
                                          From prompt: {fd.prompt_text}
                                        </span>
                                        <button
                                          onClick={() => onInspectPrompt(fd.prompt_id)}
                                          className="inline-flex items-center gap-0.5 text-indigo-300 hover:underline shrink-0"
                                        >
                                          View Run <ArrowUpRight className="w-3 h-3" />
                                        </button>
                                      </div>
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>
                          </div>

                          {/* GSC Pages for this Query + SERP Signals */}
                          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs pt-1 border-t border-slate-800/70">
                            <div>
                              <div className="font-medium text-slate-300 mb-1.5">
                                GSC Pages Ranking for &ldquo;{q.query}&rdquo;
                              </div>
                              {q.gsc_pages?.length > 0 ? (
                                <div className="space-y-1 text-[11px]">
                                  {q.gsc_pages.map((gp: any) => (
                                    <div key={gp.canonical_url} className="flex items-center justify-between gap-2">
                                      <span className="font-mono text-slate-300 truncate">
                                        {gp.canonical_url}
                                      </span>
                                      <span className="text-slate-400 font-mono shrink-0">
                                        {gp.impressions.toLocaleString()} impr · Pos {gp.avg_position}
                                      </span>
                                    </div>
                                  ))}
                                </div>
                              ) : (
                                <p className="text-slate-500">No page URL recorded.</p>
                              )}
                            </div>

                            <div>
                              <div className="font-medium text-slate-300 mb-1.5">
                                People Also Ask &amp; Autocomplete
                              </div>
                              {q.paa_questions?.length > 0 && (
                                <ul className="space-y-1 text-slate-400 list-disc pl-4 mb-2">
                                  {q.paa_questions.map((pq: string, i: number) => (
                                    <li key={i}>{pq}</li>
                                  ))}
                                </ul>
                              )}
                              {q.autocomplete?.length > 0 && (
                                <div className="flex flex-wrap gap-1">
                                  {q.autocomplete.map((ac: string, i: number) => (
                                    <span
                                      key={i}
                                      className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800 text-slate-300 text-[11px]"
                                    >
                                      {ac}
                                    </span>
                                  ))}
                                </div>
                              )}
                              {!q.paa_questions?.length && !q.autocomplete?.length && (
                                <p className="text-slate-500">
                                  {q.has_ai_overview !== null
                                    ? "No PAA box appeared on this SERP. Click \"Signals\" to refresh PAA & Google Suggest expansions."
                                    : "Click \"Signals\" on the right to fetch live PAA & Google Autocomplete expansions."}
                                </p>
                              )}
                            </div>

                            <div>
                              <div className="font-medium text-slate-300 mb-1">
                                Detected SERP Features &amp; Top Organic Domains
                              </div>
                              <div className="flex flex-wrap gap-1 mb-2">
                                {(q.serp_features || []).map((f: string) => (
                                  <span
                                    key={f}
                                    className="px-2 py-0.5 rounded bg-indigo-500/15 text-indigo-300 text-[10px]"
                                  >
                                    {f.replaceAll("_", " ")}
                                  </span>
                                ))}
                              </div>
                              {q.top_organic_domains?.length > 0 && (
                                <div className="text-[11px] text-slate-400">
                                  Top Organic: {q.top_organic_domains.join(", ")}
                                </div>
                              )}
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {/* 2. Aggregated GSC Landing Pages Appearing Related to Monitored Prompts */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-3">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              2. GSC Landing Pages &amp; Queries Related to Monitored Prompts ({displayedPages.length})
            </h4>
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-[11px]">
              <button
                onClick={() => setOnlyPromptPages(true)}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  onlyPromptPages
                    ? "bg-indigo-600 text-white font-medium"
                    : "text-indigo-300 hover:text-white"
                }`}
              >
                Prompt-Related Pages ({data.prompt_related_page_count.toLocaleString()})
              </button>
              <button
                onClick={() => setOnlyPromptPages(false)}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  !onlyPromptPages
                    ? "bg-slate-800 text-white font-medium"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                All GSC Pages ({data.total_pages.toLocaleString()})
              </button>
            </div>
          </div>

          <span className="text-[11px] text-slate-400">
            Aggregates GSC URLs tied via prompt keywords, AI fan-outs, SERP Top-10, or AI citations · Click any URL to expand
          </span>
        </div>

        <table className="w-full text-left border-collapse text-xs">
          <thead>
            <tr className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
              <th className="py-2.5 px-4">GSC Landing Page &amp; Related Search Queries</th>
              <th className="py-2.5 px-2 text-right">Clicks</th>
              <th className="py-2.5 px-2 text-right">Impr.</th>
              <th className="py-2.5 px-2 text-right">Wtd Pos</th>
              <th className="py-2.5 px-3 text-center">Connected Prompts</th>
              <th className="py-2.5 px-4 text-center">Cited By AI Surfaces</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60">
            {displayedPages.length === 0 ? (
              <tr>
                <td colSpan={6} className="py-8 text-center text-slate-500">
                  {onlyPromptPages
                    ? "No GSC landing pages connected to tracked prompts yet."
                    : "No GSC landing pages available yet."}
                </td>
              </tr>
            ) : (
              displayedPages.map((pg: any) => {
                const isExpanded = expandedPage === pg.canonical_url;
                const relQueries: any[] = pg.related_gsc_queries || [];
                const previewQueries =
                  relQueries.length > 0 ? relQueries : pg.top_gsc_queries || [];

                return (
                  <Fragment key={pg.canonical_url}>
                    <tr
                      onClick={() => setExpandedPage(isExpanded ? null : pg.canonical_url)}
                      className="hover:bg-slate-800/40 cursor-pointer"
                    >
                      <td className="py-3 px-4 max-w-lg">
                        <div className="flex items-center gap-1.5">
                          {isExpanded ? (
                            <ChevronDown className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
                          ) : (
                            <ChevronRight className="w-3.5 h-3.5 text-slate-500 shrink-0" />
                          )}
                          <span className="font-mono text-slate-100 truncate text-xs">
                            {pg.canonical_url}
                          </span>
                        </div>
                        {previewQueries.length > 0 && (
                          <div className="flex flex-wrap gap-1 mt-1.5 pl-5">
                            {previewQueries.slice(0, 4).map((rq: any) => (
                              <span
                                key={rq.query}
                                className="px-2 py-0.5 rounded bg-slate-950 border border-slate-800 text-[10px] text-slate-300"
                              >
                                {rq.query}{" "}
                                <span className="text-slate-500 font-mono">
                                  ({rq.impressions.toLocaleString()} impr · P{rq.avg_position})
                                </span>
                              </span>
                            ))}
                            {previewQueries.length > 4 && (
                              <span className="text-[10px] text-slate-500 self-center">
                                +{previewQueries.length - 4} more
                              </span>
                            )}
                          </div>
                        )}
                      </td>
                      <td className="py-3 px-2 text-right font-mono text-slate-200">
                        {pg.clicks.toLocaleString()}
                      </td>
                      <td className="py-3 px-2 text-right font-mono text-slate-300">
                        {pg.impressions.toLocaleString()}
                      </td>
                      <td className="py-3 px-2 text-right font-mono text-slate-300">
                        {pg.avg_position}
                      </td>
                      <td className="py-3 px-3 text-center">
                        <div className="inline-flex flex-wrap justify-center gap-1">
                          {pg.related_prompt_count > 0 ? (
                            <span className="px-2 py-0.5 rounded text-[10px] bg-indigo-500/20 text-indigo-200 border border-indigo-500/30">
                              {pg.related_prompt_count} prompt(s)
                            </span>
                          ) : (
                            <span className="text-[11px] text-slate-600">0 prompts</span>
                          )}
                          {relQueries.length > 0 && (
                            <span className="px-2 py-0.5 rounded text-[10px] bg-slate-800 text-slate-300">
                              {relQueries.length} GSC {relQueries.length === 1 ? "query" : "queries"}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3 px-4 text-center">
                        {pg.cited_in_surfaces.length > 0 ? (
                          <div className="inline-flex flex-wrap justify-center gap-1">
                            {pg.cited_in_surfaces.map((s: string) => (
                              <span
                                key={s}
                                className="px-2 py-0.5 rounded text-[10px] bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                              >
                                {s}
                              </span>
                            ))}
                          </div>
                        ) : (
                          <span className="px-2 py-0.5 rounded text-[10px] bg-slate-800 text-slate-500">
                            0 AI Citations
                          </span>
                        )}
                      </td>
                    </tr>

                    {isExpanded && (
                      <tr className="bg-slate-950/80">
                        <td colSpan={6} className="px-6 py-4">
                          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 text-xs">
                            {/* Left: GSC Search Queries on this Page */}
                            <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3.5 space-y-2">
                              <div className="font-semibold text-sky-300 flex items-center justify-between">
                                <span>
                                  {relQueries.length > 0
                                    ? `Prompt-Connected GSC Queries on This Page (${relQueries.length})`
                                    : `Top GSC Search Queries on This Page (${(pg.top_gsc_queries || []).length})`}
                                </span>
                                <span className="text-[10px] font-normal text-slate-400">
                                  Clicks · Impressions · Wtd Pos
                                </span>
                              </div>
                              <div className="divide-y divide-slate-800/80">
                                {(relQueries.length > 0 ? relQueries : pg.top_gsc_queries || []).map(
                                  (rq: any) => (
                                    <div
                                      key={rq.query}
                                      className="py-2 first:pt-0 last:pb-0 flex items-center justify-between gap-2"
                                    >
                                      <div className="min-w-0">
                                        <div className="text-slate-100 font-medium truncate">
                                          {rq.query}
                                        </div>
                                        <div className="flex gap-1.5 mt-0.5">
                                          {rq.prompt_count > 0 && (
                                            <span className="text-[10px] text-emerald-300">
                                              {rq.prompt_count} prompt match(es)
                                            </span>
                                          )}
                                          {rq.fanout_count > 0 && (
                                            <span className="text-[10px] text-indigo-300">
                                              {rq.fanout_count}x fan-out hit(s)
                                            </span>
                                          )}
                                        </div>
                                      </div>
                                      <div className="font-mono text-[11px] text-slate-300 shrink-0 text-right">
                                        {rq.clicks.toLocaleString()} clk · {rq.impressions.toLocaleString()} impr · Pos{" "}
                                        {rq.avg_position}
                                      </div>
                                    </div>
                                  )
                                )}
                              </div>
                            </div>

                            {/* Right: Monitored Prompts Connected to this Page */}
                            <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3.5 space-y-2">
                              <div className="font-semibold text-indigo-300 flex items-center justify-between">
                                <span>
                                  Monitored Prompts Appearing With This Page ({(pg.related_prompts || []).length})
                                </span>
                                <span className="text-[10px] font-normal text-slate-400">
                                  Via GSC Query, Fan-Out, Citation, or SERP Top-10
                                </span>
                              </div>
                              {!pg.related_prompts?.length ? (
                                <p className="text-slate-500 text-[11px]">
                                  No monitored prompts are connected to this URL yet.
                                </p>
                              ) : (
                                <div className="divide-y divide-slate-800/80 max-h-72 overflow-y-auto pr-1">
                                  {pg.related_prompts.map((rp: any) => (
                                    <div key={rp.prompt_id} className="py-2 first:pt-0 last:pb-0 space-y-1.5">
                                      <div className="flex items-start justify-between gap-2">
                                        <span className="text-slate-100 font-medium leading-snug">
                                          {rp.prompt_text}
                                        </span>
                                        <button
                                          onClick={() => onInspectPrompt(rp.prompt_id)}
                                          className="inline-flex items-center gap-0.5 px-2 py-0.5 rounded bg-indigo-600/20 hover:bg-indigo-600/35 text-indigo-300 text-[11px] shrink-0"
                                        >
                                          Inspect <ArrowUpRight className="w-3 h-3" />
                                        </button>
                                      </div>
                                      <div className="flex flex-wrap items-center gap-1.5">
                                        {(rp.via || []).map((v: string) => (
                                          <span
                                            key={v}
                                            className="px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 font-mono text-[10px]"
                                          >
                                            {v.replace("_", " ")}
                                          </span>
                                        ))}
                                        {rp.matched_queries?.length > 0 && (
                                          <span className="text-[10px] text-slate-400 truncate">
                                            via &ldquo;{rp.matched_queries.join('", "')}&rdquo;
                                          </span>
                                        )}
                                      </div>
                                      <SurfaceMiniBadges surfaces={rp.surfaces} />
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
