# SEO + AI Prompt Monitor (Lite)

A local-first, cloud-ready SEO & AI Search monitoring tool designed to be cloned, understood, and extended in minutes.

It connects **3 live AI search surfaces** (**Google AI Overviews**, **Google AI Mode**, and **OpenAI Web Search** as an API proxy for ChatGPT Search) directly to **Google Search Console** (`query` + `page` clicks, impressions, CTR, and impression-weighted position) and **free SERP keyword signals** (Organic Top-10 rank, People Also Ask, Related Searches, SERP feature flags, and Google Autocomplete expansions).

---

## API Keys, Credit Math & Important Methodology Caveats

### 1. Two API Keys Power All Three Surfaces
- **`OPENAI_API_KEY`**:
  - Runs web-grounded prompts via the OpenAI Responses API (`tools=[{"type": "web_search"}]`), capturing inline `url_citation` links **and** the hidden `web_search_call` **fan-out queries** the model executed.
  - Embeds top Search Console queries, prompts, and fan-out strings into SQLite (`text-embedding-3-small`) for semantic matching, and powers 1-click GSC-to-Prompt synthesis.
  - **API-vs-UI Caveat**: OpenAI's Responses API `web_search` tool is an official API proxy, *not* a headless scrape of consumer ChatGPT. Consumer ChatGPT UI answers can differ due to account memory, model routing, and UI-layer reranking—treat this surface as directional retrieval and citation monitoring.
- **`SERPAPI_KEY`**:
  - Captures real consumer **Google AI Overviews** (including `<60s` `page_token` follow-ups and `google.com/goto` redirect unwrapping), **Google AI Mode**, plus **Organic Top-10 results**, **People Also Ask**, **Related Searches**, and **SERP feature presence**.
  - When a prompt has a linked `seed_query` (e.g., `"best enterprise seo crawler tools"`), **AI Overviews & Organic Top-10** run against that realistic keyword query while **AI Mode & OpenAI Web Search** run against the full conversational buyer prompt.

### 2. Expected Credit Usage per Scan
Be mindful of SerpApi's free tier (`100 searches/month`) before scanning large prompt lists:
- **Each tracked prompt scan consumes `2–3 SerpApi credits`**:
  - `1` credit for `engine=google` (Organic Top-10 + PAA + inline AI Overview)
  - `+1` credit *only when* Google returns an async `ai_overview.page_token` follow-up (`engine=google_ai_overview`)
  - `+1` credit for `engine=google_ai_mode`
- **Each tracked prompt scan consumes `1 OpenAI web_search call`** (~`$0.01` tool fee + input/output tokens on `OPENAI_MODEL`, default `gpt-5.4-mini`).
- **Google Autocomplete expansions cost `$0`** (fetched from Google's public suggest endpoint, falling back to SerpApi only if blocked).

---

## 60-Second Local Quickstart

### 1. Configure `.env`
```bash
cp .env.example .env
```
Add your `OPENAI_API_KEY` and `SERPAPI_KEY` (or leave them blank first and click **Load Demo Project** in the UI to explore with realistic sample data at zero cost).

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

## Search Console Data Modes (CSV, Native ZIP, or Live API)

Google Search Console exports data in two very different shapes, and this tool handles both honestly:

1. **Combined `date,query,page` CSV or Live GSC API Sync (Full Feature Mode)**
   - **Live GSC API**: Connect `GOOGLE_APPLICATION_CREDENTIALS` (or `GOOGLE_SERVICE_ACCOUNT_JSON` in the cloud) to paginate up to `100,000` `date × query × page` rows (`25,000` per page via `startRow`).
   - **Combined CSV**: Upload any Search Console API / Looker / BigQuery export containing `date,query,page,clicks,impressions,ctr,position` (like `sample_data/sample_gsc_export.csv`).
   - Unlocks **all** bridges, including query-to-page attribution and **position-controlled CTR cannibalization** (`>= 20%` CTR drop with `>= 100` impressions per period and `<= 1.5` impression-weighted position slip).

2. **Native Search Console UI `.zip` Export (Aggregate Snapshot Mode)**
   - GSC's web UI **Export -> Download CSV** produces separate aggregate `Queries.csv` (no page/date) and `Pages.csv` (no query/date) files.
   - Uploading that `.zip` stores a clean **Aggregate Snapshot** (replacing prior snapshots on re-upload so metrics never double-count): `Queries.csv` powers the **Query & Fan-Out Bridge**, and `Pages.csv` powers the **Landing Page Citation Bridge**, while the UI notes that period-over-period CTR deltas require multi-date data.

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
     APP_PASSWORD=choose-a-strong-passcode
   railway domain --service app --port 8000
   railway up --service app --ci -m "Initial deploy"
   ```
2. **Attach a Persistent Volume at `/data`**:
   - In the Railway UI: right-click the service -> **Add Volume** -> mount path `/data` (or via CLI after first deploy: `railway volume add -m /data`).
   - Railway injects `RAILWAY_VOLUME_MOUNT_PATH=/data`, and the app automatically stores `/data/monitor.db` on the persistent disk.
3. **(Optional) Enable Automated Weekly Scans**:
   - `POST /api/cron/run` starts a non-blocking `202 Accepted` background job (guarded by an `asyncio.Lock`) and `.github/workflows/weekly-scan.yml` polls `/api/jobs/{job_id}` until completion.
   - Add `APP_URL` and `APP_PASSWORD` to GitHub Actions repository secrets and uncomment the `schedule` cron in `.github/workflows/weekly-scan.yml`.
