# SEO + AI Prompt Monitor (Lite)

A local-first, cloud-ready SEO & AI Search monitoring tool designed to be cloned, understood, and extended in minutes.

It connects **3 live AI search surfaces** (**Google AI Overviews**, **Google AI Mode**, and **OpenAI Web Search** as an API proxy for ChatGPT Search) directly to the **Google Search Console API** (`date × query × page` clicks, impressions, CTR, and impression-weighted position) and **SERP keyword signals** (Organic Top-10 rank, People Also Ask, Related Searches, SERP feature flags, and Google Autocomplete expansions).

---

## API Keys, Credit Math & Important Methodology Caveats

### 1. Three Integrations Power Everything
- **`OPENAI_API_KEY`**:
  - Runs web-grounded prompts via the OpenAI Responses API (`tools=[{"type": "web_search"}]`), capturing inline `url_citation` links **and** the hidden `web_search_call` **fan-out queries** the model executed.
  - Embeds every Search Console query (up to 20,000 by impressions), prompts, and fan-out strings into SQLite (`text-embedding-3-small`) for semantic matching, and powers 1-click GSC-to-Prompt synthesis.
  - **API-vs-UI Caveat**: OpenAI's Responses API `web_search` tool is an official API proxy, *not* a headless scrape of consumer ChatGPT. Consumer ChatGPT UI answers can differ due to account memory, model routing, and UI-layer reranking—treat this surface as directional retrieval and citation monitoring.
- **`SERPAPI_KEY`**:
  - Captures real consumer **Google AI Overviews** (including `<60s` `page_token` follow-ups and `google.com/goto` redirect unwrapping), **Google AI Mode**, plus **Organic Top-10 results**, **People Also Ask**, **Related Searches**, and **SERP feature presence**.
  - When a prompt has a linked `seed_query` (e.g., `"best enterprise seo crawler tools"`), **AI Overviews & Organic Top-10** run against that realistic keyword query while **AI Mode & OpenAI Web Search** run against the full conversational buyer prompt.
- **Google Search Console API (`GOOGLE_APPLICATION_CREDENTIALS` / `GOOGLE_SERVICE_ACCOUNT_JSON`)**:
  - Unlike GSC's web UI export (which caps at 1,000 rows and splits queries from pages), the Search Console REST API (`searchAnalytics/query`) returns combined **`date × query × page`** rows (`25,000` rows per page via `startRow`, up to `100,000` rows) at `$0` API cost.

### 2. Expected Credit Usage per Scan
Be mindful of SerpApi's free tier (`100 searches/month`) before scanning large prompt lists:
- **Each tracked prompt scan consumes `2–3 SerpApi credits`**:
  - `1` credit for `engine=google` (Organic Top-10 + PAA + inline AI Overview)
  - `+1` credit *only when* Google returns an async `ai_overview.page_token` follow-up (`engine=google_ai_overview`)
  - `+1` credit for `engine=google_ai_mode`
- **Each tracked prompt scan consumes `1 OpenAI web_search call`** (~`$0.01` tool fee + input/output tokens on `OPENAI_MODEL`, default `gpt-5.4-mini`).
- **Google Search Console API & Google Autocomplete expansions cost `$0`**.

---

## 60-Second Local Quickstart

### 1. Configure `.env`
```bash
cp .env.example .env
```
Add your `OPENAI_API_KEY`, `SERPAPI_KEY`, and `GOOGLE_APPLICATION_CREDENTIALS` (or leave them blank first and click **Load Demo Project** in the UI to explore with realistic sample data at zero cost).

### 2. Start the Python API (`localhost:8000`)
```bash
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

### 3. Start the React UI (`localhost:5173`)
```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`.

---

## Setting Up the Google Search Console API (3 Minutes, Free)

1. In [Google Cloud Console](https://console.cloud.google.com/), enable the **Google Search Console API**.
2. Go to **IAM & Admin → Service Accounts → Create Service Account**, then open **Keys → Add Key → Create new key (JSON)** and save the downloaded file locally (never inside the git repo).
3. Copy the service account's `client_email` (`...@....iam.gserviceaccount.com`), open **Google Search Console → Settings → Users and permissions → Add user**, and grant **Restricted** permission on your property.
4. Set `GOOGLE_APPLICATION_CREDENTIALS=/absolute/path/to/service-account.json` in your local `.env` (or paste the raw JSON string into `GOOGLE_SERVICE_ACCOUNT_JSON` when deploying to Railway). Open **Configure Brand** in the UI—your GSC properties will populate automatically in the dropdown.

---

## Connecting via MCP (Cursor & Claude Code)

Every local or cloud instance automatically mounts a stateless Streamable HTTP **MCP server at `/mcp`** (protected by `APP_PASSWORD` when set). Add it to `~/.cursor/mcp.json` to let Cursor or Claude pull Search Console rows, inspect CTR cannibalization, and run live prompt checks directly from chat:

```json
{
  "mcpServers": {
    "seo-ai-monitor": {
      "url": "https://<your-railway-domain>.up.railway.app/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_APP_PASSWORD>"
      }
    }
  }
}
```

*(For local use without `APP_PASSWORD`, point `"url"` to `"http://localhost:8000/mcp"` and omit `"headers"`.)*

Exposed MCP tools: `sync_search_console`, `get_search_console_bridge`, `enrich_gsc_keyword_signals`, `get_seo_ai_opportunities`, `list_tracked_prompts`, `generate_prompts_from_gsc`, `run_live_prompt_check`, `get_brand_and_status`, and `configure_brand`.

---

## Deploying to the Cloud (5 Minutes)

This repo packages both the compiled React SPA and FastAPI into a **single multi-stage `Dockerfile`** (`--workers 1` for SQLite WAL + scan-job lock safety), auto-detects persistent volumes, and **fails closed** in cloud environments if `APP_PASSWORD` is omitted so you can never accidentally expose paid API keys on a public URL.

### Deploy to Railway
1. **Deploy the container** (connect the GitHub repo in Railway, or via CLI):
   ```bash
   railway init --name seo-ai-monitor-lite
   railway add --service app
   railway service link app
   railway variable set --service app \
     OPENAI_API_KEY=... \
     SERPAPI_KEY=... \
     GOOGLE_SERVICE_ACCOUNT_JSON="$(cat /path/to/service-account.json)" \
     APP_PASSWORD=choose-a-strong-passcode
   railway domain --service app --port 8000
   railway up --service app --ci -m "Initial deploy"
   ```
2. **Attach a Persistent Volume at `/data`**:
   - In the Railway UI: right-click the service → **Add Volume** → mount path `/data` (or via CLI after first deploy: `railway volume add -m /data`).
   - Railway injects `RAILWAY_VOLUME_MOUNT_PATH=/data`, and the app automatically stores `/data/monitor.db` on the persistent disk.
3. **(Optional) Enable Automated Weekly Scans**:
   - `POST /api/cron/run` syncs fresh Search Console API rows and runs your tracked prompts in a non-blocking `202 Accepted` background job (guarded by an `asyncio.Lock`), while `.github/workflows/weekly-scan.yml` polls `/api/jobs/{job_id}` until completion.
   - Add `APP_URL` and `APP_PASSWORD` to GitHub Actions repository secrets and uncomment the `schedule` cron in `.github/workflows/weekly-scan.yml`.
