# SEO + AI Prompt Monitor (Lite)

A local-first, cloud-ready SEO & AI Search monitoring tool designed to be cloned, understood, and extended in minutes.

It connects **3 live AI search surfaces** (**Google AI Overviews**, **Google AI Mode**, and **ChatGPT Web Search**) directly to **Google Search Console** (`query` + `page` clicks, impressions, CTR, and position) and **free SERP keyword signals** (Organic Top-10 rank, People Also Ask, Related Searches, SERP feature flags, and Google Autocomplete expansions).

### Why Only 2 API Keys?
- **`OPENAI_API_KEY`**: Runs live web-grounded ChatGPT prompts via the OpenAI Responses API (`tools=[{"type": "web_search"}]`), capturing cited URLs **and** the hidden `web_search_call` **fan-out queries** ChatGPT actually executed. Also powers 1-click GSC-to-Prompt synthesis and optional semantic query matching.
- **`SERPAPI_KEY`**: Captures real consumer **Google AI Overviews** (including `<60s` `page_token` follow-ups and `google.com/goto` redirect unwrapping), **Google AI Mode**, plus **Organic Top-10 results**, **People Also Ask**, **Related Searches**, and **SERP feature presence** from the exact same SERP call.
- **SQLite Everywhere**: Stores locally in `backend/data/monitor.db`, and persists in the cloud by mounting a single volume—no Postgres, no `pgvector`, no queues, no OAuth boilerplate.

---

## 60-Second Local Quickstart

### 1. Configure `.env`
```bash
cp .env.example .env
```
Add your `OPENAI_API_KEY` and `SERPAPI_KEY` (or leave them blank first and click **Load Demo Project** in the UI to explore with realistic sample data).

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

## Deploying to the Cloud (5 Minutes)

When moving a vibe-coded local tool to a shareable cloud URL, three traps usually bite people:
1. **Two-host CORS pain** (deploying React and FastAPI separately).
2. **Ephemeral disks** wiping SQLite on every deploy.
3. **Unprotected public URLs** letting anyone burn your OpenAI and SerpApi credits.

This repo solves all three out of the box with a **single multi-stage `Dockerfile`** (FastAPI serves the compiled React SPA directly), **automatic volume detection**, and a **single-env-var passcode gate (`APP_PASSWORD`)**.

### Option 1: Deploy to Railway (Recommended)
1. **Push this repo to GitHub** (or deploy via the Railway CLI with `railway init --name seo-ai-monitor-lite && railway up`).
2. **Attach a Persistent Volume** on the Railway service (e.g., mounted at `/data`). Railway automatically injects `RAILWAY_VOLUME_MOUNT_PATH`, and the app automatically stores `monitor.db` on that volume so history survives every deploy.
3. **Set Environment Variables** on the service:
   - `OPENAI_API_KEY=...`
   - `SERPAPI_KEY=...`
   - `APP_PASSWORD=choose-a-team-passcode` *(locks the UI & API so strangers cannot spend your API credits)*
   - *(Optional, for live GSC API sync)* `GOOGLE_SERVICE_ACCOUNT_JSON={...raw or base64 service account json...}`
4. **Generate a Public Domain** in Railway (`Settings -> Networking -> Generate Domain`, or `railway domain`). Both the React UI and `/api/*` are live on that single HTTPS URL—zero CORS configuration needed.

*(Works identically on **Fly.io** or **Render**: deploy the root `Dockerfile`, mount a persistent disk at `/data`, set `SQLITE_PATH=/data/monitor.db`, and set `APP_PASSWORD`.)*

### Automating Weekly Cloud Scans (No Queue Infrastructure Needed)
You don't need Celery, Redis, or Inngest to run weekly checks in the cloud. The backend exposes a passcode-protected webhook (`POST /api/cron/run`) that syncs the latest 28 days of Search Console data and runs all tracked prompts across AI Overviews, AI Mode, and ChatGPT:

1. In your GitHub repo **Settings -> Secrets and variables -> Actions**, add `APP_URL` (your Railway HTTPS URL) and `APP_PASSWORD`.
2. Uncomment the `schedule` lines in `.github/workflows/weekly-scan.yml` (or trigger it anytime from the **Actions** tab, or via Railway Cron / `cron-job.org`).

---

## What It Connects (The 3 Tabs)

1. **Prompt Monitor (`AI Overviews` · `AI Mode` · `ChatGPT`)**
   - Track buyer discovery, comparison, and evaluation prompts across all three surfaces side-by-side.
   - Click any prompt to inspect full answers, categorized citations (`owned`, `competitor`, `ugc_community`, `review_directory`, `editorial`), your Organic Top-10 position on that query, and **ChatGPT's hidden search fan-out queries**.

2. **Search Console & SERP Keyword Bridge**
   - **Query & Fan-Out Bridge**: Matches ChatGPT's behind-the-scenes search strings and tracked prompts to your Search Console queries (via exact + lightweight embedding cosine/token similarity).
   - **Page Bridge**: Joins `canonical_url` across GSC landing pages and AI citations so you see `Clicks`, `Impressions`, `CTR`, and `Avg Position` right next to AI citation counts across AI Overviews, AI Mode, and ChatGPT.
   - **SERP Keyword Signals**: Enriches any GSC query with live Organic Top-10 rank, AI Overview presence, People Also Ask questions, Related Searches, SERP features, and Google Autocomplete modifiers.
   - **1-Click Prompt Synthesis**: Generates natural buyer prompts straight from your top or CTR-dropping GSC queries + PAA questions.

3. **Opportunities & Data Sync**
   - **AIO Zero-Click CTR Cannibalization**: Flags GSC queries where impressions held steady or rose period-over-period while CTR dropped `>= 20%`.
   - **Striking-Distance Fan-Out Lifts**: Surfaces GSC keywords ranking in positions `3.2–22` that ChatGPT is actively searching behind the scenes.
   - **High-SEO / Zero-AI-Citation Pages**: Highlights high-impression organic pages that AI surfaces skip in favor of competitors or Reddit.
   - **Frictionless GSC Import**: Upload a CSV/ZIP export (`sample_data/sample_gsc_export.csv` included), or connect a Google Service Account for 1-click live Search Console API pulls.
