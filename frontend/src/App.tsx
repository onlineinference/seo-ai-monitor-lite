import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Building2,
  CheckCircle2,
  Database,
  Layers,
  Lock,
  MessageSquare,
  Sparkles,
  TrendingUp,
  X,
} from "lucide-react";
import { api, BrandProfile, setStoredPasscode } from "./api";
import { PromptMonitorTab } from "./components/PromptMonitorTab";
import { KeywordBridgeTab } from "./components/KeywordBridgeTab";
import { OpportunitiesSyncTab } from "./components/OpportunitiesSyncTab";

const TABS = [
  { id: "prompts", label: "1. Prompt Monitor (AIO · AI Mode · OpenAI Web)", icon: MessageSquare },
  { id: "bridge", label: "2. GSC & SERP Keyword Bridge", icon: Layers },
  { id: "opportunities", label: "3. Opportunities, Sync & Weave Eval", icon: TrendingUp },
] as const;

type TabId = (typeof TABS)[number]["id"];

export function App() {
  const qc = useQueryClient();
  const [activeTab, setActiveTab] = useState<TabId>("prompts");
  const [inspectPromptId, setInspectPromptId] = useState<number | null>(null);
  const [showBrandModal, setShowBrandModal] = useState(false);
  const [passcodeInput, setPasscodeInput] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);

  const { data: authState, isLoading: authLoading, refetch: refetchAuth } = useQuery({
    queryKey: ["auth-check"],
    queryFn: () => api.checkAuth(),
  });

  const unlocked = Boolean(authState?.authenticated);

  const { data: status } = useQuery({
    queryKey: ["status"],
    queryFn: api.getStatus,
    enabled: unlocked,
  });

  const { data: brand } = useQuery({
    queryKey: ["brand"],
    queryFn: api.getBrand,
    enabled: unlocked,
  });

  const unlockMut = useMutation({
    mutationFn: async () => {
      const check = await api.checkAuth(passcodeInput.trim());
      if (!check.authenticated) {
        throw new Error("Invalid APP_PASSWORD.");
      }
      setStoredPasscode(passcodeInput.trim());
      return check;
    },
    onSuccess: () => {
      setAuthError(null);
      setPasscodeInput("");
      refetchAuth();
      qc.invalidateQueries();
    },
    onError: (err: Error) => setAuthError(err.message),
  });

  const demoMutation = useMutation({
    mutationFn: (replaceExisting: boolean) => api.loadDemo(replaceExisting),
    onSuccess: () => {
      qc.invalidateQueries();
    },
    onError: (err: Error) => window.alert(err.message),
  });

  // Loading the demo wipes the whole workspace, so a project with data needs explicit confirmation
  const loadDemo = () => {
    const hasData =
      !status ||
      status.prompt_count > 0 ||
      status.gsc_row_count > 0 ||
      (status.annotation_count ?? 0) > 0;
    if (!hasData) {
      demoMutation.mutate(false);
      return;
    }
    const confirmed = window.confirm(
      "Replace this project with the demo?\n\n" +
        `This permanently deletes ${(status?.prompt_count ?? 0).toLocaleString()} prompts and their runs, ` +
        `${(status?.gsc_row_count ?? 0).toLocaleString()} Search Console rows, ` +
        `${(status?.annotation_count ?? 0).toLocaleString()} human grades and all calibration versions, ` +
        "and overwrites the brand profile. It cannot be undone."
    );
    if (confirmed) {
      demoMutation.mutate(true);
    }
  };

  if (authLoading) {
    return (
      <div className="min-h-screen bg-slate-950 text-slate-400 flex items-center justify-center text-xs">
        Connecting to SEO + AI Prompt Monitor...
      </div>
    );
  }

  if (authState?.cloud_misconfigured) {
    return (
      <div className="min-h-screen bg-slate-950 text-slate-100 flex items-center justify-center p-4">
        <div className="w-full max-w-md rounded-xl border border-amber-500/40 bg-slate-900/90 p-6 space-y-3">
          <div className="flex items-center gap-2.5 text-amber-300 font-semibold text-sm">
            <AlertTriangle className="w-5 h-5" />
            Set `APP_PASSWORD` to Unlock Cloud Instance
          </div>
          <p className="text-xs text-slate-300 leading-relaxed">
            This deployment is running on cloud infrastructure without `APP_PASSWORD` set. To prevent strangers from spending your OpenAI and SerpApi credits, add `APP_PASSWORD=...` in your cloud service variables and refresh.
          </p>
        </div>
      </div>
    );
  }

  if (authState?.auth_required && !authState.authenticated) {
    return (
      <div className="min-h-screen bg-slate-950 text-slate-100 flex items-center justify-center p-4">
        <div className="w-full max-w-sm rounded-xl border border-slate-800 bg-slate-900/90 p-6 space-y-4">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-indigo-600 flex items-center justify-center">
              <Lock className="w-4 h-4 text-white" />
            </div>
            <div>
              <h1 className="text-sm font-semibold text-white">SEO + AI Prompt Monitor</h1>
              <p className="text-[11px] text-slate-400">Protected Cloud Instance</p>
            </div>
          </div>
          <p className="text-xs text-slate-400">
            Enter the `APP_PASSWORD` configured on this cloud deployment to access prompts and run AI surface checks.
          </p>
          {authError && (
            <div className="rounded bg-rose-950/40 border border-rose-500/30 px-3 py-2 text-xs text-rose-200">
              {authError}
            </div>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (passcodeInput.trim()) unlockMut.mutate();
            }}
            className="space-y-3"
          >
            <input
              type="password"
              value={passcodeInput}
              onChange={(e) => setPasscodeInput(e.target.value)}
              placeholder="APP_PASSWORD..."
              className="w-full px-3 py-2 text-xs rounded-lg bg-slate-950 border border-slate-800 text-white"
              autoFocus
            />
            <button
              type="submit"
              disabled={!passcodeInput.trim() || unlockMut.isPending}
              className="w-full py-2 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white"
            >
              {unlockMut.isPending ? "Verifying..." : "Unlock Dashboard"}
            </button>
          </form>
        </div>
      </div>
    );
  }

  const isEmptyProject =
    status && status.prompt_count === 0 && status.gsc_row_count === 0;

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      {/* Header */}
      <header className="border-b border-slate-800/80 bg-slate-950/90 sticky top-0 z-40 backdrop-blur-md">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-lg bg-indigo-600 flex items-center justify-center font-bold text-white text-sm">
              AI
            </div>
            <div>
              <div className="text-sm font-semibold text-white leading-tight">
                SEO + AI Prompt Monitor{" "}
                <span className="text-[11px] font-normal text-indigo-400">Lite</span>
              </div>
              <div className="text-[11px] text-slate-400">
                AI Overviews, AI Mode &amp; OpenAI Web Search &harr; Search Console &amp; SERP Signals
              </div>
            </div>

            {brand && (
              <button
                onClick={() => setShowBrandModal(true)}
                className="ml-2 inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg bg-slate-900 border border-slate-800 hover:bg-slate-800 text-slate-200"
              >
                <Building2 className="w-3.5 h-3.5 text-indigo-400" />
                <span>{brand.name}</span>
                <span className="text-slate-500 font-mono">({brand.domain})</span>
              </button>
            )}
          </div>

          {/* API Readiness Pills + Demo Seed */}
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span
              className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md border ${
                status?.serpapi_configured
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-slate-800 bg-slate-900 text-slate-500"
              }`}
              title="Powers Google AI Overviews, AI Mode, Organic Top 10 & PAA (2-3 credits/prompt)"
            >
              <CheckCircle2 className="w-3 h-3" />
              SerpApi {status?.serpapi_configured ? "Ready" : "Missing"}
            </span>
            <span
              className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md border ${
                status?.openai_configured
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-slate-800 bg-slate-900 text-slate-500"
              }`}
              title="Powers OpenAI Responses API web_search (ChatGPT proxy), embeddings & prompt synthesis"
            >
              <CheckCircle2 className="w-3 h-3" />
              OpenAI {status?.openai_configured ? "Ready" : "Missing"}
            </span>
            <span
              className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md border ${
                status?.gsc_api_configured
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-slate-800 bg-slate-900 text-slate-500"
              }`}
              title="Powers direct Google Search Console API sync (date × query × page)"
            >
              <CheckCircle2 className="w-3 h-3" />
              GSC API {status?.gsc_api_configured ? "Ready" : "Missing"}
            </span>
            <button
              onClick={() => setActiveTab("opportunities")}
              className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md border transition-colors ${
                status?.weave_configured
                  ? "border-amber-500/35 bg-amber-500/10 hover:bg-amber-500/20 text-amber-200"
                  : "border-slate-800 bg-slate-900 hover:bg-slate-800 text-slate-400"
              }`}
              title="Open W&B Weave Scorer Calibration, Canary Evaluations & Rollback"
            >
              <Sparkles className="w-3 h-3" />
              Weave {status?.weave_configured ? `v${status.active_calibration_version ?? 0}` : "Local"}
              {(status?.annotation_count ?? 0) > 0 ? ` · ${status?.annotation_count} graded` : ""}
            </button>
            <button
              disabled={demoMutation.isPending}
              onClick={loadDemo}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 hover:bg-indigo-500/25 text-indigo-200 font-medium"
            >
              <Database className="w-3.5 h-3.5" />
              {demoMutation.isPending ? "Loading..." : "Load Demo Project"}
            </button>
          </div>
        </div>

        {/* 3 Story-Driven Tabs */}
        <div className="max-w-7xl mx-auto px-4 sm:px-6 flex items-center gap-1 overflow-x-auto">
          {TABS.map((t) => {
            const Icon = t.icon;
            const active = activeTab === t.id;
            return (
              <button
                key={t.id}
                onClick={() => setActiveTab(t.id)}
                className={`inline-flex items-center gap-1.5 px-3.5 py-2.5 text-xs font-medium border-b-2 whitespace-nowrap transition-colors ${
                  active
                    ? "border-indigo-500 text-white"
                    : "border-transparent text-slate-400 hover:text-slate-200"
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                {t.label}
              </button>
            );
          })}
        </div>
      </header>

      {/* Main */}
      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 py-6 space-y-5">
        {isEmptyProject && (
          <div className="rounded-xl border border-indigo-500/30 bg-indigo-950/20 p-5 flex flex-wrap items-center justify-between gap-4">
            <div className="space-y-1">
              <div className="text-sm font-semibold text-white flex items-center gap-1.5">
                <Sparkles className="w-4 h-4 text-indigo-400" />
                Fresh SQLite workspace ready
              </div>
              <p className="text-xs text-slate-300 max-w-2xl">
                Click <strong>Configure Brand</strong> to enter your domain, competitors &amp; GSC Property URL and sync via the Search Console API in Tab 3, or click <strong>Load Demo Project</strong> to explore a pre-populated SEO + AI dataset right away.
              </p>
            </div>
            <div className="flex items-center gap-2">
              <button
                onClick={() => setShowBrandModal(true)}
                className="px-3.5 py-1.5 text-xs font-medium rounded-lg bg-slate-800 hover:bg-slate-700 text-white border border-slate-700"
              >
                Configure Brand
              </button>
              <button
                onClick={loadDemo}
                className="px-3.5 py-1.5 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white"
              >
                Load Demo Project
              </button>
            </div>
          </div>
        )}

        {activeTab === "prompts" && status && (
          <PromptMonitorTab
            status={status}
            initialPromptId={inspectPromptId}
            onClearInitialPrompt={() => setInspectPromptId(null)}
            onGoToBridge={() => setActiveTab("bridge")}
          />
        )}
        {activeTab === "bridge" && status && (
          <KeywordBridgeTab
            status={status}
            onGoToSync={() => setActiveTab("opportunities")}
            onInspectPrompt={(promptId) => {
              setInspectPromptId(promptId);
              setActiveTab("prompts");
            }}
          />
        )}
        {activeTab === "opportunities" && status && brand && (
          <OpportunitiesSyncTab
            status={status}
            brand={brand}
            onEditBrand={() => setShowBrandModal(true)}
            onGoToPrompts={() => setActiveTab("prompts")}
          />
        )}
      </main>

      {showBrandModal && brand && (
        <BrandModal
          initial={brand}
          gscConfigured={Boolean(status?.gsc_api_configured)}
          onClose={() => setShowBrandModal(false)}
          onSaved={() => {
            setShowBrandModal(false);
            qc.invalidateQueries({ queryKey: ["brand"] });
            qc.invalidateQueries({ queryKey: ["prompts"] });
          }}
        />
      )}
    </div>
  );
}

function BrandModal({
  initial,
  gscConfigured,
  onClose,
  onSaved,
}: {
  initial: BrandProfile;
  gscConfigured: boolean;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [name, setName] = useState(initial.name);
  const [domain, setDomain] = useState(initial.domain);
  const [aliasesText, setAliasesText] = useState(initial.aliases.join(", "));
  const [compLines, setCompLines] = useState(
    initial.competitors.map((c) => `${c.name} | ${c.domain}`).join("\n")
  );
  const [gscSiteUrl, setGscSiteUrl] = useState(initial.gsc_site_url);
  const [location, setLocation] = useState(initial.location);
  const [gl, setGl] = useState(initial.gl);

  // Lazy load accessible GSC properties only when modal opens & credentials exist
  const { data: gscSitesData } = useQuery({
    queryKey: ["gsc-sites"],
    queryFn: api.getGscSites,
    enabled: gscConfigured,
  });
  const gscSites = gscSitesData?.sites || [];

  const saveMut = useMutation({
    mutationFn: () => {
      const aliases = aliasesText
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const competitors = compLines
        .split("\n")
        .map((ln) => ln.trim())
        .filter(Boolean)
        .map((ln) => {
          const [cname, cdom] = ln.split("|").map((s) => s.trim());
          return { name: cname || cdom || "", domain: cdom || cname || "" };
        });
      return api.saveBrand({
        name,
        domain,
        aliases,
        competitors,
        gsc_site_url: gscSiteUrl,
        location,
        gl,
        hl: initial.hl || "en",
      });
    },
    onSuccess: onSaved,
  });

  return (
    <div className="fixed inset-0 z-50 bg-black/65 backdrop-blur-xs flex items-center justify-center p-4">
      <div className="w-full max-w-lg rounded-xl border border-slate-800 bg-slate-900 p-5 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-white">Brand &amp; Competitor Configuration</h3>
          <button onClick={onClose} className="text-slate-400 hover:text-white">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
          <label className="space-y-1">
            <span className="text-slate-400">Brand Name</span>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-800 text-white"
            />
          </label>
          <label className="space-y-1">
            <span className="text-slate-400">Primary Domain</span>
            <input
              value={domain}
              onChange={(e) => setDomain(e.target.value)}
              placeholder="example.com"
              className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-800 text-white"
            />
          </label>
        </div>

        <label className="block space-y-1 text-xs">
          <span className="text-slate-400">Brand Aliases (comma-separated)</span>
          <input
            value={aliasesText}
            onChange={(e) => setAliasesText(e.target.value)}
            placeholder="Acme, Acme Cloud"
            className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-800 text-white"
          />
        </label>

        <label className="block space-y-1 text-xs">
          <span className="text-slate-400">Competitors (one per line: Name | domain.com)</span>
          <textarea
            rows={3}
            value={compLines}
            onChange={(e) => setCompLines(e.target.value)}
            placeholder={"Screaming Frog | screamingfrog.co.uk\nLumar | lumar.io"}
            className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-800 text-white font-mono"
          />
        </label>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
          <label className="sm:col-span-2 space-y-1">
            <span className="text-slate-400">GSC Property URL</span>
            {gscSites.length > 0 ? (
              <select
                value={gscSiteUrl}
                onChange={(e) => setGscSiteUrl(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-800 text-white"
              >
                <option value="">Select property...</option>
                {gscSites.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            ) : (
              <input
                value={gscSiteUrl}
                onChange={(e) => setGscSiteUrl(e.target.value)}
                placeholder="sc-domain:example.com"
                className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-800 text-white"
              />
            )}
          </label>
          <label className="space-y-1">
            <span className="text-slate-400">Country (gl)</span>
            <input
              value={gl}
              onChange={(e) => setGl(e.target.value)}
              placeholder="us"
              className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-800 text-white"
            />
          </label>
        </div>

        <label className="block space-y-1 text-xs">
          <span className="text-slate-400">Search Location (SerpApi)</span>
          <input
            value={location}
            onChange={(e) => setLocation(e.target.value)}
            placeholder="United States"
            className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-800 text-white"
          />
        </label>

        <div className="flex justify-end gap-2 pt-2">
          <button
            onClick={onClose}
            className="px-3.5 py-1.5 text-xs rounded-lg border border-slate-700 text-slate-300"
          >
            Cancel
          </button>
          <button
            disabled={saveMut.isPending}
            onClick={() => saveMut.mutate()}
            className="px-4 py-1.5 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white"
          >
            {saveMut.isPending ? "Saving..." : "Save Brand"}
          </button>
        </div>
      </div>
    </div>
  );
}
