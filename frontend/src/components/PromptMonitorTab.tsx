import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  ExternalLink,
  FileUp,
  Loader2,
  MinusCircle,
  Play,
  Plus,
  RotateCcw,
  Search,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  X,
} from "lucide-react";
import { api, ApiStatus, PromptMatrixItem } from "../api";

const FRAMING_STYLES: Record<string, string> = {
  recommended_leader: "bg-emerald-500/20 text-emerald-200 border-emerald-500/35",
  viable_alternative: "bg-sky-500/20 text-sky-200 border-sky-500/35",
  neutral_mention: "bg-slate-800 text-slate-300 border-slate-700",
  negative_caveat: "bg-amber-500/20 text-amber-200 border-amber-500/35",
  not_mentioned: "bg-slate-900 text-slate-500 border-slate-800",
};

const FRAMING_SHORT_LABELS: Record<string, string> = {
  recommended_leader: "Leader",
  viable_alternative: "Viable",
  neutral_mention: "Neutral",
  negative_caveat: "Caveat",
  not_mentioned: "Not Mentioned",
};

function SurfaceFeedbackBox({
  run,
  onSaved,
}: {
  run: any;
  onSaved: () => void;
}) {
  const existing = run.human_annotation;
  const existingDomEntries = Object.entries(existing?.domain_override || {});
  const [mentionOk, setMentionOk] = useState<boolean | null>(
    existing?.mention_rank_ok ?? true
  );
  const [citeOk, setCiteOk] = useState<boolean | null>(
    existing?.citation_bucket_ok ?? true
  );
  const [framing, setFraming] = useState<string>(
    existing?.human_framing ||
      run.framing ||
      (run.brand_mentioned ? "neutral_mention" : "not_mentioned")
  );
  const [domTarget, setDomTarget] = useState<string>(
    existingDomEntries[0]?.[0] || ""
  );
  const [domCat, setDomCat] = useState<string>(
    String(existingDomEntries[0]?.[1] || "competitor")
  );
  const [note, setNote] = useState<string>(existing?.note || "");
  const [flash, setFlash] = useState<string | null>(null);

  useEffect(() => {
    const ann = run.human_annotation;
    const domEntries = Object.entries(ann?.domain_override || {});
    setMentionOk(ann?.mention_rank_ok ?? true);
    setCiteOk(ann?.citation_bucket_ok ?? true);
    setFraming(
      ann?.human_framing ||
        run.framing ||
        (run.brand_mentioned ? "neutral_mention" : "not_mentioned")
    );
    setDomTarget(domEntries[0]?.[0] || "");
    setDomCat(String(domEntries[0]?.[1] || "competitor"));
    setNote(ann?.note || "");
  }, [run.id, run.framing, run.brand_mentioned, run.human_annotation]);

  const saveMut = useMutation({
    mutationFn: () =>
      api.submitWeaveFeedback({
        target_type: "surface_run",
        prompt_run_id: run.id,
        mention_rank_ok: mentionOk,
        citation_bucket_ok: citeOk,
        human_framing: framing,
        domain_override_domain: domTarget,
        domain_override_category: domTarget ? domCat : "",
        note,
      }),
    onSuccess: () => {
      setFlash("Saved to Weave + SQLite");
      setTimeout(() => setFlash(null), 2500);
      onSaved();
    },
  });

  const undoMut = useMutation({
    mutationFn: () => api.undoWeaveFeedback(existing.id),
    onSuccess: () => {
      setFlash("Reverted grade");
      setTimeout(() => setFlash(null), 2500);
      onSaved();
    },
  });

  const uniqueDomains: string[] = Array.from(
    new Set((run.citations || []).map((c: any) => String(c.domain || "")).filter(Boolean))
  );

  return (
    <div className="pt-2.5 border-t border-slate-800 space-y-2 text-[11px]">
      <div className="flex items-center justify-between gap-2">
        <span className="font-semibold text-amber-300 flex items-center gap-1">
          <Sparkles className="w-3 h-3" />
          Human Grade &rarr; W&amp;B Weave
          {existing && (
            <span className="px-1.5 py-0.5 rounded bg-emerald-500/20 text-emerald-300 text-[10px]">
              Graded
            </span>
          )}
        </span>
        {run.weave_trace_url && (
          <a
            href={run.weave_trace_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-[10px] text-amber-300 hover:underline"
          >
            Trace in Weave <ExternalLink className="w-2.5 h-2.5" />
          </a>
        )}
      </div>

      <div className="grid grid-cols-2 gap-1.5">
        <div className="flex items-center justify-between rounded bg-slate-950/70 border border-slate-800 px-2 py-1">
          <span className="text-slate-400">Rank:</span>
          <div className="inline-flex gap-1">
            <button
              type="button"
              onClick={() => setMentionOk(true)}
              className={`p-1 rounded ${
                mentionOk === true
                  ? "bg-emerald-500/25 text-emerald-300"
                  : "text-slate-500 hover:text-slate-300"
              }`}
              title="Mention & rank extraction is accurate"
            >
              <ThumbsUp className="w-3 h-3" />
            </button>
            <button
              type="button"
              onClick={() => setMentionOk(false)}
              className={`p-1 rounded ${
                mentionOk === false
                  ? "bg-rose-500/25 text-rose-300"
                  : "text-slate-500 hover:text-slate-300"
              }`}
              title="Mention or rank extraction is wrong"
            >
              <ThumbsDown className="w-3 h-3" />
            </button>
          </div>
        </div>

        <div className="flex items-center justify-between rounded bg-slate-950/70 border border-slate-800 px-2 py-1">
          <span className="text-slate-400">Citations:</span>
          <div className="inline-flex gap-1">
            <button
              type="button"
              onClick={() => setCiteOk(true)}
              className={`p-1 rounded ${
                citeOk === true
                  ? "bg-emerald-500/25 text-emerald-300"
                  : "text-slate-500 hover:text-slate-300"
              }`}
              title="Citation domain buckets are accurate"
            >
              <ThumbsUp className="w-3 h-3" />
            </button>
            <button
              type="button"
              onClick={() => setCiteOk(false)}
              className={`p-1 rounded ${
                citeOk === false
                  ? "bg-rose-500/25 text-rose-300"
                  : "text-slate-500 hover:text-slate-300"
              }`}
              title="Citation domain bucket is wrong"
            >
              <ThumbsDown className="w-3 h-3" />
            </button>
          </div>
        </div>
      </div>

      <div className="flex items-center gap-1.5">
        <span className="text-slate-400 shrink-0">Framing:</span>
        <select
          value={framing}
          onChange={(e) => setFraming(e.target.value)}
          className="flex-1 px-2 py-1 rounded bg-slate-950 border border-slate-800 text-slate-200 text-[11px]"
        >
          <option value="recommended_leader">Leader (Recommended #1 / Top Pick)</option>
          <option value="viable_alternative">Viable (Positive Contender)</option>
          <option value="neutral_mention">Neutral (Passing Mention)</option>
          <option value="negative_caveat">Caveat (Warned / Drawbacks)</option>
          <option value="not_mentioned">Not Mentioned</option>
        </select>
      </div>

      {uniqueDomains.length > 0 && (
        <div className="flex items-center gap-1">
          <select
            value={domTarget}
            onChange={(e) => setDomTarget(e.target.value)}
            className="flex-1 min-w-0 px-1.5 py-1 rounded bg-slate-950 border border-slate-800 text-slate-300 text-[10px]"
          >
            <option value="">Fix cited domain bucket (optional)...</option>
            {uniqueDomains.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
          {domTarget && (
            <select
              value={domCat}
              onChange={(e) => setDomCat(e.target.value)}
              className="px-1.5 py-1 rounded bg-slate-950 border border-slate-800 text-amber-200 text-[10px]"
            >
              <option value="owned">Owned</option>
              <option value="competitor">Competitor</option>
              <option value="ugc_community">UGC</option>
              <option value="review_directory">Directory</option>
              <option value="editorial">Editorial</option>
              <option value="local_pack">Local Pack</option>
            </select>
          )}
        </div>
      )}

      <div className="flex items-center gap-1.5">
        <input
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="Optional rubric note for few-shot calibration..."
          className="flex-1 px-2 py-1 rounded bg-slate-950 border border-slate-800 text-slate-200 text-[11px]"
        />
        <button
          type="button"
          disabled={saveMut.isPending}
          onClick={() => saveMut.mutate()}
          className="px-2.5 py-1 rounded bg-amber-500/20 hover:bg-amber-500/35 border border-amber-500/40 text-amber-200 font-medium shrink-0"
        >
          {saveMut.isPending ? "..." : existing ? "Update" : "Save"}
        </button>
        {existing && (
          <button
            type="button"
            disabled={undoMut.isPending}
            onClick={() => undoMut.mutate()}
            title="Undo grade and purge from W&B Weave"
            className="p-1 rounded bg-slate-800 hover:bg-rose-950 text-slate-400 hover:text-rose-300 shrink-0"
          >
            <RotateCcw className="w-3 h-3" />
          </button>
        )}
      </div>

      {flash && <div className="text-[10px] text-emerald-300">{flash}</div>}
    </div>
  );
}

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
  initialPromptId = null,
  onClearInitialPrompt,
  onGoToBridge,
}: {
  status: ApiStatus;
  initialPromptId?: number | null;
  onClearInitialPrompt?: () => void;
  onGoToBridge: () => void;
}) {
  const qc = useQueryClient();
  const csvInputRef = useRef<HTMLInputElement | null>(null);
  const [search, setSearch] = useState("");
  const [selectedPromptId, setSelectedPromptId] = useState<number | null>(initialPromptId);
  const [checkedIds, setCheckedIds] = useState<Set<number>>(new Set());

  useEffect(() => {
    if (initialPromptId !== null) {
      setSelectedPromptId(initialPromptId);
      onClearInitialPrompt?.();
    }
  }, [initialPromptId, onClearInitialPrompt]);

  const [newPrompt, setNewPrompt] = useState("");
  const [newIntent, setNewIntent] = useState("evaluation");
  const [newSeed, setNewSeed] = useState("");

  const [showBulk, setShowBulk] = useState(false);
  const [bulkText, setBulkText] = useState("");
  const [bulkDefaultIntent, setBulkDefaultIntent] = useState("evaluation");
  const [bulkMessage, setBulkMessage] = useState<string | null>(null);

  const [showAdhoc, setShowAdhoc] = useState(false);
  const [adhocText, setAdhocText] = useState("");
  const [adhocResult, setAdhocResult] = useState<any | null>(null);
  const [logWeaveEval, setLogWeaveEval] = useState(true);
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
      qc.invalidateQueries({ queryKey: ["bridge"] });
    },
  });

  const bulkMut = useMutation({
    mutationFn: () =>
      api.bulkAddPrompts({
        raw_text: bulkText,
        default_intent: bulkDefaultIntent,
      }),
    onSuccess: (res) => {
      setRunError(null);
      setBulkMessage(
        `Imported ${res.newly_added} new prompts (${res.unique_processed} unique processed${
          res.updated_or_existing > 0 ? `, ${res.updated_or_existing} existing updated/deduped` : ""
        }). Total tracked: ${res.total_prompts}.`
      );
      setBulkText("");
      setShowBulk(false);
      qc.invalidateQueries({ queryKey: ["prompts"] });
      qc.invalidateQueries({ queryKey: ["status"] });
      qc.invalidateQueries({ queryKey: ["bridge"] });
    },
    onError: (err: Error) => setRunError(err.message),
  });

  const deleteMut = useMutation({
    mutationFn: (id: number) => api.deletePrompt(id),
    onSuccess: (_, deletedId) => {
      setCheckedIds((prev) => {
        const next = new Set(prev);
        next.delete(deletedId);
        return next;
      });
      qc.invalidateQueries({ queryKey: ["prompts"] });
      qc.invalidateQueries({ queryKey: ["status"] });
    },
  });

  const runMut = useMutation({
    mutationFn: (promptIds?: number[]) =>
      api.runPrompts(
        promptIds,
        undefined,
        Boolean(status.weave_configured && logWeaveEval),
        promptIds?.length ? `Selected ${promptIds.length} Prompts` : "Full Cohort"
      ),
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
      (p.seed_query || "").toLowerCase().includes(search.toLowerCase()) ||
      (p.matched_gsc?.query || "").toLowerCase().includes(search.toLowerCase())
  );

  const visibleIds = prompts.map((p) => p.id);
  const selectedVisibleCount = visibleIds.filter((id) => checkedIds.has(id)).length;
  const allVisibleSelected = visibleIds.length > 0 && selectedVisibleCount === visibleIds.length;

  const toggleAllVisible = () => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (allVisibleSelected) {
        visibleIds.forEach((id) => next.delete(id));
      } else {
        visibleIds.forEach((id) => next.add(id));
      }
      return next;
    });
  };

  const toggleOne = (id: number) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const bulkLinePreviewCount = bulkText
    .split(/\r?\n/)
    .map((ln) => ln.trim())
    .filter(Boolean).length;

  const handleRunToolbarClick = () => {
    if (checkedIds.size > 0) {
      runMut.mutate(Array.from(checkedIds));
      return;
    }
    if (
      prompts.length > 25 &&
      !window.confirm(
        `Run all ${prompts.length} prompts across ${status.available_surfaces.join(", ")}?\n\nTip: Check specific rows in the table if you want to test a smaller batch first.`
      )
    ) {
      return;
    }
    runMut.mutate(undefined);
  };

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

      {jobState?.status === "completed" && jobState?.weave_eval?.weave_eval_url && (
        <div className="rounded-xl border border-amber-500/35 bg-amber-950/25 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-amber-200">
          <span>
            Logged Pre-Run vs Post-Run <strong>W&amp;B Weave Evaluation</strong> on{" "}
            <span className="font-mono">{jobState.weave_eval.dataset_name}</span>
          </span>
          <a
            href={jobState.weave_eval.weave_eval_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-100 font-medium"
          >
            Compare Before vs After in Weave <ExternalLink className="w-3 h-3" />
          </a>
        </div>
      )}

      {bulkMessage && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300 flex items-center justify-between">
          <span>{bulkMessage}</span>
          <button onClick={() => setBulkMessage(null)} className="text-emerald-300 hover:text-white">
            <X className="w-3.5 h-3.5" />
          </button>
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
              placeholder="Filter tracked prompts or GSC matches..."
              className="pl-9 pr-3 py-1.5 text-xs rounded-lg bg-slate-950 border border-slate-800 text-slate-200 w-64"
            />
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={() => setShowBulk((v) => !v)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-emerald-500/40 bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-200"
            >
              <FileUp className="w-3.5 h-3.5" /> Bulk Import (Paste / CSV)
            </button>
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
            {status.weave_configured && (
              <label
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] rounded-lg border border-amber-500/35 bg-amber-500/10 text-amber-200 cursor-pointer"
                title="Snapshots Pre-Run Baseline and Post-Run Live on a pinned Weave Dataset so you can compare Before vs After side-by-side in W&B Weave"
              >
                <input
                  type="checkbox"
                  checked={logWeaveEval}
                  onChange={(e) => setLogWeaveEval(e.target.checked)}
                  className="rounded border-amber-500/40 bg-slate-950"
                />
                Log Weave Eval
              </label>
            )}
            <button
              disabled={
                runMut.isPending ||
                isJobRunning ||
                status.available_surfaces.length === 0 ||
                (data?.total_prompts || 0) === 0
              }
              onClick={handleRunToolbarClick}
              title="Uses 2-3 SerpApi searches + 1 OpenAI web_search call per prompt"
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white"
            >
              <Play className="w-3.5 h-3.5" />
              {isJobRunning
                ? "Scan Running..."
                : checkedIds.size > 0
                ? `Run Selected (${checkedIds.size})`
                : `Run All Prompts (${data?.total_prompts || 0})`}
            </button>
          </div>
        </div>

        {/* Inline Single-Prompt Add Form */}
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

      {/* Bulk Paste / CSV Upload Panel */}
      {showBulk && (
        <div className="rounded-xl border border-emerald-500/35 bg-slate-900/95 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-xs font-semibold text-emerald-300">
                Bulk Import Prompts (Multi-Line Paste or `.csv` File)
              </div>
              <p className="text-[11px] text-slate-400 mt-0.5">
                Paste one prompt per line, `Prompt text | seed keyword`, or upload a `.csv` with `prompt` (plus optional `seed_query` and `intent_type` columns). Duplicate lines are automatically skipped and intent types are auto-detected.
              </p>
            </div>
            <button onClick={() => setShowBulk(false)} className="text-slate-400 hover:text-white">
              <X className="w-4 h-4" />
            </button>
          </div>

          <textarea
            rows={7}
            value={bulkText}
            onChange={(e) => setBulkText(e.target.value)}
            placeholder={
              "Who are the best vacation rental companies in the Outer Banks for large groups?\n" +
              "Which Outer Banks rental companies specialize in homes with private pools? | outer banks luxury rentals with pool\n" +
              "..."
            }
            className="w-full px-3 py-2.5 text-xs rounded-lg bg-slate-950 border border-slate-800 text-white font-mono leading-relaxed"
          />

          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <input
                ref={csvInputRef}
                type="file"
                accept=".csv,.txt,.tsv"
                className="hidden"
                onChange={async (e) => {
                  const f = e.target.files?.[0];
                  if (f) {
                    const text = await f.text();
                    setBulkText(text);
                  }
                  e.target.value = "";
                }}
              />
              <button
                type="button"
                onClick={() => csvInputRef.current?.click()}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-slate-700 bg-slate-800 hover:bg-slate-700 text-slate-200"
              >
                <FileUp className="w-3.5 h-3.5" /> Load `.csv` or `.txt` File
              </button>

              <span className="text-slate-400 ml-1">Fallback Intent:</span>
              <select
                value={bulkDefaultIntent}
                onChange={(e) => setBulkDefaultIntent(e.target.value)}
                className="px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-200"
              >
                <option value="evaluation">Evaluation</option>
                <option value="comparison">Comparison</option>
                <option value="best_for">Best For</option>
                <option value="implementation">Implementation</option>
              </select>
            </div>

            <div className="flex items-center gap-2">
              <span className="text-[11px] text-slate-400 font-mono">
                {bulkLinePreviewCount} non-empty line(s)
              </span>
              <button
                disabled={!bulkText.trim() || bulkMut.isPending}
                onClick={() => bulkMut.mutate()}
                className="px-4 py-1.5 text-xs font-medium rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white"
              >
                {bulkMut.isPending ? "Importing & Embedding..." : "Import Prompts"}
              </button>
            </div>
          </div>
        </div>
      )}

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
              <th className="py-3 pl-4 pr-2 w-8">
                <input
                  type="checkbox"
                  checked={allVisibleSelected}
                  onChange={toggleAllVisible}
                  title="Select all visible prompts"
                  className="rounded border-slate-700 bg-slate-950"
                />
              </th>
              <th className="py-3 px-3">Tracked Prompt &amp; Seed / GSC Keyword</th>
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
                <td colSpan={7} className="py-8 text-center text-slate-500">
                  Loading tracked prompts...
                </td>
              </tr>
            ) : prompts.length === 0 ? (
              <tr>
                <td colSpan={7} className="py-8 text-center text-slate-500">
                  No prompts tracked yet. Click Bulk Import above, add one manually, or click Load Demo Project.
                </td>
              </tr>
            ) : (
              prompts.map((p: PromptMatrixItem) => (
                <tr
                  key={p.id}
                  onClick={() => setSelectedPromptId(p.id)}
                  className="hover:bg-slate-800/40 cursor-pointer transition-colors"
                >
                  <td
                    className="py-3.5 pl-4 pr-2"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <input
                      type="checkbox"
                      checked={checkedIds.has(p.id)}
                      onChange={() => toggleOne(p.id)}
                      className="rounded border-slate-700 bg-slate-950"
                    />
                  </td>
                  <td className="py-3.5 px-3 max-w-md">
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
                          {(cell.framing && cell.framing !== "not_mentioned") || cell.human_verified ? (
                            <div className="inline-flex items-center gap-1">
                              {cell.framing && cell.framing !== "not_mentioned" && (
                                <span
                                  className={`px-1.5 py-0.5 rounded border text-[9px] uppercase tracking-wide ${
                                    FRAMING_STYLES[cell.framing] || FRAMING_STYLES.neutral_mention
                                  }`}
                                >
                                  {FRAMING_SHORT_LABELS[cell.framing] || cell.framing}
                                </span>
                              )}
                              {cell.human_verified && (
                                <span
                                  title="Human-verified grade synced to W&B Weave"
                                  className="px-1 py-0.5 rounded bg-amber-500/20 text-amber-200 text-[9px]"
                                >
                                  ✓ Graded
                                </span>
                              )}
                            </div>
                          ) : null}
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
                            <div className="flex flex-wrap items-center justify-between gap-1.5 rounded bg-slate-950/60 border border-slate-800 px-2.5 py-1.5 text-[11px]">
                              <div className="flex items-center gap-1.5">
                                <span className="text-slate-400">Framing:</span>
                                <span
                                  className={`px-1.5 py-0.5 rounded border text-[10px] uppercase font-medium ${
                                    FRAMING_STYLES[run.framing || "not_mentioned"] ||
                                    FRAMING_STYLES.neutral_mention
                                  }`}
                                >
                                  {FRAMING_SHORT_LABELS[run.framing || "not_mentioned"] ||
                                    run.framing}
                                </span>
                                {run.human_annotation?.human_framing ? (
                                  <span
                                    className="text-[10px] text-emerald-300"
                                    title={`Graded by a person. The judge said: ${run.model_framing || "n/a"}`}
                                  >
                                    human grade
                                  </span>
                                ) : (
                                  (() => {
                                    const votes: Record<string, number> = run.framing_votes || {};
                                    const total = Object.values(votes).reduce((a, b) => a + b, 0);
                                    if (total < 2) return null;
                                    const agreed = votes[run.model_framing || run.framing] || 0;
                                    return (
                                      <span
                                        className={`text-[10px] ${agreed === total ? "text-slate-500" : "text-amber-300"}`}
                                        title={Object.entries(votes)
                                          .map(([label, n]) => `${label}: ${n}`)
                                          .join(" · ")}
                                      >
                                        {agreed}/{total} judge passes
                                      </span>
                                    );
                                  })()
                                )}
                              </div>
                              {run.framing_rationale && (
                                <span className="text-[10px] text-slate-400 italic">
                                  {run.framing_rationale}
                                </span>
                              )}
                            </div>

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

                      {run && (
                        <SurfaceFeedbackBox
                          run={run}
                          onSaved={() => {
                            qc.invalidateQueries({ queryKey: ["prompt-detail", selectedPromptId] });
                            qc.invalidateQueries({ queryKey: ["prompts"] });
                            qc.invalidateQueries({ queryKey: ["status"] });
                            qc.invalidateQueries({ queryKey: ["weave-state"] });
                          }}
                        />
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
