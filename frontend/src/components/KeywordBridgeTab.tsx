import { Fragment, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronDown,
  ChevronRight,
  Compass,
  Info,
  Plus,
  Search,
  Upload,
  Wand2,
} from "lucide-react";
import { api, ApiStatus } from "../api";

export function KeywordBridgeTab({
  status,
  onGoToSync,
}: {
  status: ApiStatus;
  onGoToSync: () => void;
}) {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [expandedQuery, setExpandedQuery] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ["bridge", search],
    queryFn: () => api.getBridge(search || undefined),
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

  return (
    <div className="space-y-6">
      {/* Action Header */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-white">
            Search Console Queries &amp; Pages &harr; AI Surfaces &amp; SERP Signals
          </h3>
          <p className="text-xs text-slate-400 mt-0.5">
            Connects GSC clicks, impressions, CTR deltas, and impression-weighted positions to `web_search` fan-out queries, Organic Top-10 rank, PAA, and Autocomplete.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-500 absolute left-2.5 top-2" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search queries or URLs..."
              className="pl-8 pr-3 py-1.5 text-xs rounded-lg bg-slate-950 border border-slate-800 text-slate-200 w-52"
            />
          </div>
          <button
            onClick={onGoToSync}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 text-slate-200"
          >
            <Upload className="w-3.5 h-3.5" /> Import GSC CSV / Sync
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

      {/* Honest Data-Mode Banner when Native GSC ZIP or Single-Date CSV is loaded */}
      {data.data_mode === "zip_aggregate_snapshot" && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-950/25 px-4 py-3 text-xs text-amber-200 flex items-start gap-2.5">
          <Info className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
          <div>
            <strong>Native GSC ZIP Snapshot Mode:</strong> `Queries.csv` and `Pages.csv` are loaded as separate aggregate snapshots (re-uploads replace prior snapshots cleanly). Query fan-out matching and Page URL citation joins work normally; for query&rarr;page attribution and period-over-period CTR cannibalization detection, sync via the live GSC API or upload a combined `date,query,page` CSV.
          </div>
        </div>
      )}
      {data.data_mode === "granular_single_period" && (
        <div className="rounded-lg border border-sky-500/30 bg-sky-950/25 px-4 py-2.5 text-xs text-sky-200 flex items-center gap-2">
          <Info className="w-4 h-4 text-sky-400 shrink-0" />
          <span>
            Single-period query+page CSV loaded. Upload multi-date rows or sync the 28-day GSC API to unlock period-over-period CTR cannibalization alerts.
          </span>
        </div>
      )}

      {notice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300">
          {notice}
        </div>
      )}

      {/* 1. GSC Queries + SERP Keyword Signals Table */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
          <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Search Console Queries + Live SERP Keyword Signals ({data.queries.length}
            {data.total_queries > data.queries.length ? ` of ${data.total_queries}` : ""})
          </h4>
          <span className="text-[11px] text-slate-400">
            Positions are impression-weighted · Click any row for PAA, Autocomplete &amp; SERP features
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
                  No Search Console queries yet. Upload a GSC CSV in Tab 3 or click Load Demo Project.
                </td>
              </tr>
            ) : (
              data.queries.map((q: any) => {
                const isExpanded = expandedQuery === q.query;
                const hasSignals =
                  q.has_ai_overview !== null ||
                  q.paa_questions?.length > 0 ||
                  q.autocomplete?.length > 0;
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
                            <span className="px-2 py-0.5 rounded text-[10px] bg-indigo-500/20 text-indigo-300">
                              {q.fanout_hit_count}x Fan-Out
                            </span>
                          )}
                          {q.mapped_prompts?.length > 0 && (
                            <span className="px-2 py-0.5 rounded text-[10px] bg-slate-800 text-slate-300">
                              {q.mapped_prompts.length} prompt(s)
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
                      <tr className="bg-slate-950/70">
                        <td colSpan={8} className="px-6 py-4">
                          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
                            <div>
                              <div className="font-medium text-slate-300 mb-1.5">
                                People Also Ask (SERP PAA)
                              </div>
                              {q.paa_questions?.length > 0 ? (
                                <ul className="space-y-1 text-slate-400 list-disc pl-4">
                                  {q.paa_questions.map((pq: string, i: number) => (
                                    <li key={i}>{pq}</li>
                                  ))}
                                </ul>
                              ) : (
                                <p className="text-slate-500">
                                  Click &ldquo;Signals&rdquo; (with SERPAPI_KEY) to capture live PAA questions.
                                </p>
                              )}
                            </div>

                            <div>
                              <div className="font-medium text-slate-300 mb-1.5">
                                Google Autocomplete Modifiers
                              </div>
                              {q.autocomplete?.length > 0 ? (
                                <div className="flex flex-wrap gap-1.5">
                                  {q.autocomplete.map((ac: string, i: number) => (
                                    <span
                                      key={i}
                                      className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800 text-slate-300 text-[11px]"
                                    >
                                      {ac}
                                    </span>
                                  ))}
                                </div>
                              ) : (
                                <p className="text-slate-500">
                                  Click &ldquo;Signals&rdquo; to pull free Google Suggest long-tail expansions.
                                </p>
                              )}
                            </div>

                            <div className="space-y-2">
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

      {/* 2. Landing Page URL Join + OpenAI web_search Fan-Out Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <div className="lg:col-span-7 rounded-xl border border-slate-800 bg-slate-900/70 overflow-x-auto">
          <div className="px-4 py-3 border-b border-slate-800">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Page Bridge: GSC Landing Pages vs. AI Citations ({data.pages.length})
            </h4>
          </div>
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-[10px] uppercase text-slate-400">
                <th className="py-2.5 px-4">Landing Page &amp; Top Query</th>
                <th className="py-2.5 px-2 text-right">Clicks</th>
                <th className="py-2.5 px-2 text-right">Impr.</th>
                <th className="py-2.5 px-2 text-right">Wtd Pos</th>
                <th className="py-2.5 px-4 text-center">Cited By AI Surfaces</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {data.pages.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-6 text-center text-slate-500">
                    No page metrics available yet.
                  </td>
                </tr>
              ) : (
                data.pages.map((pg: any) => (
                  <tr key={pg.canonical_url} className="hover:bg-slate-800/30">
                    <td className="py-2.5 px-4 max-w-xs">
                      <div className="font-mono text-slate-200 truncate text-[11px]">
                        {pg.canonical_url}
                      </div>
                      {pg.top_query && (
                        <div className="text-[11px] text-slate-500 truncate">
                          Top query: {pg.top_query}
                        </div>
                      )}
                    </td>
                    <td className="py-2.5 px-2 text-right font-mono text-slate-200">
                      {pg.clicks.toLocaleString()}
                    </td>
                    <td className="py-2.5 px-2 text-right font-mono text-slate-400">
                      {pg.impressions.toLocaleString()}
                    </td>
                    <td className="py-2.5 px-2 text-right font-mono text-slate-300">
                      {pg.avg_position}
                    </td>
                    <td className="py-2.5 px-4 text-center">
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
                ))
              )}
            </tbody>
          </table>
        </div>

        <div className="lg:col-span-5 rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-3">
          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              OpenAI `web_search` Fan-Out &rarr; GSC Match
            </h4>
            <p className="text-[11px] text-slate-400 mt-0.5">
              Exact web search queries emitted behind the scenes matched via exact, embedding cosine, or token overlap
            </p>
          </div>

          <div className="divide-y divide-slate-800/70 max-h-96 overflow-y-auto text-xs">
            {data.fanout_matches.length === 0 ? (
              <div className="py-6 text-slate-500 text-center">
                No fan-out queries captured yet. Run an OpenAI Web Search prompt check first.
              </div>
            ) : (
              data.fanout_matches.map((fm: any, idx: number) => (
                <div key={idx} className="py-2.5 space-y-1">
                  <div className="font-mono text-indigo-300">
                    &ldquo;{fm.fanout_query}&rdquo;
                  </div>
                  <div className="text-[11px] text-slate-500 truncate">
                    From prompt: {fm.prompt_text}
                  </div>
                  {fm.matched_gsc_query ? (
                    <div className="text-[11px] text-emerald-300">
                      &rarr; Matched GSC ({fm.match_method}): &ldquo;{fm.matched_gsc_query}&rdquo; (
                      {fm.gsc_impressions.toLocaleString()} impr · Pos {fm.gsc_position})
                    </div>
                  ) : (
                    <div className="text-[11px] text-amber-300/80">
                      &rarr; Net-new keyword gap (not ranking in your GSC export yet)
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
