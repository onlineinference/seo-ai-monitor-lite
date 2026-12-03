const PASSCODE_STORAGE_KEY = "seo_ai_monitor_passcode";

export function getStoredPasscode(): string {
  return localStorage.getItem(PASSCODE_STORAGE_KEY) || "";
}

export function setStoredPasscode(val: string): void {
  if (val) {
    localStorage.setItem(PASSCODE_STORAGE_KEY, val);
  } else {
    localStorage.removeItem(PASSCODE_STORAGE_KEY);
  }
}

export interface Competitor {
  name: string;
  domain: string;
  aliases?: string[];
}

export interface BrandProfile {
  name: string;
  domain: string;
  aliases: string[];
  competitors: Competitor[];
  gsc_site_url: string;
  location: string;
  gl: string;
  hl: string;
  updated_at?: string;
}

export type GscDataMode = "empty" | "single_day" | "time_series";

export interface ApiStatus {
  openai_configured: boolean;
  serpapi_configured: boolean;
  gsc_api_configured: boolean;
  weave_configured?: boolean;
  weave_project?: string;
  weave_urls?: {
    project_url?: string;
    traces_url?: string;
    evaluations_url?: string;
  };
  active_calibration_version?: number;
  active_calibration_label?: string;
  annotation_count?: number;
  available_surfaces: string[];
  openai_model: string;
  gsc_row_count: number;
  gsc_data_mode: GscDataMode;
  last_gsc_sync?: {
    truncated: boolean;
    row_limit: number;
    rows_ingested: number;
    start_date: string;
    end_date: string;
  } | null;
  embedding_status?: {
    gsc_queries_total: number;
    gsc_queries_embedded: number;
    gsc_query_limit: number;
    last_error: string;
  };
  prompt_count: number;
  persistent_volume?: boolean;
  auth_enabled?: boolean;
}

export interface ScanJobState {
  status: "idle" | "running" | "completed" | "failed";
  job_id?: string;
  surfaces?: string[];
  total_prompts?: number;
  completed_prompts?: number;
  weave_eval?: {
    weave_eval_url?: string;
    eval_name?: string;
    dataset_name?: string;
    summary?: any;
    error?: string;
  } | null;
  errors?: string[];
  started_at?: string;
  finished_at?: string | null;
}

export interface SurfaceCell {
  id?: number;
  has_surface_answer: boolean;
  queried_text?: string;
  brand_mentioned: boolean;
  brand_rank: number | null;
  rank_display: string | null;
  brand_cited: boolean;
  brand_organic_position: number | null;
  framing?: string;
  human_verified?: boolean;
  weave_trace_url?: string;
  citation_count: number;
  fanout_count: number;
  created_at: string;
}

export interface PromptMatrixItem {
  id: number;
  prompt_text: string;
  intent_type: string;
  seed_query: string;
  source: string;
  created_at: string;
  surfaces: Record<string, SurfaceCell | undefined>;
  matched_gsc: {
    query: string;
    clicks: number;
    impressions: number;
    avg_position: number;
    match_method?: string;
  } | null;
}

export interface PromptsMatrixResponse {
  total_prompts: number;
  surface_summary: Record<
    string,
    {
      runs: number;
      answered: number;
      mention_rate: number;
      citation_rate: number;
    }
  >;
  prompts: PromptMatrixItem[];
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const passcode = getStoredPasscode();
  const res = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(passcode ? { "X-App-Password": passcode } : {}),
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    throw new Error(errBody.detail || `Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  checkAuth: (candidatePasscode?: string) =>
    req<{ auth_required: boolean; authenticated: boolean; cloud_misconfigured?: boolean }>(
      "/api/auth/check",
      {
        headers: candidatePasscode ? { "X-App-Password": candidatePasscode } : {},
      }
    ),
  getStatus: () => req<ApiStatus>("/api/status"),
  getGscSites: () => req<{ sites: string[] }>("/api/gsc/sites"),
  getBrand: () => req<BrandProfile>("/api/brand"),
  saveBrand: (payload: BrandProfile) =>
    req<BrandProfile>("/api/brand", { method: "PUT", body: JSON.stringify(payload) }),
  loadDemo: (replaceExisting = false) =>
    req<{ status: string; brand: BrandProfile }>(
      `/api/demo/load${replaceExisting ? "?replace_existing=true" : ""}`,
      { method: "POST" }
    ),

  getPrompts: () => req<PromptsMatrixResponse>("/api/prompts"),
  addPrompt: (payload: { prompt_text: string; intent_type: string; seed_query?: string }) =>
    req<any>("/api/prompts", { method: "POST", body: JSON.stringify(payload) }),
  bulkAddPrompts: (payload: { raw_text: string; default_intent?: string }) =>
    req<{
      submitted_count: number;
      unique_processed: number;
      newly_added: number;
      updated_or_existing: number;
      total_prompts: number;
    }>("/api/prompts/bulk", { method: "POST", body: JSON.stringify(payload) }),
  deletePrompt: (id: number) => req<any>(`/api/prompts/${id}`, { method: "DELETE" }),
  getPromptDetail: (id: number) => req<any>(`/api/prompts/${id}`),
  runPrompts: (
    promptIds?: number[],
    surfaces?: string[],
    logWeaveEval = false,
    evalTag = ""
  ) =>
    req<ScanJobState>("/api/prompts/run", {
      method: "POST",
      body: JSON.stringify({
        prompt_ids: promptIds,
        surfaces,
        log_weave_eval: logWeaveEval,
        eval_tag: evalTag,
      }),
    }),
  getCurrentJob: () => req<ScanJobState>("/api/jobs/current"),
  runAdhoc: (promptText: string) =>
    req<{ prompt_text: string; results: any[]; errors: string[] }>("/api/prompts/adhoc", {
      method: "POST",
      body: JSON.stringify({ prompt_text: promptText }),
    }),

  syncGscApi: (days = 28) =>
    req<{
      site_url: string;
      data_mode: GscDataMode;
      rows_ingested: number;
      distinct_queries: number;
      distinct_pages: number;
      pages_fetched: number;
      truncated: boolean;
      row_limit: number;
      start_date: string;
      end_date: string;
    }>(`/api/gsc/sync?days=${days}`, { method: "POST" }),

  getBridge: (search?: string, onlyConnected = false) => {
    const params = new URLSearchParams();
    if (search) params.set("search", search);
    if (onlyConnected) params.set("only_connected", "true");
    const qs = params.toString();
    return req<{
      data_mode: GscDataMode;
      total_queries: number;
      connected_query_count: number;
      total_pages: number;
      prompt_related_page_count: number;
      unmapped_prompt_count: number;
      queries: any[];
      pages: any[];
      prompt_related_pages: any[];
      unmapped_prompts: any[];
      fanout_matches: any[];
    }>(`/api/bridge${qs ? `?${qs}` : ""}`);
  },
  enrichKeyword: (query: string) =>
    req<any>("/api/keywords/enrich", { method: "POST", body: JSON.stringify({ query }) }),
  synthesizePrompts: (payload: { count?: number; seed_query?: string; auto_save?: boolean }) =>
    req<{ generated: any[]; saved_count: number }>("/api/prompts/synthesize", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getOpportunities: () => req<{ opportunities: any[] }>("/api/opportunities"),

  getWeaveState: () => req<any>("/api/weave/state"),
  submitWeaveFeedback: (payload: {
    target_type: "surface_run" | "bridge_match";
    prompt_run_id?: number;
    mention_rank_ok?: boolean | null;
    citation_bucket_ok?: boolean | null;
    human_framing?: string | null;
    domain_override_domain?: string;
    domain_override_category?: string;
    source_text?: string;
    source_kind?: string;
    matched_gsc_query?: string;
    matched_top_page?: string;
    match_method?: string;
    similarity?: number | null;
    bridge_verdict?: "same_intent" | "related_but_broad" | "wrong_intent" | null;
    note?: string;
  }) =>
    req<any>("/api/weave/feedback", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  undoWeaveFeedback: (annotationId: number) =>
    req<any>(`/api/weave/feedback/${annotationId}`, { method: "DELETE" }),
  runWeaveCalibrate: (forcePromote = false) =>
    req<any>("/api/weave/calibrate", {
      method: "POST",
      body: JSON.stringify({ force_promote: forcePromote }),
    }),
  rollbackWeaveVersion: (versionId: number) =>
    req<any>(`/api/weave/rollback/${versionId}`, { method: "POST" }),
  backfillWeave: (limit = 36, snapshotBaselineEval = true) =>
    req<any>("/api/weave/backfill", {
      method: "POST",
      body: JSON.stringify({ limit, snapshot_baseline_eval: snapshotBaselineEval }),
    }),
  runCanaryEval: () =>
    req<ScanJobState>("/api/weave/run-canary", { method: "POST" }),
};
