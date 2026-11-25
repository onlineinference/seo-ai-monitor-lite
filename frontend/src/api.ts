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

export interface ApiStatus {
  openai_configured: boolean;
  serpapi_configured: boolean;
  gsc_api_configured: boolean;
  gsc_accessible_sites: string[];
  available_surfaces: string[];
  openai_model: string;
  gsc_row_count: number;
  prompt_count: number;
  persistent_volume?: boolean;
  auth_enabled?: boolean;
}

export interface SurfaceCell {
  has_surface_answer: boolean;
  brand_mentioned: boolean;
  brand_rank: number | null;
  brand_cited: boolean;
  brand_organic_position: number | null;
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
      ...(init?.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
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
    req<{ auth_required: boolean; authenticated: boolean }>("/api/auth/check", {
      headers: candidatePasscode ? { "X-App-Password": candidatePasscode } : {},
    }),
  getStatus: () => req<ApiStatus>("/api/status"),
  getBrand: () => req<BrandProfile>("/api/brand"),
  saveBrand: (payload: BrandProfile) =>
    req<BrandProfile>("/api/brand", { method: "PUT", body: JSON.stringify(payload) }),
  loadDemo: () => req<{ status: string; brand: BrandProfile }>("/api/demo/load", { method: "POST" }),

  getPrompts: () => req<PromptsMatrixResponse>("/api/prompts"),
  addPrompt: (payload: { prompt_text: string; intent_type: string; seed_query?: string }) =>
    req<any>("/api/prompts", { method: "POST", body: JSON.stringify(payload) }),
  deletePrompt: (id: number) => req<any>(`/api/prompts/${id}`, { method: "DELETE" }),
  getPromptDetail: (id: number) => req<any>(`/api/prompts/${id}`),
  runPrompts: (promptIds?: number[], surfaces?: string[]) =>
    req<{ prompts_checked: number; surfaces: string[]; errors: string[] }>("/api/prompts/run", {
      method: "POST",
      body: JSON.stringify({ prompt_ids: promptIds, surfaces }),
    }),
  runAdhoc: (promptText: string) =>
    req<{ prompt_text: string; results: any[]; errors: string[] }>("/api/prompts/adhoc", {
      method: "POST",
      body: JSON.stringify({ prompt_text: promptText }),
    }),

  uploadGscFile: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return req<{ filename: string; rows_ingested: number; distinct_queries: number; distinct_pages: number }>(
      "/api/gsc/upload",
      { method: "POST", body: fd }
    );
  },
  syncGscApi: (days = 28) =>
    req<{ site_url: string; rows_ingested: number }>(`/api/gsc/sync?days=${days}`, { method: "POST" }),

  getBridge: (search?: string) =>
    req<{ queries: any[]; pages: any[]; fanout_matches: any[] }>(
      `/api/bridge${search ? `?search=${encodeURIComponent(search)}` : ""}`
    ),
  enrichKeyword: (query: string) =>
    req<any>("/api/keywords/enrich", { method: "POST", body: JSON.stringify({ query }) }),
  synthesizePrompts: (payload: { count?: number; seed_query?: string; auto_save?: boolean }) =>
    req<{ generated: any[]; saved_count: number }>("/api/prompts/synthesize", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getOpportunities: () => req<{ opportunities: any[] }>("/api/opportunities"),
};
