# SEO + AI Prompt Monitor (Lite)

A local-first, cloud-ready SEO & AI Search monitoring tool you can clone and run in a few minutes, with an optional human-grading loop for checking the parts an LLM decides.

It connects **3 live AI search surfaces** (**Google AI Overviews**, **Google AI Mode**, and **OpenAI Web Search** as an API proxy for ChatGPT Search) directly to the **Google Search Console API** (`date × query × page` clicks, impressions, CTR, and impression-weighted position) and **SERP keyword signals** (Organic Top-10 rank, People Also Ask, Related Searches, SERP feature flags, and Google Autocomplete expansions).

---

## API Keys, Credit Math & Important Methodology Caveats

### 1. Three Integrations Power Everything
- **`OPENAI_API_KEY`**:
  - Runs web-grounded prompts via the OpenAI Responses API (`tools=[{"type": "web_search"}]`), capturing inline `url_citation` links **and** the hidden `web_search_call` **fan-out queries** the model executed.
  - Embeds every Search Console query (up to 20,000 by impressions), prompts, and fan-out strings into SQLite (`text-embedding-3-small`) for semantic matching, and powers 1-click GSC-to-Prompt synthesis.
  - Runs the **framing judge**: for each answer that mentions your brand, an LLM labels how it frames you. Each answer is judged `JUDGE_PASSES` times (default 3) at temperature 0 and the majority label is kept, because a single pass does not always give the same label twice. The vote split is stored with the run.
  - **API-vs-UI Caveat**: OpenAI's Responses API `web_search` tool is an official API proxy, *not* a headless scrape of consumer ChatGPT. Consumer ChatGPT UI answers can differ due to account memory, model routing, and UI-layer reranking—treat this surface as directional retrieval and citation monitoring.
- **`SERPAPI_KEY`**:
  - Captures real consumer **Google AI Overviews** (including `<60s` `page_token` follow-ups and `google.com/goto` redirect unwrapping), **Google AI Mode**, plus **Organic Top-10 results**, **People Also Ask**, **Related Searches**, and **SERP feature presence**.
  - When a prompt has a linked `seed_query` (e.g., `"best enterprise seo crawler tools"`), **AI Overviews & Organic Top-10** run against that realistic keyword query while **AI Mode & OpenAI Web Search** run against the full conversational buyer prompt.
- **Google Search Console API (`GOOGLE_APPLICATION_CREDENTIALS` / `GOOGLE_SERVICE_ACCOUNT_JSON`)**:
  - Unlike GSC's web UI export (which caps at 1,000 rows and splits queries from pages), the Search Console REST API (`searchAnalytics/query`) returns combined **`date × query × page`** rows (`25,000` rows per page via `startRow`, up to `100,000` rows) at `$0` API cost.
  - Each sync makes two pulls. The `date × query × page` rows drive everything about a page. Those rows are aggregated by page, so a search that showed two of your URLs counts once for each; adding them up per query overstates impressions and understates CTR. A second `date × query` pull (aggregated by property, also up to `100,000` rows) supplies the query-level clicks, impressions, CTR and position, matching what the Search Console Queries report shows.
  - The property-level rows are used only when they cover the whole comparison window. If a database already holds by-page rows from before this pull existed, a shorter sync covers just the recent days, so query totals stay on the by-page rows (`gsc_query_metrics_source: "page_rows"` in `/api/status`) until a sync reaches back to the window's start date (`gsc_comparison_window.start` in `/api/status`): 28 days for a 14-against-14 window, 56 for 28 against 28.
  - **Comparison window**: every total and period-over-period figure covers the most recent N days against the N days before, anchored on the latest synced date. N is half the synced span, capped at 28, and a whole number of weeks once there are two weeks on each side. A first 28-day sync compares 14 days with 14; with 56 or more days stored it compares 28 with 28 and stops growing. Older rows stay in the database but are not counted.

### 2. Expected Credit Usage per Scan
Be mindful of SerpApi's free tier (`250 searches/month` at the time of writing; check [serpapi.com/pricing](https://serpapi.com/pricing)) before scanning large prompt lists:
- **Each tracked prompt scan consumes `2–3 SerpApi credits`**:
  - `1` credit for `engine=google` (Organic Top-10 + PAA + inline AI Overview)
  - `+1` credit *only when* Google returns an async `ai_overview.page_token` follow-up (`engine=google_ai_overview`)
  - `+1` credit for `engine=google_ai_mode`
- **Each tracked prompt scan consumes `1 OpenAI web_search call`** (~`$0.01` tool fee + input/output tokens on `OPENAI_MODEL`, default `gpt-5.4-mini`).
- **Each answer that mentions your brand consumes `JUDGE_PASSES` small judge calls** (default 3, on `JUDGE_MODEL`, default `gpt-5.4-mini`, capped at 160 output tokens each).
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

## Grading the Judge and the Matcher (W&B Weave Optional)

Two things in this tool are decided by something other than a rule, and both can be wrong:

- **Framing**: the LLM judge's label for how an answer frames your brand (`recommended_leader`, `viable_alternative`, `neutral_mention`, `negative_caveat`).
- **Bridge matches**: whether a prompt or fan-out query really belongs with a Search Console query (`same_intent`, `related_but_broad`, `wrong_intent`).

You grade them, and **a person's grade is treated as correct**:

- A framing grade replaces the judge's label wherever the app shows or counts framing. The judge's label and its vote split stay visible next to it.
- A `wrong_intent` grade removes that link immediately. A domain re-categorization updates every stored citation of that domain.
- Undoing a grade undoes its effect.

### What works without Weave
Everything above. Grading in Tabs 1 and 2, calibration, versions and rollback all run from SQLite with no W&B account.

### What Weave adds
With `WANDB_API_KEY`, `WANDB_ENTITY` and `WANDB_PROJECT` set, each judgment and bridge match is logged as a [W&B Weave](https://wandb.ai/site/weave/) trace (`seo_monitor.judge_surface_answer`, `seo_monitor.match_search_bridge`). Grades made in the app are pushed to Weave as annotations, grades made in the Weave UI are pulled into the app at the next calibration, and each calibration is logged as Weave Evaluations you can compare side by side.

### Calibration
**Run Calibration** (Tab 3) scores the active judge and matcher against your grades, then proposes changes and adopts each one only if it measurably helps:

- **Judge examples (few-shots)** are learned only once at least **6 answers** are graded. Every second graded answer is held out; examples come from the rest. The active judge is scored twice on the held-out answers, and the gap between those two scores is the judge's own run-to-run noise. New examples are adopted only if they beat the active judge by more than that gap and by at least one answer. Otherwise the result is reported as `inconclusive` or `regressed` and the examples are recorded but not used.
- **Bridge thresholds** are re-tuned only with at least **12** `same_intent`/`wrong_intent` grades (3 of each), tuned on one half and scored on the other. They are adopted when they do not score worse on the held-out half.
- If the grades give no reason to change a setting, nothing changes and **no version is created**. The agreement scores are still reported.
- Every adopted change is a new version; **Rollback** restores any earlier version's thresholds and examples. Your individual grades are not part of a version and stay until you undo them.

A run in which the judge failed (and the rule-based fallback answered) is refused rather than reported.

### Agent suggestions
Grades submitted by an agent over MCP (`submit_weave_feedback`) are stored as suggestions (`source = mcp`). They are listed in Tab 3 but change nothing, are not sent to Weave, are never used for calibration, and cannot replace a grade a person has made. Grading the same item yourself, in the app or in the Weave UI, replaces the suggestion with exactly what you entered: nothing the agent suggested (framing, note or domain correction) is carried over into your grade. Suggestions are also left out of `get_weave_disagreements`, which lists only what a person graded.

---

## Connecting via MCP (Cursor & Claude Code)

Every local or cloud instance automatically mounts a stateless Streamable HTTP **MCP server at `/mcp`** (protected by `APP_PASSWORD` when set). Add it to `~/.cursor/mcp.json` to let Cursor or Claude pull Search Console rows, inspect CTR cannibalization, and run live prompt checks directly from chat:

```json
{
  "mcpServers": {
    "seo-ai-monitor": {
      "url": "https://<your-railway-domain>.up.railway.app/mcp",
      "headers": {
        "Authorization": "Bearer ${env:SEO_MONITOR_PASSWORD}"
      }
    }
  }
}
```

*(For local use without `APP_PASSWORD`, point `"url"` to `"http://localhost:8000/mcp"` and omit `"headers"`.)*

Set `SEO_MONITOR_PASSWORD` in the environment Cursor runs in, so the password stays out of the config file. Restart Cursor after setting it. If the header arrives unresolved, confirm Cursor inherits the variable from your shell profile.

The 15 MCP tools:

| Reads only | Spends API credits | Changes stored data |
|---|---|---|
| `get_brand_and_status`, `get_search_console_bridge`, `get_seo_ai_opportunities`, `list_tracked_prompts`, `get_weave_state`, `get_weave_disagreements` | `sync_search_console` (free API, OpenAI embeddings), `enrich_gsc_keyword_signals` (SerpApi), `run_live_prompt_check` (SerpApi + OpenAI), `generate_prompts_from_gsc` (OpenAI), `run_weave_calibration` (OpenAI judge calls) | `configure_brand`, `bulk_add_prompts`, `generate_prompts_from_gsc` (saves prompts), `run_weave_calibration` (may adopt a new version), `rollback_weave_calibration`, `submit_weave_feedback` (suggestion only, see above) |

Keep tool approval on in your client for the middle and right columns. Overriding the calibration gate (force-promote) is only available in the app, not over MCP.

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
