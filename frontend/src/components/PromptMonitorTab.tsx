import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  ExternalLink,
  Loader2,
  MinusCircle,
  Play,
  Plus,
  Search,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { api, ApiStatus, PromptMatrixItem } from "../api";

const SURFACES = [
  { id: "ai_overview", label: "Google AI Overview", colLabel: "AI Overview", badge: "SerpApi SERP" },
  { id: "ai_mode", label: "Google AI Mode", colLabel: "AI Mode", badge: "SerpApi AI Mode" },
  {
    id: "chatgpt",
    label: "OpenAI Web Search (ChatGPT Proxy)",
    colLabel: "OpenAI Web (ChatGPT Proxy)",
    badge: "Responses API web_search",
  },
] as const;

export function PromptMonitorTab({
  status,
  onGoToBridge,
}: {
  status: ApiStatus;
  onGoToBridge: () => void;
}) {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [selectedPromptId, setSelectedPromptId] = useState<number | null>(null);

  const [newPrompt, setNewPrompt] = useState("");
  const [newIntent, setNewIntent] = useState("evaluation");
  const [newSeed, setNewSeed] = useState("");

  const [showAdhoc, setShowAdhoc] = useState(false);
  const [adhocText, setAdhocText] = useState("");
  const [adhocResult, setAdhocResult] = useState<any | null>(null);
  const [runError, setRunError] = useState<string | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ["prompts"],
    queryFn: api.getPrompts,
  });

  // Poll background scan job when running
  const { data: jobState } = useQuery({
    queryKey: ["current-job"],
    queryFn: api.getCurrentJob,
    refetchInterval: (query) =>
      query.state.data?.status === "running" ? 2000 : false,
  });

  const prevJobStatus = useRef<string | undefined>(undefined);
  useEffect(() => {
    const curr = jobState?.status;
    if (prevJobStatus.current === "running" && curr && curr !== "running") {
      if (jobState?.errors?.length) {
        setRunError(jobState.errors.slice(0, 3).join(" · "));
      }
      qc.invalidateQueries({ queryKey: ["prompts"] });
      qc.invalidateQueries({ queryKey: ["bridge"] });
      qc.invalidateQueries({ queryKey: ["opportunities"] });
      if (selectedPromptId !== null) {
        qc.invalidateQueries({ queryKey: ["prompt-detail", selectedPromptId] });
      }
    }
    prevJobStatus.current = curr;
  }, [jobState, qc, selectedPromptId]);

  const isJobRunning = jobState?.status === "running";

  const { data: detail, isLoading: detailLoading } = useQuery({
    queryKey: ["prompt-detail", selectedPromptId],
    queryFn: () => api.getPromptDetail(selectedPromptId!),
    enabled: selectedPromptId !== null,
  });

  const addMut = useMutation({
    mutationFn: () =>
      api.addPrompt({
        prompt_text: newPrompt,
        intent_type: newIntent,
        seed_query: newSeed,
      }),
    onSuccess: () => {
      setNewPrompt("");
      setNewSeed("");
      qc.invalidateQueries({ queryKey: ["prompts"] });
      qc.invalidateQueries({ queryKey: ["status"] });
    },
  });

  const deleteMut = useMutation({
    mutationFn: (id: number) => api.deletePrompt(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["prompts"] });
      qc.invalidateQueries({ queryKey: ["status"] });
    },
  });

  const runMut = useMutation({
    mutationFn: (promptIds?: number[]) => api.runPrompts(promptIds),
    onSuccess: () => {
      setRunError(null);
      qc.invalidateQueries({ queryKey: ["current-job"] });
    },
    onError: (err: Error) => setRunError(err.message),
  });

  const adhocMut = useMutation({
    mutationFn: () => api.runAdhoc(adhocText),
    onSuccess: (res) => setAdhocResult(res),
    onError: (err: Error) => setRunError(err.message),
  });

  const prompts = (data?.prompts || []).filter(
    (p) =>
      !search ||
      p.prompt_text.toLowerCase().includes(search.toLowerCase()) ||
      (p.seed_query || "").toLowerCase().includes(search.toLowerCase())
  );

  return (
    <div className="space-y-5">
      {/* 3-Surface Scorecard Strip */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {SURFACES.map((s) => {
          const stats = data?.surface_summary?.[s.id];
          const mentionPct = stats ? Math.round(stats.mention_rate * 100) : 0;
          const citePct = stats ? Math.round(stats.citation_rate * 100) : 0;
          return (
            <div
              key={s.id}
              className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 flex items-center justify-between gap-2"
            >
              <div>
                <div className="text-xs text-slate-400">{s.label}</div>
                <div className="text-xl font-semibold text-white mt-0.5">
                  {mentionPct}%{" "}
                  <span className="text-xs font-normal text-slate-400">mentioned</span>
                </div>
                <div className="text-xs text-sky-300 mt-0.5">
                  {citePct}% cited link · {stats?.runs || 0} checked
                </div>
              </div>
              <span className="px-2 py-1 rounded text-[10px] bg-slate-800 text-slate-300 border border-slate-700 shrink-0">
                {s.badge}
              </span>
            </div>
          );
        })}
      </div>

      {/* Live Background Job Progress Banner */}
      {isJobRunning && (
        <div className="rounded-xl border border-indigo-500/40 bg-indigo-950/30 px-4 py-3 flex items-center justify-between text-xs text-indigo-200">
          <div className="flex items-center gap-2">
            <Loader2 className="w-4 h-4 animate-spin text-indigo-400" />
            <span>
              Background scan running:{" "}
              <strong>
                {jobState.completed_prompts ?? 0} / {jobState.total_prompts ?? 0}
              </strong>{" "}
              prompts completed across {(jobState.surfaces || []).join(", ")}
            </span>
          </div>
          <span className="font-mono text-[11px] text-indigo-300">
            Job {jobState.job_id}
          </span>
        </div>
      )}

      {runError && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-950/25 px-4 py-2.5 text-xs text-rose-200 flex items-center justify-between">
          <span>{runError}</span>
          <button onClick={() => setRunError(null)} className="text-rose-300 hover:text-white">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Add Prompt + Toolbar */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="relative">
            <Search className="w-4 h-4 text-slate-500 absolute left-3 top-2" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter tracked prompts..."
              className="pl-9 pr-3 py-1.5 text-xs rounded-lg bg-slate-950 border border-slate-800 text-slate-200 w-64"
            />
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={onGoToBridge}
              className="px-3 py-1.5 text-xs font-medium rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 text-slate-200"
            >
              Generate from Search Console &rarr;
            </button>
            <button
              onClick={() => setShowAdhoc((v) => !v)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-indigo-500/40 bg-indigo-500/15 hover:bg-indigo-500/25 text-indigo-200"
            >
              <Sparkles className="w-3.5 h-3.5" /> Instant Live Test
            </button>
            <button
              disabled={
                runMut.isPending ||
                isJobRunning ||
                status.available_surfaces.length === 0 ||
                prompts.length === 0
              }
              onClick={() => runMut.mutate(undefined)}
              title="Uses 2-3 SerpApi searches + 1 OpenAI web_search call per prompt"
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white"
            >
              <Play className="w-3.5 h-3.5" />
              {isJobRunning ? "Scan Running..." : "Run All Prompts"}
            </button>
          </div>
        </div>

        {/* Inline Add Prompt Form */}
        <div className="flex flex-col sm:flex-row gap-2 pt-2 border-t border-slate-800/70">
          <input
            value={newPrompt}
            onChange={(e) => setNewPrompt(e.target.value)}
            placeholder="Conversational prompt (for AI Mode & OpenAI web_search)..."
            className="flex-1 px-3 py-2 text-xs rounded-lg bg-slate-950 border border-slate-800 text-white"
          />
          <input
            value={newSeed}
            onChange={(e) => setNewSeed(e.target.value)}
            placeholder="Seed keyword (used for Google AIO & Organic Top 10)..."
            className="sm:w-64 px-3 py-2 text-xs rounded-lg bg-slate-950 border border-slate-800 text-slate-200"
          />
          <select
            value={newIntent}
            onChange={(e) => setNewIntent(e.target.value)}
            className="px-3 py-2 text-xs rounded-lg bg-slate-950 border border-slate-800 text-slate-200"
          >
            <option value="evaluation">Evaluation</option>
            <option value="comparison">Comparison</option>
            <option value="best_for">Best For</option>
            <option value="implementation">Implementation</option>
          </select>
          <button
            disabled={!newPrompt.trim() || addMut.isPending}
            onClick={() => addMut.mutate()}
            className="inline-flex items-center justify-center gap-1 px-4 py-2 text-xs font-medium rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white"
          >
            <Plus className="w-3.5 h-3.5" /> Track
          </button>
        </div>
      </div>

      {/* Ad-hoc Live Check */}
      {showAdhoc && (
        <div className="rounded-xl border border-indigo-500/30 bg-slate-900/90 p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-indigo-300">
              Instant Live Check Across Enabled Surfaces ({status.available_surfaces.join(", ") || "add API keys in .env"})
            </span>
            <button onClick={() => setShowAdhoc(false)} className="text-slate-400 hover:text-white">
              <X className="w-4 h-4" />
            </button>
          </div>
          <div className="flex gap-2">
            <input
              value={adhocText}
              onChange={(e) => setAdhocText(e.target.value)}
              placeholder="Type any prompt to query AI Overviews, AI Mode & OpenAI web_search live..."
              className="flex-1 px-3 py-2 text-xs rounded-lg bg-slate-950 border border-slate-800 text-white"
            />
            <button
              disabled={!adhocText.trim() || adhocMut.isPending || status.available_surfaces.length === 0}
              onClick={() => adhocMut.mutate()}
              className="px-4 py-2 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white"
            >
              {adhocMut.isPending ? "Querying..." : "Test Live"}
            </button>
          </div>
          {adhocResult?.results && (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 pt-2">
              {adhocResult.results.map((r: any) => (
                <div key={r.surface} className="rounded-lg border border-slate-800 bg-slate-950 p-3 space-y-2 text-xs">
                  <div className="flex items-center justify-between font-semibold text-white">
                    <span>{r.surface}</span>
                    <span className={r.brand_mentioned ? "text-emerald-300" : "text-slate-500"}>
                      {r.brand_mentioned
                        ? `Mentioned${r.rank_display ? ` · ${r.rank_display}` : ""}`
                        : "Not Mentioned"}
                    </span>
                  </div>
                  {r.fanout_queries?.length > 0 && (
                    <div className="text-[11px] text-indigo-300">
                      Fan-out: {r.fanout_queries.join(" · ")}
                    </div>
                  )}
                  <p className="text-slate-300 line-clamp-6 whitespace-pre-line">{r.raw_markdown}</p>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* 3-Surface Matrix Table */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
              <th className="py-3 px-4">Tracked Prompt &amp; Seed / GSC Keyword</th>
              <th className="py-3 px-3">Intent</th>
              {SURFACES.map((s) => (
                <th key={s.id} className="py-3 px-3 text-center">
                  {s.colLabel}
                </th>
              ))}
              <th className="py-3 px-3 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70 text-xs">
            {isLoading ? (
              <tr>
                <td colSpan={6} className="py-8 text-center text-slate-500">
                  Loading tracked prompts...
                </td>
              </tr>
            ) : prompts.length === 0 ? (
              <tr>
                <td colSpan={6} className="py-8 text-center text-slate-500">
                  No prompts tracked yet. Add one above, synthesize from Search Console, or click Load Demo Project.
                </td>
              </tr>
            ) : (
              prompts.map((p: PromptMatrixItem) => (
                <tr
                  key={p.id}
                  onClick={() => setSelectedPromptId(p.id)}
                  className="hover:bg-slate-800/40 cursor-pointer transition-colors"
                >
                  <td className="py-3.5 px-4 max-w-md">
                    <div className="font-medium text-slate-100 text-sm">{p.prompt_text}</div>
                    <div className="flex flex-wrap items-center gap-2 mt-1 text-[11px] text-slate-400">
                      {p.matched_gsc ? (
                        <span className="px-2 py-0.5 rounded bg-indigo-500/15 text-indigo-300 border border-indigo-500/30">
                          GSC ({p.matched_gsc.match_method}): &ldquo;{p.matched_gsc.query}&rdquo; ·{" "}
                          {p.matched_gsc.impressions.toLocaleString()} impr · Pos {p.matched_gsc.avg_position}
                        </span>
                      ) : p.seed_query ? (
                        <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300">
                          SERP Seed: {p.seed_query}
                        </span>
                      ) : null}
                    </div>
                  </td>
                  <td className="py-3.5 px-3 capitalize text-slate-300">
                    {p.intent_type.replace("_", " ")}
                  </td>
                  {SURFACES.map((s) => {
                    const cell = p.surfaces?.[s.id];
                    if (!cell) {
                      return (
                        <td key={s.id} className="py-3.5 px-3 text-center text-slate-600">
                          —
                        </td>
                      );
                    }
                    if (!cell.has_surface_answer && s.id === "ai_overview") {
                      return (
                        <td key={s.id} className="py-3.5 px-3 text-center">
                          <span className="px-2 py-0.5 rounded-full text-[11px] bg-slate-800/80 text-slate-400">
                            No AIO
                            {cell.brand_organic_position ? ` · Org #${cell.brand_organic_position}` : ""}
                          </span>
                        </td>
                      );
                    }
                    return (
                      <td key={s.id} className="py-3.5 px-3 text-center">
                        <div className="inline-flex flex-col items-center gap-1">
                          {cell.brand_mentioned || cell.brand_cited ? (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                              <CheckCircle2 className="w-3 h-3" />
                              {cell.rank_display || "Mentioned"}
                              {cell.brand_cited ? " · Cited" : ""}
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] bg-slate-800 text-slate-400">
                              <MinusCircle className="w-3 h-3" /> Omitted
                            </span>
                          )}
                          {s.id === "ai_overview" && cell.brand_organic_position && (
                            <span className="text-[10px] text-sky-300">
                              Organic #{cell.brand_organic_position}
                            </span>
                          )}
                          {s.id === "chatgpt" && cell.fanout_count > 0 && (
                            <span className="text-[10px] text-indigo-300">
                              {cell.fanout_count} fan-out {cell.fanout_count === 1 ? "query" : "queries"}
                            </span>
                          )}
                        </div>
                      </td>
                    );
                  })}
                  <td
                    className="py-3.5 px-3 text-right"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <div className="inline-flex items-center gap-1.5">
                      <button
                        disabled={runMut.isPending || isJobRunning || status.available_surfaces.length === 0}
                        onClick={() => runMut.mutate([p.id])}
                        title="Run live check on this prompt"
                        className="p-1.5 rounded bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-indigo-300"
                      >
                        <Play className="w-3.5 h-3.5" />
                      </button>
                      <button
                        onClick={() => deleteMut.mutate(p.id)}
                        title="Remove prompt"
                        className="p-1.5 rounded bg-slate-800 hover:bg-rose-950 text-slate-400 hover:text-rose-300"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* Side-by-Side 3-Surface Inspector Drawer */}
      {selectedPromptId !== null && (
        <div className="fixed inset-0 z-50 bg-black/65 backdrop-blur-xs flex justify-end">
          <div className="w-full max-w-5xl bg-slate-950 border-l border-slate-800 h-full overflow-y-auto p-6 space-y-5">
            <div className="flex items-start justify-between gap-4">
              <div>
                <div className="text-xs uppercase tracking-wider text-indigo-400">
                  3-Surface Response &amp; Search Console Inspector
                </div>
                <h2 className="text-lg font-semibold text-white mt-1">
                  {detail?.prompt_text || "Loading..."}
                </h2>
                {detail?.matched_gsc && (
                  <div className="mt-2 inline-flex flex-wrap items-center gap-2 px-3 py-1 rounded-lg bg-indigo-950/40 border border-indigo-500/30 text-xs text-indigo-200">
                    <span>
                      Matched GSC Query ({detail.matched_gsc.match_method}):{" "}
                      <strong>{detail.matched_gsc.query}</strong>
                    </span>
                    <span>· {detail.matched_gsc.clicks} clicks</span>
                    <span>· {detail.matched_gsc.impressions.toLocaleString()} impressions</span>
                    <span>· Weighted Pos {detail.matched_gsc.avg_position}</span>
                  </div>
                )}
              </div>
              <button
                onClick={() => setSelectedPromptId(null)}
                className="p-1.5 rounded-lg bg-slate-900 border border-slate-800 text-slate-400 hover:text-white"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {detailLoading ? (
              <div className="text-sm text-slate-400">Loading surface responses...</div>
            ) : (
              <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
                {SURFACES.map((s) => {
                  const run = detail?.surfaces?.[s.id];
                  return (
                    <div
                      key={s.id}
                      className="rounded-xl border border-slate-800 bg-slate-900/80 p-4 flex flex-col justify-between space-y-3"
                    >
                      <div className="space-y-3">
                        <div className="flex items-center justify-between border-b border-slate-800 pb-2.5 gap-2">
                          <div>
                            <div className="text-sm font-semibold text-white">{s.label}</div>
                            <div className="text-[11px] text-slate-400">
                              {run ? `${run.model_version} · ${run.latency_ms}ms` : "Not run yet"}
                            </div>
                          </div>
                          {run && (
                            <span
                              className={`px-2 py-0.5 rounded text-xs shrink-0 ${
                                run.brand_mentioned || run.brand_cited
                                  ? "bg-emerald-500/20 text-emerald-300"
                                  : "bg-slate-800 text-slate-400"
                              }`}
                            >
                              {run.brand_mentioned
                                ? run.rank_display || "Mentioned"
                                : run.brand_cited
                                ? "Cited"
                                : "Omitted"}
                            </span>
                          )}
                        </div>

                        {!run ? (
                          <p className="text-xs text-slate-500">
                            Click Run on this prompt with API keys configured to capture {s.label}.
                          </p>
                        ) : (
                          <>
                            {s.id === "ai_overview" && run.queried_text && (
                              <div className="text-[11px] text-slate-400 bg-slate-950/60 px-2.5 py-1.5 rounded border border-slate-800">
                                SERP Query Tested:{" "}
                                <span className="font-mono text-sky-300">
                                  &ldquo;{run.queried_text}&rdquo;
                                </span>
                              </div>
                            )}

                            {/* OpenAI Hidden Fan-Out Queries */}
                            {run.fanout_details?.length > 0 && (
                              <div className="space-y-1.5">
                                <div className="text-[11px] font-medium text-indigo-300">
                                  Observed `web_search` Query Fan-Out:
                                </div>
                                <div className="flex flex-col gap-1.5">
                                  {run.fanout_details.map((fd: any, idx: number) => (
                                    <div
                                      key={idx}
                                      className="px-2.5 py-1.5 rounded bg-indigo-500/10 border border-indigo-500/25 text-[11px]"
                                    >
                                      <div className="font-mono text-indigo-200">
                                        &ldquo;{fd.query_text}&rdquo;
                                      </div>
                                      {fd.matched_gsc && (
                                        <div className="text-emerald-300 mt-0.5">
                                          &rarr; GSC ({fd.matched_gsc.match_method}) &ldquo;{fd.matched_gsc.query}&rdquo; (
                                          {fd.matched_gsc.impressions.toLocaleString()} impr, Pos {fd.matched_gsc.avg_position})
                                        </div>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              </div>
                            )}

                            {/* Answer Markdown */}
                            <div className="text-xs text-slate-200 whitespace-pre-line max-h-72 overflow-y-auto bg-slate-950/70 p-3 rounded-lg border border-slate-800 leading-relaxed">
                              {run.raw_markdown}
                            </div>

                            {/* Organic Top 10 Snapshot */}
                            {run.organic_top10?.length > 0 && (
                              <div className="space-y-1">
                                <div className="text-[11px] font-medium text-sky-300">
                                  Live SERP Organic Top Results:
                                </div>
                                <div className="space-y-1 text-[11px] text-slate-300">
                                  {run.organic_top10.slice(0, 5).map((org: any) => (
                                    <div key={org.position} className="truncate">
                                      <span className="text-slate-500 font-mono mr-1">
                                        #{org.position}
                                      </span>
                                      <span className="font-medium">{org.domain}</span> — {org.title}
                                    </div>
                                  ))}
                                </div>
                              </div>
                            )}
                          </>
                        )}
                      </div>

                      {/* Cited Links */}
                      {run?.citations?.length > 0 && (
                        <div className="pt-2.5 border-t border-slate-800 space-y-1.5">
                          <div className="text-[11px] font-medium text-slate-400">
                            Cited URLs ({run.citations.length}):
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            {run.citations.map((c: any, idx: number) => (
                              <a
                                key={idx}
                                href={c.url}
                                target="_blank"
                                rel="noreferrer"
                                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] border ${
                                  c.category === "owned"
                                    ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                                    : c.category === "competitor"
                                    ? "bg-rose-500/15 text-rose-300 border-rose-500/30"
                                    : c.category === "ugc_community"
                                    ? "bg-amber-500/15 text-amber-300 border-amber-500/30"
                                    : "bg-slate-800 text-slate-300 border-slate-700"
                                }`}
                              >
                                {c.domain}
                                <ExternalLink className="w-2.5 h-2.5" />
                              </a>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
