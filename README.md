<div align="center">

<img src="docs/logo.svg" alt="SignalForge AI logo" width="96" height="96" />

# SignalForge AI

**News in, scored stock signals out, and an honest record of how they actually performed.**

[![Live demo](https://img.shields.io/badge/demo-signal--forge--ai.vercel.app-2a78d6?style=for-the-badge&logo=vercel&logoColor=white)](https://signal-forge-ai.vercel.app)
[![API docs](https://img.shields.io/badge/API-OpenAPI%20docs-6250d6?style=for-the-badge&logo=fastapi&logoColor=white)](https://signalforge-api-92bs.onrender.com/docs)

[![CI](https://github.com/olegicks/SignalForge-AI/actions/workflows/ci.yml/badge.svg)](https://github.com/olegicks/SignalForge-AI/actions/workflows/ci.yml)
[![Daily pipeline](https://github.com/olegicks/SignalForge-AI/actions/workflows/daily.yml/badge.svg)](https://github.com/olegicks/SignalForge-AI/actions/workflows/daily.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776ab?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React_19-20232a?logo=react&logoColor=61dafb)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169e1?logo=postgresql&logoColor=white)
![OpenAI](https://img.shields.io/badge/OpenAI-Structured_Outputs-412991?logo=openai&logoColor=white)

[**Live demo**](https://signal-forge-ai.vercel.app) · [API docs](https://signalforge-api-92bs.onrender.com/docs) · [How it works](#how-it-works) · [Ask the news](#how-rag-works) · [Track record](#how-the-track-record-works) · [Results](#results-so-far) · [Run it yourself](#local-setup)

</div>

---

SignalForge AI is a small, production-style **AI research pipeline**. Every weekday it:

1. collects prices and fresh headlines for a watchlist of 25 stocks,
2. has an LLM turn that unstructured news into a **structured, scored signal**: bullish, bearish or neutral, with a score, risk, confidence, reasoning and sources,
3. stores everything in PostgreSQL,
4. **checks every signal 7 and 30 days later** against real prices to build a public track record.

It runs entirely on free tiers. A full daily run of 25 tickers costs about **$0.004** in OpenAI usage. The point is to show how an AI pipeline is built *and operated*: scheduled runs, validation, logging, cost control and measurable results.

> [!NOTE]
> The live demo's API runs on Render's free tier and sleeps when idle. The first visit can take up to a minute while it wakes up; the dashboard shows a "Waking up the server…" state and loads by itself.

<p align="center">
  <a href="https://signal-forge-ai.vercel.app">
    <img src="docs/screenshots/overview.png" alt="SignalForge AI dashboard: last pipeline run and the latest LLM-scored signals" width="900" />
  </a>
</p>

## Highlights

| | |
|---|---|
| 🧠 **Structured LLM output** | OpenAI Structured Outputs parsed straight into Pydantic models. No free-text parsing. |
| 🔢 **The model never invents numbers** | Every price and percentage comes from yfinance. The model cites news by item number, so it can't make up a link either. |
| 🛡️ **Validation after the model** | Out-of-range scores and confidences are clamped, unknown sources are dropped, lists are trimmed. |
| 📈 **Honest track record** | Each signal is scored against the first real close 7 and 30 days later, **and against SPY over the same days**. Hit rates are shown next to an "always bullish" baseline and broken down by confidence bucket. |
| 💬 **Ask the news (RAG)** | Ask a question and get an answer built only from stored news and signals: pgvector retrieval, numbered sources with similarity scores, and an honest "not enough data" when the evidence isn't there. |
| 🔁 **Day-over-day view** | The overview shows how each score moved since the previous signal (▲2, ▼1, "was bearish") and filters by signal type. |
| ⏰ **Runs itself** | Orchestrated by GitHub Actions or a self-hosted **n8n** workflow (`ORCHESTRATOR`), with one run per trading date guaranteed by a database lock, so the two can never double-write. |
| 🧱 **Fails gracefully** | Each ticker is isolated. Network calls retry with backoff. A run ends as `success`, `partial` or `failed`. |
| 💸 **Cost-aware** | Token usage and the estimated cost of every run are logged and shown on the dashboard. Tickers with no news skip the LLM. |
| 🔬 **Honest evaluation** | An offline walk-forward replay compares strategy versions against chance, always-outperform and a momentum baseline, with day-clustered confidence intervals ([docs/evaluation.md](docs/evaluation.md)). |
| ✅ **Tested** | 180 pytest tests against a real Postgres, with yfinance, RSS and OpenAI mocked. CI runs ruff, pytest and the frontend build. |

## How it works

```mermaid
flowchart LR
    subgraph GH["GitHub Actions · weekdays 05:17 UTC"]
        P["pipeline.run"]
    end
    YF["yfinance<br/>prices + Ticker.news"] --> P
    GN["Google News RSS"] --> P
    P -- "numbered news + price metrics" --> LLM["OpenAI<br/>Structured Outputs"]
    LLM -- "SignalResult (Pydantic)" --> P
    P -- "validate · upsert" --> DB[("PostgreSQL<br/>Neon")]
    P -- "evaluate 7d / 30d" --> DB
    DB --> API["FastAPI<br/>Render"]
    API --> WEB["React dashboard<br/>Vercel"]
```

`python -m pipeline.run` does the following. Each ticker is processed in isolation, so one failure never stops the run.

1. **Start a run.** A `pipeline_runs` row is created with status `running`.
2. **Load the watchlist.** `backend/watchlist.yaml` is read: US tech, European large caps through their US listings, and some non-tech names, capped by `MAX_TICKERS_PER_RUN`.
3. **For each ticker:**
   - **Prices and features** (yfinance, retried with backoff), from completed sessions only: 1/5/30-day returns, returns relative to SPY and a sector ETF, 20-day volatility, a volume z-score, distance from the 20/50-day averages, and days to/since earnings. All computed in code; the model never supplies numbers. About 90 days of closes are kept for the chart.
   - **News**: Yahoo Finance and Google News RSS (plus any items the orchestrator fetched) are merged. Only items published **before the close the outcome is measured from** are kept (newer news would be look-ahead), only items naming the company, an alias or its ticker, near-duplicates are dropped, at most `MAX_NEWS_PER_TICKER` remain, and the signal records exactly which items it was given.
   - **Analyze** (prompt v2): the model classifies every numbered item (event type, new vs already priced in, impact), then gives the direction of the return **in excess of SPY** and a probability of outperforming over 7 and 30 days, citing items by number. Neutral only when the evidence is balanced. The probability is calibrated walk-forward once enough outcomes have matured. With no relevant news the model is skipped.
   - **Validate**: `score` is clamped to 1–10 and `confidence` to 0–1, unknown sources are dropped, lists are trimmed.
   - **Save**: the signal is upserted on (`ticker`, `as_of_date`), so re-running on the same day never creates duplicates.
4. **Embed**: news items and signal explanations without a vector are embedded in batches for "Ask the news" (signals again if a re-run changed their text). Tokens and cost are logged; a failure here never fails the run.
5. **Evaluate**: outcomes are filled in for past signals (see below).
6. **Finish.** The run is marked `success`, `partial` or `failed`, with token totals, the estimated cost and any errors. The process exits non-zero only on `failed`.

| CLI flag | Effect |
|---|---|
| `--tickers AAPL,MSFT` | Run a subset (tickers not in the watchlist get a default news query) |
| `--dry-run` | Do everything but write nothing to the database; print a JSON report |
| `--no-llm` | Collect prices and news only |
| `--evaluate-only` | Only fill in 7d/30d outcomes (combine with `--dry-run` to preview) |
| `--embed-only` | Only embed news and signals that have no vector yet (backfill; `--dry-run` just counts) |

## How RAG works

```mermaid
flowchart LR
    Q["Question<br/>(+ optional ticker)"] --> E["Embed<br/>text-embedding-3-small"]
    E --> R[("pgvector HNSW<br/>news + signals")]
    R -- "top-k ≥ threshold" --> C{"anything<br/>relevant?"}
    C -- no --> N["Not enough data"]
    C -- yes --> L["LLM, structured output<br/>numbered items, no URLs"]
    L --> G{"grounded?<br/>valid source_ids"}
    G -- no --> N
    G -- yes --> A["Answer + numbered sources<br/>with similarity scores"]
```

Every stored news item (title and summary) and every signal explanation is embedded by the daily pipeline into a 512-dimension vector in Postgres (pgvector, HNSW index, cosine distance). `POST /ask` embeds the question, retrieves the `RAG_TOP_K` closest items (optionally for one ticker) and drops anything below `RAG_MIN_SIMILARITY`. On real data, relevant items scored 0.44–0.70 and an off-topic question 0.18 at most. The surviving items go to the model **numbered and without URLs**; the model returns `{answer, source_ids, sufficient_evidence}` through Structured Outputs, and the code maps the numbers back to sources, the same pattern as the signal analyzer. Unknown numbers are dropped. If nothing relevant is retrieved, the model says the evidence is insufficient, or no valid source is cited, the API returns "not enough data in the news database" instead of guessing.

Costs are capped: questions are limited to 300 characters, each client IP to `ASK_RATE_LIMIT_PER_MINUTE` (5) per minute (the IP comes from Cloudflare's `CF-Connecting-IP`, which Render's edge sets and clients can't forge; a forged `X-Forwarded-For` doesn't dodge it), and the whole API to `ASK_DAILY_LIMIT` (200) questions per UTC day, counted in the database. A typical answer costs about $0.0001–0.0002. Only metadata is logged (hashed IP, ticker, tokens, cost), never the question text.

## API

Read-only except `POST /ask`. Interactive docs: [`/docs`](https://signalforge-api-92bs.onrender.com/docs).

| Endpoint | Returns |
|---|---|
| `GET /health` | Status and whether the database is reachable |
| `GET /runs?limit=20` | Recent pipeline runs with tokens and estimated cost |
| `GET /signals/latest?limit=25&sort=score` | The latest day's signals, each with its previous signal |
| `GET /signals?ticker=&from=&to=` | Signal history |
| `GET /tickers/{ticker}` | Signal history, recent news and ~90 days of closes |
| `GET /stats/track-record` | Hit rates (absolute, vs SPY, baseline), returns by signal type, confidence buckets |
| `POST /ask` | `{question, ticker?}` → `{answer, sources[{id, kind, title, url, source, published_at, ticker, similarity}], sufficient_evidence, retrieved_count, tokens, est_cost_usd}`; 422 for invalid input, 429 when a limit is hit, 503 if not configured |

## How the track record works

- For every signal at least 7 (or 30) calendar days old without an outcome, the evaluator takes the **first available close on or after** `as_of_date + 7` (or `+ 30`). It uses one batched yfinance download per run.
- Only closes from before the current day count, so a partial intraday price is never used.
- Return = `close_N / price_at_signal − 1`.
- A **bullish** signal *hits* if the return is above 0. A **bearish** signal hits if it is below 0. **Neutral** signals have no direction and are left out of hit rates, though their average return is still shown.
- **Benchmark.** SPY's return over the same window is stored next to every outcome: from its last close before the signal date, which matches `price_at_signal`, to the same target close. This gives:
  - **excess return**, the stock's return minus SPY's;
  - a **relative hit rate**: a bullish call hits if it beat SPY, a bearish call if it lagged SPY;
  - an **"always bullish" baseline**: how often any stock simply went up. A hit rate means little unless it beats this.
- **Hit rate by chance.** A random bullish call hits as often as stocks rose in that period, a random bearish call as often as they fell. Each signal type is shown next to that rate, and the overall hit rate next to what random calls with the same bullish/bearish mix would score.
- **Confidence intervals.** Hit rates come with a 95% Wilson interval, so a small sample can't pass for a result.
- **One count per price window.** Every signal stores `price_date`, the session whose close it starts from. A weekend signal and the next Monday's both start from Friday's close and end at the same target close, so they measure one price move; only the newer one is counted, and the dashboard marks the other "not counted".
- `/stats/track-record` returns all of the above for both horizons, plus average return and excess return by signal type, and hit rates by confidence bucket (0–0.4, 0.4–0.7, 0.7–1.0). If confidence means anything, the higher buckets should hit more often.

## Results so far

The honest summary, from the offline walk-forward evaluation in [docs/evaluation.md](docs/evaluation.md). It covers 650 seven-day windows from Nov 2 to Dec 9, 2026, scoring calls on the return **in excess of SPY**, with 95% intervals that resample whole days. The final test window (from Nov 23) was never used to choose anything.

| Strategy | 7-day hit rate, test window | 7-day, all windows | 30-day |
|---|---|---|---|
| **Momentum** (back last month's relative winners) | **53.8%** | **56.7%** (50.7–62.3%) | 64.4% |
| LLM, prompt v1 (news partly after the close) | 49.5% | 54.4% | 65.7% |
| LLM, prompt v2 (news before the close only) | 47.3% | 50.7% | 52.6% |
| Ensemble (v2 + momentum, walk-forward) | 53.8% | 51.3% | – |
| Chance (same call mix) | ≈ 50% | ≈ 50% | ≈ 51% |

**No LLM strategy beats a free momentum rule, and the honest one (v2) shows no skill at all.** On the test window v2 is 6.5 points worse than momentum (CI −11.8 to −1.1, significant), and its probabilities barely improve on always saying 50% (Brier 0.259 vs 0.250). v1 looked better because it tracks momentum and saw news published after the close it was scored from: limited to earlier news, the same model's 30-day hit rate drops from 66% to 53%. The ensemble only ties momentum, so it isn't shipped. v2 stays the live prompt because it removes that look-ahead, not because it predicts better. Two-thirds of free RSS headlines turned out to be noise.

The live [Track record](https://signal-forge-ai.vercel.app/track-record) page shows the same metric per strategy version, with coverage, the momentum baseline on the same calls, Brier scores and a calibration table.

## Orchestration with n8n

The daily run can be orchestrated by a self-hosted [n8n](https://n8n.io) instead of the GitHub Actions cron. n8n only sequences the work; the testable logic stays in Python behind small internal endpoints.

```mermaid
flowchart LR
    S["Schedule<br/>weekdays 07:15 Vienna"] --> R["POST /internal/runs<br/>(409 = already ran)"]
    R --> W["GET /internal/watchlist"]
    W --> L{{"Split in batches<br/>1 ticker"}}
    L --> N["RSS Read<br/>Google News"] --> SC["POST .../tickers/{t}/score"] --> V["Code: validate response"] --> T["Wait 2 s"] --> L
    L -- done --> E["POST /internal/evaluate"] --> EM["POST /internal/embed"] --> F["POST .../finish<br/>status, counts, tokens, cost"]
    X["Error workflow"] --> FA["POST /internal/runs/fail-latest"] --> A["Telegram / email alert"]
```

- **Internal API** (`/internal/*`): every call needs `Authorization: Bearer <INTERNAL_API_TOKEN>`. Without a token configured, the endpoints answer 503; they are never open by accident.
- **One run per trading date.** Claiming a run takes a Postgres advisory lock and relies on a partial unique index, so n8n and the GitHub Action can never double-write. A failed date can be claimed again. A retried ticker replaces its earlier result instead of counting twice.
- **The workflows** live in [`n8n/workflows/`](n8n/workflows) and are generated by [`n8n/build_workflows.py`](n8n/build_workflows.py). Tests check them for dangling connections, endpoints that don't exist, and secrets.

<!-- Screenshot placeholder: add docs/screenshots/n8n-workflow.png and uncomment.
![n8n daily workflow](docs/screenshots/n8n-workflow.png)
-->

<details>
<summary><b>Run n8n locally, import the workflows, switch the flag</b></summary>

1. Create a token and give it to the API: set `INTERNAL_API_TOKEN` in `backend/.env` (local) or on Render.

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. Configure and start n8n (Docker Desktop):

   ```powershell
   Copy-Item n8n\.env.example n8n\.env      # set N8N_DB_PASSWORD, N8N_ENCRYPTION_KEY, SIGNALFORGE_API_URL
   docker compose -f docker-compose.n8n.yml --env-file n8n/.env up -d
   ```

   Then open http://localhost:5678 and create the owner account.

3. Import both workflows (the error handler first, so the daily workflow's error setting resolves):

   ```powershell
   docker compose -f docker-compose.n8n.yml exec n8n n8n import:workflow --input=/workflows/error-handler.json
   docker compose -f docker-compose.n8n.yml exec n8n n8n import:workflow --input=/workflows/daily-pipeline.json
   ```

4. Create credentials in n8n (Credentials → New):
   - **Header Auth**, named `SignalForge internal API`: Name `Authorization`, Value `Bearer <INTERNAL_API_TOKEN>`.
   - Optional for alerts: **Telegram API** (`Telegram bot`) or **SMTP** (`SMTP alerts`), and set `ALERT_CHANNEL`, `TELEGRAM_CHAT_ID` or the email addresses in `n8n/.env`.

   Open each HTTP node once to select the credential, then test with **Run manually**.
5. Switch over: set the repository variable `ORCHESTRATOR=n8n` (GitHub → Settings → Secrets and variables → Actions → Variables) and activate the n8n workflow. The scheduled GitHub job then stands down; a manual GitHub run still works, and the run lock stops the two from overlapping. Set it back to `github` (or delete it) to return.

</details>

## Tech stack

| Layer | Choice |
|---|---|
| Language | Python 3.12 |
| Data | `yfinance` (prices, `Ticker.news`), Google News RSS via `feedparser` |
| LLM | OpenAI Python SDK, Structured Outputs (Responses API) parsed into Pydantic; model set by `OPENAI_MODEL` (currently `gpt-6-luna`) |
| Validation & config | Pydantic v2, `pydantic-settings` |
| Database | PostgreSQL on Neon, SQLAlchemy 2, Alembic, `psycopg` 3 |
| API | FastAPI + Uvicorn on Render (free), read-only |
| Frontend | React 19, Vite, TypeScript, Recharts on Vercel; light and dark themes |
| Scheduling & CI | GitHub Actions |
| Quality | `ruff`, `pytest` |

## Project layout

```
backend/
  app/            FastAPI app (main.py, api/routes.py, schemas.py, stats.py)
  core/           config.py, db.py, models.py
  pipeline/       run.py (CLI), collectors/, analyzer/, evaluate.py, storage.py
  alembic/        migrations
  tests/
frontend/         React + Vite + TS dashboard
.github/workflows daily.yml, ci.yml
render.yaml       Render blueprint for the API
```

## Local setup

You need Python 3.12, Node 22 and a PostgreSQL database; a free Neon project works for development too. Tests need a **separate, disposable** database, because the suite drops and recreates its schema.

<details>
<summary><b>Windows (PowerShell)</b></summary>

If PowerShell refuses to run `Activate.ps1` or `npm` ("running scripts is disabled"), allow local scripts for your user once:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Backend:

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env      # then edit .env
alembic upgrade head
python -m pipeline.run --no-llm --tickers AAPL,MSFT   # collect data, no OpenAI cost
uvicorn app.main:app --reload    # http://localhost:8000/docs
```

Tests and lint (with `TEST_DATABASE_URL` set in `.env`):

```powershell
ruff check . ; ruff format --check . ; pytest
```

Frontend (in a second terminal):

```powershell
cd frontend
npm install
Copy-Item .env.example .env.local    # VITE_API_URL=http://localhost:8000
npm run dev                          # http://localhost:5173
```

A quick local Postgres for tests, if Docker Desktop is running:

```powershell
docker run --name signalforge-pg -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=signalforge_test -p 5432:5432 -d postgres:16
# TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/signalforge_test
```

</details>

<details>
<summary><b>macOS / Linux</b></summary>

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env             # then edit .env
alembic upgrade head
python -m pipeline.run --no-llm --tickers AAPL,MSFT
uvicorn app.main:app --reload

# in another terminal
cd frontend && npm install && cp .env.example .env.local && npm run dev
```

</details>

<details>
<summary><b>Environment variables</b></summary>

Backend (`backend/.env`, GitHub secrets or variables, Render):

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | — | Postgres URL. Neon's `postgresql://…` works as is, even with quotes or a `psql '…'` wrapper |
| `TEST_DATABASE_URL` | — | Disposable database for `pytest` (tests are skipped without it) |
| `OPENAI_API_KEY` | — | OpenAI key (pipeline only, never needed by the API) |
| `OPENAI_MODEL` | — | Model name; nothing is hardcoded |
| `OPENAI_REASONING_EFFORT` | empty | Only for reasoning models, e.g. `none` for `gpt-6-luna`, so reasoning doesn't eat the output cap |
| `OPENAI_PRICE_INPUT_PER_1M` | `0` | USD per 1M input tokens, for the cost estimate |
| `OPENAI_PRICE_OUTPUT_PER_1M` | `0` | USD per 1M output tokens |
| `MAX_NEWS_PER_TICKER` | `8` | News items sent to the model per ticker |
| `NEWS_LOOKBACK_HOURS` | `48` | News age limit |
| `MAX_TICKERS_PER_RUN` | `30` | Watchlist cap |
| `LLM_MAX_OUTPUT_TOKENS` | `400` | Output token cap per call |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated allowed frontend origins |
| `ANALYZER_PROVIDER` | `openai` | Which analyzer class to use (one switch for future providers) |
| `OPENAI_EMBEDDING_MODEL` | empty | Embedding model, e.g. `text-embedding-3-small`; empty disables embedding and `/ask` |
| `EMBEDDING_DIM` | `512` | Vector size, fixed in the database by migration 0003 |
| `OPENAI_EMBEDDING_PRICE_PER_1M` | `0` | USD per 1M embedding tokens, for cost estimates |
| `EMBEDDING_BATCH_SIZE` | `100` | Texts per embeddings request |
| `RAG_TOP_K` | `8` | Items retrieved per question |
| `RAG_MIN_SIMILARITY` | `0.30` | Cosine similarity below which items are dropped |
| `ASK_MAX_OUTPUT_TOKENS` | `500` | Output cap for an answer |
| `ASK_RATE_LIMIT_PER_MINUTE` | `5` | `/ask` calls per client IP per minute |
| `ASK_DAILY_LIMIT` | `200` | `/ask` calls per UTC day for the whole API |
| `LOG_LEVEL` | `INFO` | `DEBUG` also prints full tracebacks for failed tickers |

Frontend: `VITE_API_URL`, the public URL of the API.

</details>

<details>
<summary><b>Deployment: Neon → GitHub → Render → Vercel</b></summary>

**1. Neon (database).** Create a free project at neon.tech and copy the connection string (`postgresql://…?sslmode=require`). Optionally create a second branch for tests.

**2. GitHub secrets.**
1. Push the repository.
2. Under **Settings → Secrets and variables → Actions**, add `DATABASE_URL`, `OPENAI_API_KEY` and `OPENAI_MODEL`.
3. Optionally add `OPENAI_PRICE_INPUT_PER_1M`, `OPENAI_PRICE_OUTPUT_PER_1M`, `OPENAI_REASONING_EFFORT`, and for "Ask the news" `OPENAI_EMBEDDING_MODEL`, `EMBEDDING_DIM` and `OPENAI_EMBEDDING_PRICE_PER_1M`, as variables or secrets.
4. Start the first run with **Actions → Daily pipeline → Run workflow**. It runs `alembic upgrade head` first, so the schema is created automatically.

**3. Render (API).** Choose **New → Blueprint** and pick the repository; `render.yaml` creates one free web service with `rootDir: backend`. Set `DATABASE_URL` and `CORS_ORIGINS` (your Vercel URL, no trailing slash). For "Ask the news" also set `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_REASONING_EFFORT`, `OPENAI_EMBEDDING_MODEL` and the price variables; without them `/ask` answers 503 and the rest of the API works as before. Then check `/health` and `/docs`.

**4. Vercel (frontend).** Import the repository and set the **Root Directory** to `frontend` (`vercel.json` adds the SPA rewrite). Add `VITE_API_URL=https://<service>.onrender.com` and deploy. Finally, add the Vercel URL to `CORS_ORIGINS` on Render.

</details>

## Cost notes

- **Hosting is free:** Neon, Render and Vercel free tiers, plus GitHub Actions minutes. Render's health check uses `/`, which doesn't touch the database, so Neon can suspend when idle.
- **LLM usage is tiny:** the first full production run (25 tickers, `gpt-6-luna`) used 19,303 input and 3,769 output tokens, **$0.0038** in total. That's under **$0.10 a month** on weekdays.
- **Embeddings are nearly free:** backfilling 395 news items and 50 signals used 13,827 tokens, **$0.0003**. Vectors are 512-dimensional to stay well inside Neon's free storage.
- **Ask the news** answers cost about $0.0001–0.0002 each, and the daily cap of 200 questions bounds the worst case at roughly $0.04 a day.
- Every run stores `input_tokens`, `output_tokens` and `est_cost_usd`, and the dashboard shows the latest cost.
- Hard caps: `MAX_TICKERS_PER_RUN`, `MAX_NEWS_PER_TICKER`, `LLM_MAX_OUTPUT_TOKENS`, and a 20-minute workflow timeout.

## Limitations

- GitHub runs scheduled jobs late on the free tier, by 7 to 17 hours so far, sometimes after midnight UTC, which once put two runs on one date. Prices only ever use completed sessions, and the run lock now refuses a second run for a trading date. n8n's scheduler doesn't have this delay.
- yfinance is unofficial and can break or rate-limit. Calls are retried and failures are isolated per ticker. Yahoo's news feed is sometimes empty, so Google News carries most of the load.
- Headlines and short summaries are a thin signal; full articles are not read.
- Google News links are redirect URLs. An article relevant to two tickers is stored once, under the first.
- Returns are simple price returns: no dividends, and no adjustment for splits between the signal and its evaluation.
- With a small sample and a short history, hit rates stay noisy for a long time.

## Future work

- More data sources: SEC filings, earnings calendars, analyst rating changes.
- X/Twitter sentiment via Grok, as a second analyzer behind `ANALYZER_PROVIDER`.
- Startup and small-cap screening beyond a fixed watchlist.
- Per-sector breakdowns and more benchmarks (e.g. a sector ETF per ticker).
- Hybrid retrieval (keyword + vector) and recency weighting for "Ask the news".

## Disclaimer

SignalForge AI is a research and portfolio prototype and **not investment advice**. Signals are generated automatically by a language model from a small sample of public headlines and can be wrong, incomplete or out of date. Past hit rates say nothing reliable about future results. Do not make financial decisions based on this project.
