import { Fragment, useEffect, useMemo, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Compass,
  ExternalLink,
  FileText,
  Info,
  List,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  Wand2,
  X,
} from "lucide-react";
import { api, ApiStatus } from "../api";

function BridgeMatchRater({
  sourceText,
  sourceKind,
  matchedGscQuery,
  matchedTopPage,
  matchMethod,
  similarity,
  weaveTraceUrl,
  humanAnnotation,
  onChanged,
  onHiddenToast,
}: {
  sourceText: string;
  sourceKind: "prompt" | "fanout";
  matchedGscQuery: string;
  matchedTopPage?: string;
  matchMethod?: string;
  similarity?: number;
  weaveTraceUrl?: string;
  humanAnnotation?: any;
  onChanged: () => void;
  onHiddenToast?: (info: { annotationId: number; sourceText: string; query: string }) => void;
}) {
  const [localVerdict, setLocalVerdict] = useState<string | undefined>(
    humanAnnotation?.bridge_verdict
  );
  const [localAnnId, setLocalAnnId] = useState<number | undefined>(humanAnnotation?.id);
  const [localTraceUrl, setLocalTraceUrl] = useState<string>(weaveTraceUrl || "");
  const [flash, setFlash] = useState<string | null>(null);

  useEffect(() => {
    setLocalVerdict(humanAnnotation?.bridge_verdict);
    setLocalAnnId(humanAnnotation?.id);
  }, [humanAnnotation?.id, humanAnnotation?.bridge_verdict]);

  useEffect(() => {
    if (weaveTraceUrl) setLocalTraceUrl(weaveTraceUrl);
  }, [weaveTraceUrl]);

  const rateMut = useMutation({
    mutationFn: (v: "same_intent" | "related_but_broad" | "wrong_intent") => {
      setLocalVerdict(v);
      setFlash(v === "wrong_intent" ? "Hiding & syncing..." : "Syncing...");
      return api.submitWeaveFeedback({
        target_type: "bridge_match",
        source_text: sourceText,
        source_kind: sourceKind,
        matched_gsc_query: matchedGscQuery,
        matched_top_page: matchedTopPage || "",
        match_method: matchMethod || "",
        similarity: similarity ?? null,
        bridge_verdict: v,
      });
    },
    onSuccess: (res, v) => {
      if (res?.id) setLocalAnnId(res.id);
      if (res?.weave_trace_url) setLocalTraceUrl(res.weave_trace_url);
      if (v === "wrong_intent" && res?.id && onHiddenToast) {
        onHiddenToast({
          annotationId: res.id,
          sourceText,
          query: matchedGscQuery,
        });
      }
      setFlash("Synced to Weave");
      setTimeout(() => setFlash(null), 2200);
      onChanged();
    },
    onError: () => {
      setLocalVerdict(humanAnnotation?.bridge_verdict);
      setFlash("Failed — retry");
      setTimeout(() => setFlash(null), 2500);
    },
  });

  const undoMut = useMutation({
    mutationFn: () => {
      const idToUndo = localAnnId ?? humanAnnotation?.id;
      setLocalVerdict(undefined);
      setLocalAnnId(undefined);
      setFlash("Reverting...");
      return api.undoWeaveFeedback(idToUndo);
    },
    onSuccess: () => {
      setFlash("Reverted");
      setTimeout(() => setFlash(null), 1800);
      onChanged();
    },
  });

  return (
    <div className="flex flex-wrap items-center gap-1 pt-0.5 text-[10px]">
      <span className="text-slate-500 mr-0.5">Weave Grade:</span>
      {(
        [
          ["same_intent", "Same Intent", "emerald"],
          ["related_but_broad", "Broad", "sky"],
          ["wrong_intent", "Wrong Intent (Hide)", "rose"],
        ] as const
      ).map(([val, label, color]) => {
        const active = localVerdict === val;
        const activeCls =
          color === "emerald"
            ? "bg-emerald-500/25 border-emerald-500/50 text-emerald-200 font-semibold"
            : color === "sky"
            ? "bg-sky-500/25 border-sky-500/50 text-sky-200 font-semibold"
            : "bg-rose-500/25 border-rose-500/50 text-rose-200 font-semibold";
        return (
          <button
            key={val}
            type="button"
            disabled={rateMut.isPending}
            onClick={(e) => {
              e.stopPropagation();
              rateMut.mutate(val);
            }}
            className={`px-1.5 py-0.5 rounded border transition-colors cursor-pointer ${
              active
                ? activeCls
                : "border-slate-700/80 bg-slate-950/80 hover:bg-slate-800 hover:text-slate-200 text-slate-400"
            }`}
          >
            {active ? `✓ ${label}` : label}
          </button>
        );
      })}
      {(localAnnId || humanAnnotation) && (
        <button
          type="button"
          disabled={undoMut.isPending}
          onClick={(e) => {
            e.stopPropagation();
            undoMut.mutate();
          }}
          title="Undo grade & purge from Weave"
          className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-slate-800 hover:bg-rose-950 text-slate-300 hover:text-rose-200 cursor-pointer"
        >
          <RotateCcw className="w-2.5 h-2.5" /> Undo
        </button>
      )}
      {flash && (
        <span className="inline-flex items-center gap-1 text-emerald-300 ml-0.5">
          {rateMut.isPending || undoMut.isPending ? (
            <Loader2 className="w-2.5 h-2.5 animate-spin text-amber-300" />
          ) : (
            <CheckCircle2 className="w-2.5 h-2.5" />
          )}
          {flash}
        </span>
      )}
      {localTraceUrl && (
        <a
          href={localTraceUrl}
          target="_blank"
          rel="noreferrer"
          onClick={(e) => e.stopPropagation()}
          className="inline-flex items-center gap-0.5 text-amber-300 hover:underline ml-1"
        >
          Weave <ExternalLink className="w-2.5 h-2.5" />
        </a>
      )}
    </div>
  );
}

type ViewMode = "pages" | "queries" | "unmapped";
type PageSort = "impressions" | "prompts" | "gaps" | "ctr_drop";
type PageSection = "all" | "prompts" | "fanouts" | "queries";

function formatUrlParts(url: string): { host: string; path: string } {
  try {
    const u = new URL(url);
    return {
      host: u.hostname,
      path: u.pathname === "/" ? "/ (Homepage)" : `${u.pathname}${u.search}`,
    };
  } catch {
    return { host: "", path: url };
  }
}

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
  const [viewMode, setViewMode] = useState<ViewMode>("pages");
  const [search, setSearch] = useState("");
  const [onlyPromptPages, setOnlyPromptPages] = useState(true);
  const [pageSort, setPageSort] = useState<PageSort>("impressions");
  const [showAllQueriesForPage, setShowAllQueriesForPage] = useState<Record<string, boolean>>({});
  const [onlyConnectedQueries, setOnlyConnectedQueries] = useState(true);
  const [expandedPage, setExpandedPage] = useState<string | null>(null);
  const [pageSection, setPageSection] = useState<PageSection>("all");
  const [expandedSubQuery, setExpandedSubQuery] = useState<string | null>(null);
  const [expandedQuery, setExpandedQuery] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [hiddenToast, setHiddenToast] = useState<{
    annotationId: number;
    sourceText: string;
    query: string;
  } | null>(null);

  const undoHiddenMut = useMutation({
    mutationFn: (annotationId: number) => api.undoWeaveFeedback(annotationId),
    onSuccess: () => {
      setHiddenToast(null);
      qc.invalidateQueries({ queryKey: ["bridge"] });
      qc.invalidateQueries({ queryKey: ["prompts"] });
      qc.invalidateQueries({ queryKey: ["status"] });
      qc.invalidateQueries({ queryKey: ["weave-state"] });
    },
  });

  // The filter runs on the server. Wait for a pause in typing before asking, and keep the
  // previous result on screen meanwhile so the search box is not unmounted mid-word.
  const [debouncedSearch, setDebouncedSearch] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  const { data, isLoading, isPlaceholderData } = useQuery({
    queryKey: ["bridge", debouncedSearch, onlyConnectedQueries],
    queryFn: () => api.getBridge(debouncedSearch || undefined, onlyConnectedQueries),
    placeholderData: keepPreviousData,
  });
  const isSearching = isPlaceholderData || search.trim() !== debouncedSearch;

  const enrichMut = useMutation({
    mutationFn: (query: string) => api.enrichKeyword(query),
    onSuccess: (res) => {
      if (viewMode === "queries") setExpandedQuery(res.query);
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

  const sortedPages = useMemo(() => {
    if (!data) return [];
    const base = onlyPromptPages ? data.prompt_related_pages || [] : data.pages || [];
    const cloned = [...base];

    if (pageSort === "gaps") {
      return cloned
        .filter((p: any) => p.related_prompt_count > 0 && (p.cited_in_surfaces?.length || 0) === 0)
        .sort((a: any, b: any) => b.impressions - a.impressions);
    }
    if (pageSort === "prompts") {
      return cloned.sort(
        (a: any, b: any) =>
          b.related_prompt_count - a.related_prompt_count || b.impressions - a.impressions
      );
    }
    if (pageSort === "ctr_drop") {
      return cloned.sort((a: any, b: any) => {
        const da = typeof a.ctr_delta_pct === "number" ? a.ctr_delta_pct : 9999;
        const db = typeof b.ctr_delta_pct === "number" ? b.ctr_delta_pct : 9999;
        return da - db || b.impressions - a.impressions;
      });
    }
    return cloned.sort((a: any, b: any) => b.impressions - a.impressions);
  }, [data, onlyPromptPages, pageSort]);

  if (isLoading || !data) {
    return <div className="p-8 text-xs text-slate-400">Loading Search Console &amp; SERP Keyword Bridge...</div>;
  }

  return (
    <div className="space-y-5">
      {/* Top Action & Grouping Mode Bar */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-white">
              Search Console Pages &amp; Queries &harr; Monitored Prompts &amp; AI Fan-Outs
            </h3>
            <p className="text-xs text-slate-400 mt-0.5">
              Grouped by landing page first so every URL aggregates its Search Console query cluster, tracked buyer prompts, and AI `web_search` fan-outs in one place.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              {isSearching ? (
                <Loader2 className="w-3.5 h-3.5 text-indigo-400 absolute left-2.5 top-2 animate-spin" />
              ) : (
                <Search className="w-3.5 h-3.5 text-slate-500 absolute left-2.5 top-2" />
              )}
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Filter by page URL, query, or prompt..."
                className="pl-8 pr-3 py-1.5 text-xs rounded-lg bg-slate-950 border border-slate-800 text-slate-200 w-60"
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

        {/* Primary Grouping Mode Switcher */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-800/80">
          <div className="inline-flex flex-wrap rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-xs">
            <button
              onClick={() => setViewMode("pages")}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md transition-colors ${
                viewMode === "pages"
                  ? "bg-indigo-600 text-white font-medium"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <FileText className="w-3.5 h-3.5" />
              Group by Landing Page ({data.prompt_related_page_count.toLocaleString()} AI-Connected)
            </button>
            <button
              onClick={() => setViewMode("queries")}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md transition-colors ${
                viewMode === "queries"
                  ? "bg-indigo-600 text-white font-medium"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <List className="w-3.5 h-3.5" />
              Flat Query View ({data.connected_query_count.toLocaleString()} / {data.total_queries.toLocaleString()})
            </button>
            {(data.unmapped_prompt_count ?? 0) > 0 && (
              <button
                onClick={() => setViewMode("unmapped")}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md transition-colors ${
                  viewMode === "unmapped"
                    ? "bg-amber-600 text-white font-medium"
                    : "text-amber-300/90 hover:text-amber-200"
                }`}
              >
                <Sparkles className="w-3.5 h-3.5" />
                Unmapped Prompts ({data.unmapped_prompt_count})
              </button>
            )}
          </div>

          {viewMode === "pages" && (
            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5">
                <button
                  onClick={() => setOnlyPromptPages(true)}
                  className={`px-2.5 py-1 rounded-md ${
                    onlyPromptPages ? "bg-slate-800 text-white font-medium" : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  Prompt-Connected ({data.prompt_related_page_count})
                </button>
                <button
                  onClick={() => setOnlyPromptPages(false)}
                  className={`px-2.5 py-1 rounded-md ${
                    !onlyPromptPages ? "bg-slate-800 text-white font-medium" : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  All GSC Pages ({data.total_pages})
                </button>
              </div>

              <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5">
                {(
                  [
                    ["impressions", "Most Impr."],
                    ["prompts", "Most Prompts"],
                    ["gaps", "Citation Gaps (0 Citations)"],
                    ["ctr_drop", "Biggest CTR Drop"],
                  ] as const
                ).map(([id, label]) => (
                  <button
                    key={id}
                    onClick={() => setPageSort(id)}
                    className={`px-2.5 py-1 rounded-md ${
                      pageSort === id
                        ? "bg-indigo-500/25 text-indigo-200 font-medium"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {viewMode === "queries" && (
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-[11px]">
              <button
                onClick={() => setOnlyConnectedQueries(true)}
                className={`px-2.5 py-1 rounded-md ${
                  onlyConnectedQueries
                    ? "bg-indigo-500/25 text-indigo-200 font-medium"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                Prompt / Fan-Out Connected ({data.connected_query_count.toLocaleString()})
              </button>
              <button
                onClick={() => setOnlyConnectedQueries(false)}
                className={`px-2.5 py-1 rounded-md ${
                  !onlyConnectedQueries
                    ? "bg-slate-800 text-white font-medium"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                All GSC Queries ({data.total_queries.toLocaleString()})
              </button>
            </div>
          )}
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

      {hiddenToast && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-950/30 px-4 py-2.5 text-xs text-amber-200 flex flex-wrap items-center justify-between gap-2">
          <span>
            Hidden wrong-intent match: <strong className="text-white">&ldquo;{hiddenToast.sourceText}&rdquo;</strong>{" "}
            &rarr; <strong className="text-white">&ldquo;{hiddenToast.query}&rdquo;</strong> (logged to W&amp;B Weave)
          </span>
          <div className="inline-flex items-center gap-2">
            <button
              disabled={undoHiddenMut.isPending}
              onClick={() => undoHiddenMut.mutate(hiddenToast.annotationId)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-amber-500/25 hover:bg-amber-500/40 border border-amber-500/40 text-amber-100 font-medium cursor-pointer"
            >
              <RotateCcw className="w-3 h-3" /> Undo Hide
            </button>
            <button
              onClick={() => setHiddenToast(null)}
              className="p-1 text-slate-400 hover:text-white cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* ===================================================================== */}
      {/* VIEW 1 (DEFAULT): GROUPED BY LANDING PAGE                             */}
      {/* ===================================================================== */}
      {viewMode === "pages" && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 overflow-x-auto">
          <div className="px-4 py-3 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Landing Pages &harr; Search Console Queries, Monitored Prompts &amp; Fan-Outs ({sortedPages.length})
            </h4>
            <span className="text-[11px] text-slate-400">
              Click any page row to see all its ranking GSC queries, connected buyer prompts, and AI fan-out sub-queries
            </span>
          </div>

          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                <th className="py-2.5 px-4">Landing Page &amp; Connected GSC Query Cluster</th>
                <th className="py-2.5 px-2 text-right">Clicks</th>
                <th className="py-2.5 px-2 text-right">Impr.</th>
                <th className="py-2.5 px-2 text-right">CTR (Δ)</th>
                <th className="py-2.5 px-2 text-right">Wtd Pos</th>
                <th className="py-2.5 px-3 text-center">Prompts &amp; Fan-Outs</th>
                <th className="py-2.5 px-4 text-center">AI Surface Citations</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {sortedPages.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-8 text-center text-slate-500">
                    {pageSort === "gaps"
                      ? "No uncited prompt-connected pages match your current filter."
                      : "No GSC landing pages match your current filter."}
                  </td>
                </tr>
              ) : (
                sortedPages.map((pg: any) => {
                  const isExpanded = expandedPage === pg.canonical_url;
                  const { host, path } = formatUrlParts(pg.canonical_url);
                  const relQueries: any[] = pg.related_gsc_queries || [];
                  const previewQueries =
                    relQueries.length > 0 ? relQueries : pg.top_gsc_queries || [];
                  const showAllQs = !!showAllQueriesForPage[pg.canonical_url];
                  const pageQueryRows: any[] = showAllQs
                    ? pg.page_queries || previewQueries
                    : relQueries.length > 0
                    ? relQueries
                    : pg.page_queries || previewQueries;
                  const pageFanouts: any[] = pg.fanout_details || [];

                  return (
                    <Fragment key={pg.canonical_url}>
                      <tr
                        onClick={() => {
                          if (isExpanded) {
                            setExpandedPage(null);
                          } else {
                            setExpandedPage(pg.canonical_url);
                            setPageSection("all");
                          }
                        }}
                        className="hover:bg-slate-800/40 cursor-pointer"
                      >
                        <td className="py-3.5 px-4 max-w-xl">
                          <div className="flex items-center gap-1.5">
                            {isExpanded ? (
                              <ChevronDown className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
                            ) : (
                              <ChevronRight className="w-3.5 h-3.5 text-slate-500 shrink-0" />
                            )}
                            <div className="min-w-0 truncate">
                              <span className="font-semibold text-slate-100 font-mono text-xs">
                                {path}
                              </span>
                              {host && (
                                <span className="ml-2 text-[11px] text-slate-500 font-mono">
                                  {host}
                                </span>
                              )}
                            </div>
                          </div>

                          {previewQueries.length > 0 && (
                            <div className="flex flex-wrap gap-1 mt-1.5 pl-5">
                              {previewQueries.slice(0, 4).map((rq: any) => (
                                <span
                                  key={rq.query}
                                  className={`px-2 py-0.5 rounded border text-[10px] ${
                                    rq.is_ai_connected
                                      ? "bg-indigo-950/40 border-indigo-500/30 text-indigo-200"
                                      : "bg-slate-950 border-slate-800 text-slate-400"
                                  }`}
                                >
                                  {rq.query}{" "}
                                  <span className="text-slate-500 font-mono">
                                    ({rq.impressions.toLocaleString()})
                                  </span>
                                </span>
                              ))}
                              {(pg.total_query_count || previewQueries.length) > 4 && (
                                <span className="text-[10px] text-slate-500 self-center">
                                  +{(pg.total_query_count || previewQueries.length) - 4} GSC queries
                                </span>
                              )}
                            </div>
                          )}
                        </td>

                        <td className="py-3.5 px-2 text-right font-mono text-slate-200">
                          {pg.clicks.toLocaleString()}
                        </td>
                        <td className="py-3.5 px-2 text-right font-mono text-slate-300">
                          {pg.impressions.toLocaleString()}
                        </td>
                        <td className="py-3.5 px-2 text-right font-mono">
                          <span className="text-slate-200">{(pg.ctr * 100).toFixed(1)}%</span>
                          {typeof pg.ctr_delta_pct === "number" && (
                            <span
                              className={`ml-1.5 px-1.5 py-0.5 rounded text-[10px] ${
                                pg.ctr_delta_pct <= -20
                                  ? "bg-rose-500/20 text-rose-300"
                                  : pg.ctr_delta_pct > 5
                                  ? "bg-emerald-500/15 text-emerald-300"
                                  : "bg-slate-800 text-slate-400"
                              }`}
                            >
                              {pg.ctr_delta_pct > 0 ? `+${pg.ctr_delta_pct}%` : `${pg.ctr_delta_pct}%`}
                            </span>
                          )}
                        </td>
                        <td className="py-3.5 px-2 text-right font-mono text-slate-300">
                          {pg.avg_position}
                        </td>

                        <td className="py-3.5 px-3 text-center">
                          <div className="inline-flex flex-wrap justify-center gap-1">
                            {pg.related_prompt_count > 0 && (
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setExpandedPage(pg.canonical_url);
                                  setPageSection("prompts");
                                }}
                                title="Click to view all monitored prompts tied to this page"
                                className="px-2 py-0.5 rounded text-[10px] bg-emerald-500/15 hover:bg-emerald-500/30 text-emerald-300 border border-emerald-500/30 transition-colors"
                              >
                                {pg.related_prompt_count} prompt(s)
                              </button>
                            )}
                            {pg.fanout_hit_count > 0 && (
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setExpandedPage(pg.canonical_url);
                                  setPageSection("fanouts");
                                }}
                                title="Click to view all observed AI fan-out sub-queries hitting this page"
                                className="px-2 py-0.5 rounded text-[10px] bg-indigo-500/20 hover:bg-indigo-500/35 text-indigo-300 border border-indigo-500/30 transition-colors"
                              >
                                {pg.fanout_hit_count}x Fan-Out
                              </button>
                            )}
                            {pg.related_prompt_count === 0 && pg.fanout_hit_count === 0 && (
                              <span className="text-[11px] text-slate-600">—</span>
                            )}
                          </div>
                          {pg.connected_query_count > 0 && (
                            <div className="text-[10px] text-slate-500 mt-0.5">
                              via {pg.connected_query_count} of {pg.total_query_count} GSC queries
                            </div>
                          )}
                        </td>

                        <td className="py-3.5 px-4 text-center">
                          {pg.cited_in_surfaces.length > 0 ? (
                            <div className="inline-flex flex-wrap justify-center gap-1">
                              {pg.cited_in_surfaces.map((s: string) => (
                                <span
                                  key={s}
                                  className="px-2 py-0.5 rounded text-[10px] bg-emerald-500/20 text-emerald-300 border border-emerald-500/30"
                                >
                                  {s}
                                </span>
                              ))}
                            </div>
                          ) : pg.related_prompt_count > 0 ? (
                            <span className="px-2 py-0.5 rounded text-[10px] bg-amber-500/15 text-amber-300 border border-amber-500/30">
                              0 AI Citations (Gap)
                            </span>
                          ) : (
                            <span className="px-2 py-0.5 rounded text-[10px] bg-slate-800 text-slate-500">
                              0 Citations
                            </span>
                          )}
                        </td>
                      </tr>

                      {isExpanded && (
                        <tr className="bg-slate-950/85">
                          <td colSpan={7} className="px-6 py-5 space-y-4">
                            {/* Drawer Section Switcher so Prompts & Fan-Outs are always 1 click away */}
                            <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-800/80">
                              <div className="inline-flex flex-wrap rounded-lg border border-slate-800 bg-slate-900 p-0.5 text-[11px]">
                                {(
                                  [
                                    ["all", "All Page Signals"],
                                    ["prompts", `Monitored Prompts (${(pg.related_prompts || []).length})`],
                                    ["fanouts", `Observed AI Fan-Outs (${pageFanouts.length})`],
                                    ["queries", `GSC Queries (${pageQueryRows.length})`],
                                  ] as const
                                ).map(([secId, secLabel]) => (
                                  <button
                                    key={secId}
                                    onClick={() => setPageSection(secId)}
                                    className={`px-2.5 py-1 rounded-md transition-colors ${
                                      pageSection === secId
                                        ? "bg-indigo-600 text-white font-medium"
                                        : "text-slate-400 hover:text-slate-200"
                                    }`}
                                  >
                                    {secLabel}
                                  </button>
                                ))}
                              </div>
                              <span className="text-[11px] text-slate-400">
                                Tip: Click any query row or <strong className="text-indigo-300">fan-out / prompt</strong> pill below to inspect that query&rsquo;s exact matches
                              </span>
                            </div>

                            {/* Subtable 1: Search Console Queries Ranking on This Page */}
                            {(pageSection === "all" || pageSection === "queries") && (
                              <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3.5 space-y-2.5">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <div className="font-semibold text-sky-300 text-xs">
                                    Search Console Queries Ranking on <span className="font-mono text-white">{path}</span>
                                  </div>
                                  {relQueries.length > 0 && (pg.page_queries?.length || 0) > relQueries.length && (
                                    <button
                                      onClick={() =>
                                        setShowAllQueriesForPage((prev) => ({
                                          ...prev,
                                          [pg.canonical_url]: !showAllQs,
                                        }))
                                      }
                                      className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-[11px] text-slate-200"
                                    >
                                      {showAllQs
                                        ? `Show AI-Connected Queries Only (${relQueries.length})`
                                        : `Show Top ${pg.page_queries.length} Queries on Page (incl. non-AI)`}
                                    </button>
                                  )}
                                </div>

                                <div
                                  className={`overflow-x-auto ${
                                    pageSection === "all" ? "max-h-72 overflow-y-auto pr-1" : ""
                                  }`}
                                >
                                  <table className="w-full text-left border-collapse text-[11px]">
                                    <thead className="sticky top-0 bg-slate-900 z-10">
                                      <tr className="border-b border-slate-800 text-[10px] uppercase text-slate-400">
                                        <th
                                          className="py-1.5 pr-3 cursor-help underline decoration-dotted decoration-slate-600 underline-offset-4"
                                          title="Exact Google Search Console query where this specific URL earned impressions. Click any connected row to inspect its prompts & fan-outs."
                                        >
                                          GSC Search Query
                                        </th>
                                        <th
                                          className="py-1.5 px-2 text-right cursor-help underline decoration-dotted decoration-slate-600 underline-offset-4"
                                          title="Organic clicks earned specifically by THIS landing page for this query."
                                        >
                                          Page Clicks
                                        </th>
                                        <th
                                          className="py-1.5 px-2 text-right cursor-help underline decoration-dotted decoration-slate-600 underline-offset-4"
                                          title="Organic impressions earned specifically by THIS landing page for this query."
                                        >
                                          Page Impr.
                                        </th>
                                        <th
                                          className="py-1.5 px-2 text-right cursor-help underline decoration-dotted decoration-slate-600 underline-offset-4"
                                          title="Sitewide period-over-period organic CTR % change for this query (2nd half of synced date range vs. 1st half)."
                                        >
                                          Site CTR Δ
                                        </th>
                                        <th
                                          className="py-1.5 px-2 text-right cursor-help underline decoration-dotted decoration-slate-600 underline-offset-4"
                                          title="Impression-weighted average Google organic ranking position for THIS landing page on this query."
                                        >
                                          Page Pos
                                        </th>
                                        <th
                                          className="py-1.5 px-2 text-center cursor-help underline decoration-dotted decoration-slate-600 underline-offset-4"
                                          title="Live Google SERP AI Overview status (whether Google renders an AI Overview on this query and whether your domain is cited or omitted)."
                                        >
                                          SERP AIO
                                        </th>
                                        <th
                                          className="py-1.5 px-2 text-center cursor-help underline decoration-dotted decoration-slate-600 underline-offset-4"
                                          title="Tracked prompts and observed AI web_search fan-out sub-queries matched to this GSC query. Click any badge to expand!"
                                        >
                                          Bridge Hits (Click)
                                        </th>
                                        <th
                                          className="py-1.5 pl-2 text-right cursor-help underline decoration-dotted decoration-slate-600 underline-offset-4"
                                          title="Signals = fetch live SerpApi AIO/PAA/Autocomplete for this query. + Synth = generate 3 new tracked prompts from this query."
                                        >
                                          Actions
                                        </th>
                                      </tr>
                                    </thead>
                                    <tbody className="divide-y divide-slate-800/60">
                                      {pageQueryRows.map((rq: any) => {
                                        const subKey = `${pg.canonical_url}::${rq.query}`;
                                        const canExpandSub =
                                          (rq.prompt_count || 0) > 0 || (rq.fanout_count || 0) > 0;
                                        const isSubExpanded = expandedSubQuery === subKey;
                                        const qPrompts: any[] = rq.mapped_prompts || [];
                                        const qFanouts: any[] = rq.fanout_details || [];

                                        return (
                                          <Fragment key={rq.query}>
                                            <tr
                                              onClick={() => {
                                                if (canExpandSub) {
                                                  setExpandedSubQuery(isSubExpanded ? null : subKey);
                                                }
                                              }}
                                              className={`hover:bg-slate-800/40 ${
                                                canExpandSub ? "cursor-pointer" : ""
                                              }`}
                                            >
                                              <td className="py-2 pr-3 font-medium text-slate-100">
                                                <div className="flex items-center gap-1">
                                                  {canExpandSub ? (
                                                    isSubExpanded ? (
                                                      <ChevronDown className="w-3 h-3 text-indigo-400 shrink-0" />
                                                    ) : (
                                                      <ChevronRight className="w-3 h-3 text-slate-500 shrink-0" />
                                                    )
                                                  ) : (
                                                    <span className="w-3 inline-block shrink-0" />
                                                  )}
                                                  <span>{rq.query}</span>
                                                </div>
                                              </td>
                                              <td className="py-2 px-2 text-right font-mono text-slate-200">
                                                {rq.clicks.toLocaleString()}
                                              </td>
                                              <td className="py-2 px-2 text-right font-mono text-slate-300">
                                                {rq.impressions.toLocaleString()}
                                              </td>
                                              <td className="py-2 px-2 text-right font-mono">
                                                {typeof rq.site_ctr_delta_pct === "number" ? (
                                                  <span
                                                    className={`px-1.5 py-0.5 rounded text-[10px] ${
                                                      rq.site_ctr_delta_pct <= -20
                                                        ? "bg-rose-500/20 text-rose-300"
                                                        : rq.site_ctr_delta_pct > 5
                                                        ? "bg-emerald-500/15 text-emerald-300"
                                                        : "bg-slate-800 text-slate-400"
                                                    }`}
                                                  >
                                                    {rq.site_ctr_delta_pct > 0
                                                      ? `+${rq.site_ctr_delta_pct}%`
                                                      : `${rq.site_ctr_delta_pct}%`}
                                                  </span>
                                                ) : (
                                                  <span className="text-slate-600">—</span>
                                                )}
                                              </td>
                                              <td className="py-2 px-2 text-right font-mono text-slate-300">
                                                {rq.avg_position}
                                              </td>
                                              <td className="py-2 px-2 text-center">
                                                {rq.has_ai_overview !== null && rq.has_ai_overview !== undefined ? (
                                                  <span
                                                    className={`px-1.5 py-0.5 rounded text-[10px] ${
                                                      rq.has_ai_overview
                                                        ? rq.aio_brand_cited
                                                          ? "bg-emerald-500/20 text-emerald-300"
                                                          : "bg-amber-500/20 text-amber-300"
                                                        : "bg-slate-800 text-slate-400"
                                                    }`}
                                                  >
                                                    {rq.has_ai_overview
                                                      ? rq.aio_brand_cited
                                                        ? "AIO Cited"
                                                        : "AIO (Omitted)"
                                                      : "No AIO"}
                                                  </span>
                                                ) : (
                                                  <span className="text-slate-600">Not enriched</span>
                                                )}
                                              </td>
                                              <td className="py-2 px-2 text-center">
                                                <div className="inline-flex gap-1">
                                                  {rq.prompt_count > 0 && (
                                                    <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 hover:bg-emerald-500/30 border border-emerald-500/30 text-emerald-300 text-[10px]">
                                                      {rq.prompt_count} prompt(s)
                                                    </span>
                                                  )}
                                                  {rq.fanout_count > 0 && (
                                                    <span className="px-1.5 py-0.5 rounded bg-indigo-500/20 hover:bg-indigo-500/35 border border-indigo-500/30 text-indigo-300 text-[10px]">
                                                      {rq.fanout_count}x fan-out
                                                    </span>
                                                  )}
                                                </div>
                                              </td>
                                              <td
                                                className="py-2 pl-2 text-right"
                                                onClick={(e) => e.stopPropagation()}
                                              >
                                                <div className="inline-flex items-center gap-1">
                                                  <button
                                                    disabled={enrichMut.isPending}
                                                    onClick={() => enrichMut.mutate(rq.query)}
                                                    title="Fetch live Google SERP AIO, Organic Top-10, PAA & Autocomplete signals"
                                                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-sky-300 text-[10px]"
                                                  >
                                                    <Compass className="w-2.5 h-2.5" /> Signals
                                                  </button>
                                                  <button
                                                    disabled={synthMut.isPending}
                                                    onClick={() => synthMut.mutate(rq.query)}
                                                    title="Synthesize 3 new buyer prompts from this Search Console query"
                                                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-indigo-300 text-[10px]"
                                                  >
                                                    <Plus className="w-2.5 h-2.5" /> Synth
                                                  </button>
                                                </div>
                                              </td>
                                            </tr>

                                            {isSubExpanded && (
                                              <tr className="bg-slate-950/90">
                                                <td colSpan={8} className="px-4 py-3">
                                                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 text-[11px]">
                                                    <div className="rounded border border-slate-800 bg-slate-900/70 p-2.5 space-y-1.5">
                                                      <div className="font-semibold text-emerald-300">
                                                        Prompts Matched to &ldquo;{rq.query}&rdquo; ({qPrompts.length})
                                                      </div>
                                                      {qPrompts.length === 0 ? (
                                                        <p className="text-slate-500">
                                                          No prompt maps directly as its primary keyword (connected via AI fan-out on the right).
                                                        </p>
                                                      ) : (
                                                        qPrompts.map((mp: any) => (
                                                          <div key={mp.prompt_id} className="py-1 space-y-1 border-b border-slate-800/60 last:border-0">
                                                            <div className="flex items-start justify-between gap-2">
                                                              <span className="text-slate-100 font-medium">
                                                                {mp.prompt_text}
                                                              </span>
                                                              <button
                                                                onClick={() => onInspectPrompt(mp.prompt_id)}
                                                                className="text-indigo-300 hover:underline shrink-0"
                                                              >
                                                                Inspect ↗
                                                              </button>
                                                            </div>
                                                            <SurfaceMiniBadges surfaces={mp.surfaces} />
                                                            <BridgeMatchRater
                                                              sourceText={mp.source_text || mp.seed_query || mp.prompt_text}
                                                              sourceKind="prompt"
                                                              matchedGscQuery={rq.query}
                                                              matchedTopPage={pg.canonical_url}
                                                              matchMethod={mp.match_method}
                                                              similarity={mp.similarity}
                                                              weaveTraceUrl={mp.weave_trace_url}
                                                              humanAnnotation={mp.human_annotation}
                                                              onChanged={() => {
                                                                qc.invalidateQueries({ queryKey: ["bridge"] });
                                                                qc.invalidateQueries({ queryKey: ["prompts"] });
                                                                qc.invalidateQueries({ queryKey: ["status"] });
                                                                qc.invalidateQueries({ queryKey: ["weave-state"] });
                                                              }}
                                                              onHiddenToast={setHiddenToast}
                                                            />
                                                          </div>
                                                        ))
                                                      )}
                                                    </div>

                                                    <div className="rounded border border-slate-800 bg-slate-900/70 p-2.5 space-y-1.5">
                                                      <div className="font-semibold text-indigo-300">
                                                        AI `web_search` Fan-Outs Matched to &ldquo;{rq.query}&rdquo; ({qFanouts.length})
                                                      </div>
                                                      {qFanouts.length === 0 ? (
                                                        <p className="text-slate-500">No fan-out sub-queries matched this query.</p>
                                                      ) : (
                                                        <div className="max-h-48 overflow-y-auto space-y-1.5 pr-1">
                                                          {qFanouts.map((fd: any) => (
                                                            <div key={`${fd.prompt_id}:${fd.fanout_query}`} className="py-1 border-b border-slate-800/60 last:border-0 space-y-0.5">
                                                              <div className="flex items-center justify-between gap-2">
                                                                <span className="font-mono text-indigo-200">
                                                                  &ldquo;{fd.fanout_query}&rdquo;
                                                                </span>
                                                                <span className="text-[10px] font-mono text-slate-500 shrink-0">
                                                                  {fd.match_method} ({fd.similarity})
                                                                </span>
                                                              </div>
                                                              <div className="flex items-center justify-between gap-2 text-slate-400">
                                                                <span className="truncate">From prompt: {fd.prompt_text}</span>
                                                                <button
                                                                  onClick={() => onInspectPrompt(fd.prompt_id)}
                                                                  className="text-indigo-300 hover:underline shrink-0"
                                                                >
                                                                  View Run ↗
                                                                </button>
                                                              </div>
                                                              <BridgeMatchRater
                                                                sourceText={fd.fanout_query}
                                                                sourceKind="fanout"
                                                                matchedGscQuery={rq.query}
                                                                matchedTopPage={pg.canonical_url}
                                                                matchMethod={fd.match_method}
                                                                similarity={fd.similarity}
                                                                weaveTraceUrl={fd.weave_trace_url}
                                                                humanAnnotation={fd.human_annotation}
                                                                onChanged={() => {
                                                                  qc.invalidateQueries({ queryKey: ["bridge"] });
                                                                  qc.invalidateQueries({ queryKey: ["status"] });
                                                                  qc.invalidateQueries({ queryKey: ["weave-state"] });
                                                                }}
                                                                onHiddenToast={setHiddenToast}
                                                              />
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
                                      })}
                                    </tbody>
                                  </table>
                                </div>
                              </div>
                            )}

                            {/* Side-by-Side: Monitored Prompts + Observed AI Fan-Out Queries for This Page */}
                            {(pageSection === "all" || pageSection === "prompts" || pageSection === "fanouts") && (
                              <div
                                className={`grid grid-cols-1 ${
                                  pageSection === "all" ? "lg:grid-cols-2" : ""
                                } gap-4 text-xs`}
                              >
                                {(pageSection === "all" || pageSection === "prompts") && (
                                  <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3.5 space-y-2">
                                    <div className="font-semibold text-emerald-300 flex items-center justify-between">
                                      <span>
                                        Monitored Prompts Tied to This Page ({(pg.related_prompts || []).length})
                                      </span>
                                      <span className="text-[10px] font-normal text-slate-400">
                                        Cited &amp; direct matches shown first
                                      </span>
                                    </div>

                                    {!pg.related_prompts?.length ? (
                                      <p className="text-slate-500 text-[11px]">
                                        No monitored prompts connect to this URL yet. Click <strong>+ Synth</strong> on any query above to generate buyer prompts for this page.
                                      </p>
                                    ) : (
                                      <div className="divide-y divide-slate-800/80 max-h-80 overflow-y-auto pr-1">
                                        {pg.related_prompts.map((rp: any) => (
                                          <div key={rp.prompt_id} className="py-2.5 first:pt-0 last:pb-0 space-y-1.5">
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
                                                  className={`px-1.5 py-0.5 rounded font-mono text-[10px] ${
                                                    v.startsWith("cited:")
                                                      ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/30"
                                                      : v === "gsc_query"
                                                      ? "bg-sky-500/15 text-sky-300"
                                                      : "bg-slate-800 text-slate-300"
                                                  }`}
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
                                )}

                                {(pageSection === "all" || pageSection === "fanouts") && (
                                  <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3.5 space-y-2">
                                    <div className="font-semibold text-indigo-300 flex items-center justify-between">
                                      <span>
                                        Observed AI `web_search` Fan-Outs Hitting This Page ({pageFanouts.length})
                                      </span>
                                      <span className="text-[10px] font-normal text-slate-400">
                                        AI sub-queries matching this page&rsquo;s GSC keywords
                                      </span>
                                    </div>

                                    {pageFanouts.length === 0 ? (
                                      <p className="text-slate-500 text-[11px]">
                                        No observed OpenAI `web_search` fan-out sub-queries matched this page&rsquo;s keywords yet.
                                      </p>
                                    ) : (
                                      <div className="divide-y divide-slate-800/80 max-h-80 overflow-y-auto pr-1">
                                        {pageFanouts.map((fd: any) => (
                                          <div key={`${fd.prompt_id}:${fd.fanout_query}`} className="py-2.5 first:pt-0 last:pb-0 space-y-1">
                                            <div className="flex items-start justify-between gap-2">
                                              <span className="font-mono text-indigo-200 leading-snug">
                                                &ldquo;{fd.fanout_query}&rdquo;
                                              </span>
                                              <span className="px-1.5 py-0.5 rounded bg-slate-800 text-slate-400 font-mono text-[10px] shrink-0">
                                                {fd.match_method} ({fd.similarity})
                                              </span>
                                            </div>
                                            <div className="text-[10px] text-sky-300/90">
                                              Matched GSC query on this page: <span className="font-mono">&ldquo;{fd.matched_gsc_query}&rdquo;</span>
                                            </div>
                                            <div className="flex items-center justify-between gap-2 text-[11px] text-slate-400">
                                              <span className="truncate">Prompt: {fd.prompt_text}</span>
                                              <button
                                                onClick={() => onInspectPrompt(fd.prompt_id)}
                                                className="inline-flex items-center gap-0.5 text-indigo-300 hover:underline shrink-0"
                                              >
                                                View Run <ArrowUpRight className="w-3 h-3" />
                                              </button>
                                            </div>
                                            {fd.matched_gsc_query && (
                                              <BridgeMatchRater
                                                sourceText={fd.fanout_query}
                                                sourceKind="fanout"
                                                matchedGscQuery={fd.matched_gsc_query}
                                                matchedTopPage={pg.canonical_url}
                                                matchMethod={fd.match_method}
                                                similarity={fd.similarity}
                                                weaveTraceUrl={fd.weave_trace_url}
                                                humanAnnotation={fd.human_annotation}
                                                onChanged={() => {
                                                  qc.invalidateQueries({ queryKey: ["bridge"] });
                                                  qc.invalidateQueries({ queryKey: ["status"] });
                                                  qc.invalidateQueries({ queryKey: ["weave-state"] });
                                                }}
                                                onHiddenToast={setHiddenToast}
                                              />
                                            )}
                                          </div>
                                        ))}
                                      </div>
                                    )}
                                  </div>
                                )}
                              </div>
                            )}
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
      )}

      {/* ===================================================================== */}
      {/* VIEW 2: FLAT GSC QUERY VIEW                                           */}
      {/* ===================================================================== */}
      {viewMode === "queries" && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 overflow-x-auto">
          <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Flat Search Console Queries ({data.queries.length})
            </h4>
            <span className="text-[11px] text-slate-400">
              Click any query row to view mapped prompts, fan-out sub-queries, ranking URLs &amp; SERP signals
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
              {data.queries.map((q: any) => {
                const isExpanded = expandedQuery === q.query;
                const mappedPrompts: any[] = q.mapped_prompts || [];
                const fanoutDetails: any[] = q.fanout_details || [];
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
                                : "AIO (Omitted)"
                              : "No AIO"}
                          </span>
                        ) : (
                          <span className="text-[11px] text-slate-600">Not enriched</span>
                        )}
                      </td>
                      <td className="py-3 px-3 text-center">
                        <div className="inline-flex flex-wrap justify-center gap-1">
                          {mappedPrompts.length > 0 && (
                            <span className="px-2 py-0.5 rounded text-[10px] bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                              {mappedPrompts.length} prompt(s)
                            </span>
                          )}
                          {q.fanout_hit_count > 0 && (
                            <span className="px-2 py-0.5 rounded text-[10px] bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
                              {q.fanout_hit_count}x Fan-Out
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3 px-4 text-right" onClick={(e) => e.stopPropagation()}>
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            disabled={enrichMut.isPending}
                            onClick={() => enrichMut.mutate(q.query)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-sky-300 text-[11px]"
                          >
                            <Compass className="w-3 h-3" /> Signals
                          </button>
                          <button
                            disabled={synthMut.isPending}
                            onClick={() => synthMut.mutate(q.query)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-indigo-300 text-[11px]"
                          >
                            <Plus className="w-3 h-3" /> Prompts
                          </button>
                        </div>
                      </td>
                    </tr>

                    {isExpanded && (
                      <tr className="bg-slate-950/80">
                        <td colSpan={8} className="px-6 py-4">
                          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 text-xs">
                            <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3.5 space-y-2">
                              <div className="font-semibold text-emerald-300">
                                Mapped Monitored Prompts ({mappedPrompts.length})
                              </div>
                              {mappedPrompts.length === 0 ? (
                                <p className="text-slate-500 text-[11px]">No direct prompt match.</p>
                              ) : (
                                mappedPrompts.map((mp: any) => (
                                  <div key={mp.prompt_id} className="py-1.5 space-y-1">
                                    <div className="flex items-start justify-between gap-2">
                                      <span className="text-slate-100 font-medium">{mp.prompt_text}</span>
                                      <button
                                        onClick={() => onInspectPrompt(mp.prompt_id)}
                                        className="text-indigo-300 hover:underline text-[11px] shrink-0"
                                      >
                                        Inspect ↗
                                      </button>
                                    </div>
                                    <SurfaceMiniBadges surfaces={mp.surfaces} />
                                    <BridgeMatchRater
                                      sourceText={mp.source_text || mp.seed_query || mp.prompt_text}
                                      sourceKind="prompt"
                                      matchedGscQuery={q.query}
                                      matchedTopPage={q.top_page}
                                      matchMethod={mp.match_method}
                                      similarity={mp.similarity}
                                      weaveTraceUrl={mp.weave_trace_url}
                                      humanAnnotation={mp.human_annotation}
                                      onChanged={() => {
                                        qc.invalidateQueries({ queryKey: ["bridge"] });
                                        qc.invalidateQueries({ queryKey: ["prompts"] });
                                        qc.invalidateQueries({ queryKey: ["status"] });
                                        qc.invalidateQueries({ queryKey: ["weave-state"] });
                                      }}
                                      onHiddenToast={setHiddenToast}
                                    />
                                  </div>
                                ))
                              )}
                            </div>
                            <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3.5 space-y-2">
                              <div className="font-semibold text-indigo-300">
                                Observed AI Fan-Out Hits ({fanoutDetails.length})
                              </div>
                              {fanoutDetails.length === 0 ? (
                                <p className="text-slate-500 text-[11px]">No fan-out hits.</p>
                              ) : (
                                fanoutDetails.map((fd: any) => (
                                  <div key={`${fd.prompt_id}:${fd.fanout_query}`} className="py-1.5 space-y-0.5">
                                    <div className="font-mono text-indigo-200">&ldquo;{fd.fanout_query}&rdquo;</div>
                                    <div className="flex items-center justify-between text-[11px] text-slate-400">
                                      <span className="truncate">From: {fd.prompt_text}</span>
                                      <button
                                        onClick={() => onInspectPrompt(fd.prompt_id)}
                                        className="text-indigo-300 hover:underline shrink-0"
                                      >
                                        View Run ↗
                                      </button>
                                    </div>
                                    <BridgeMatchRater
                                      sourceText={fd.fanout_query}
                                      sourceKind="fanout"
                                      matchedGscQuery={q.query}
                                      matchedTopPage={q.top_page}
                                      matchMethod={fd.match_method}
                                      similarity={fd.similarity}
                                      weaveTraceUrl={fd.weave_trace_url}
                                      humanAnnotation={fd.human_annotation}
                                      onChanged={() => {
                                        qc.invalidateQueries({ queryKey: ["bridge"] });
                                        qc.invalidateQueries({ queryKey: ["status"] });
                                        qc.invalidateQueries({ queryKey: ["weave-state"] });
                                      }}
                                      onHiddenToast={setHiddenToast}
                                    />
                                  </div>
                                ))
                              )}
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* ===================================================================== */}
      {/* VIEW 3: UNMAPPED PROMPTS (CONTENT WHITESPACE)                         */}
      {/* ===================================================================== */}
      {viewMode === "unmapped" && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-3">
          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wider text-amber-300">
              Unmapped Monitored Prompts — Content Whitespace ({(data.unmapped_prompts || []).length})
            </h4>
            <p className="text-xs text-slate-400 mt-0.5">
              Tracked prompts where no Search Console page currently ranks, is cited by AI, or matches an AI `web_search` fan-out query — prime candidates for net-new landing pages or guides.
            </p>
          </div>
          <div className="divide-y divide-slate-800/70 text-xs">
            {(data.unmapped_prompts || []).map((up: any) => (
              <div key={up.prompt_id} className="py-3 flex flex-wrap items-center justify-between gap-3">
                <div className="space-y-1 max-w-3xl">
                  <div className="font-medium text-slate-100">{up.prompt_text}</div>
                  <SurfaceMiniBadges surfaces={up.surfaces} />
                </div>
                <button
                  onClick={() => onInspectPrompt(up.prompt_id)}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-indigo-600/20 hover:bg-indigo-600/35 text-indigo-300 text-xs"
                >
                  Inspect 3 Surfaces <ArrowUpRight className="w-3.5 h-3.5" />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
