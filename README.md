# NIFTY 500 EMA Crossover Scanner

Personal daily stock research dashboard. The scanner uses adjusted daily OHLCV from yfinance and saves history as per-symbol Parquet plus scan metadata/results in SQLite. It is a research tool, not a trading system.

## Backend

Python 3.10+ is supported. Create a virtual environment, install `requirements.txt`, set the environment variables shown in `.env.example`, then start the API with `uvicorn backend.main:app --reload`. Run a scheduled scan as a separate process with `python -m backend.scripts.run_scanner`.

Refresh the official NIFTY 500 or NIFTY 200 members with `python -m backend.scripts.refresh_universe refresh --index NIFTY200`; inspect with `python -m backend.scripts.refresh_universe inspect --index NIFTY200`. NIFTY 500 is the default. Each index has its own source URL, fallback CSV and minimum accepted row count, configurable via `.env.example` variables. The official NSE sources are the [NIFTY 500 constituent CSV](https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv) and [NIFTY 200 constituent CSV](https://nsearchives.nseindia.com/content/indices/ind_nifty200list.csv), linked by the [official NSE index pages](https://www.nseindia.in/static/products-services/indices-nifty500-index) and [NIFTY 200 page](https://www.nseindia.in/static/products-services/indices-nifty200-index).

Constituents are stored in SQLite with NSE symbol, company name, derived Yahoo symbol, sector/industry when present, active status and last-updated date. Symbols are converted to `SYMBOL.NS`. Duplicate rows are merged; malformed symbols and unsupported exchanges are recorded in `universe_rejections`. Successful changes create immutable dated member snapshots; removed constituents remain in SQLite with `active=0`. If refresh fails or the source returns too few valid rows, the service uses its last-known-good SQLite universe, then the configured fallback CSV. The CSV file is a recovery source, not the primary store; the repository keeps it empty rather than shipping a hardcoded constituent list.

Yahoo ticker availability is not probed during universe refresh. This milestone only normalizes ticker notation and records malformed source symbols; price fetching and provider availability checks are deliberately deferred. The API reads active members from SQLite.

The historical service uses `yfinance` daily bars with `auto_adjust=True`, which adjusts OHLC prices for splits and dividends; this is the convention used by the scanner and chart endpoints. It starts with about 365 calendar days, saves one Parquet file per symbol, and stores range, row count, provider status, errors and update timestamps in SQLite. Incremental refresh begins at the last cached date to pick up revisions, but avoids another request when the cached dataset is current for the session. It excludes the current day's bar until after 18:00 IST and does not fill missing candles. Rows with invalid prices/volume are dropped and counted. Downloads run sequentially in configurable batches; yfinance failures use bounded exponential retries. The completeness inspector reports date coverage and potential gaps over four calendar days (which may include exchange holidays).

To prepare NIFTY 200 membership, run `python -m backend.scripts.refresh_universe refresh --index NIFTY200`. Smoke-test two symbols with `python -m backend.scripts.historical_data update --symbols RELIANCE,TCS --batch-size 2`; then inspect with `python -m backend.scripts.historical_data inspect --all-datasets`. To update a small slice of the index use `python -m backend.scripts.historical_data update --index NIFTY200 --limit 2`. The full update command omits `--limit`; it is not run automatically. `SCANNER_HISTORY_BATCH_SIZE`, `SCANNER_HISTORY_BATCH_PAUSE_SECONDS`, `SCANNER_HISTORY_YEARS`, `YFINANCE_RETRIES` and `YFINANCE_RETRY_DELAY_SECONDS` control volume and retry behavior.

`SCANNER_API_KEY` enables bearer-token authentication on API routes when set. `CORS_ORIGINS` should contain only the deployed frontend origin in production. Never put the API key in a `VITE_` variable: Vite embeds those values in the public browser bundle. For a production deployment, place the backend key in a backend-only secret and use an authenticated proxy/session design for browser access.

## FastAPI endpoints

FastAPI publishes interactive Swagger docs at `/docs` and the OpenAPI schema at `/openapi.json`. The API exposes `/api/health`, paginated `/api/stocks` and `/api/scanner/results`, `/api/scanner/status`, and `POST /api/scanner/run`. Stock detail, daily chart candles and indicator series are available at `/api/stocks/{symbol}`, `/history`, and `/indicators` respectively. Scanner results accept classification, RSI range, MACD bullish/value and EMA gap filters, plus pagination and sorting by gap, convergence or symbol. History and indicator series use ISO date `time` values and the same adjusted-price convention as the backend. Set `CORS_ORIGINS` to a comma-separated allowlist of frontend origins.

## Frontend

The React + Vite app lives in `frontend/`. From that folder, run `npm install` and `npm run dev`. Copy `frontend/.env.example` to `frontend/.env` and set `VITE_API_BASE_URL` to the API origin. The dashboard supports search, category filtering, MACD/RSI filters, sorting, scan status and manual scan requests. Stock detail pages include daily candles, EMA overlays, MACD and RSI panels via TradingView Lightweight Charts.

## Indicator calculations

All modules use the single implementation in `backend/services/indicators.py`. It returns a sorted copy of the input OHLCV frame and appends a stable indicator column set; original OHLCV values are preserved. Input history uses the adjusted OHLC convention described above.

- EMA: recursive EMA seeded with the first close in each uninterrupted segment (`adjust=False`). EMA9/EMA21 and MACD's EMA12/EMA26 are hidden until a full respective span of consecutive valid closes is available. The MACD signal is hidden until nine valid MACD values are available.
- MACD: EMA(12) − EMA(26), signal EMA(9), histogram MACD − signal.
- RSI(14): classic Wilder smoothing. The first average gain/loss is the simple mean of the first 14 close-to-close changes; later values use Wilder's `(previous × 13 + current) / 14` update. A fully flat segment returns 50; gain-only and loss-only segments return 100 and 0.
- Missing/non-numeric/non-finite closes stay unchanged in the input column and reset indicator warm-up. Indicator values are NaN until each method's warm-up completes again. Insufficient data produces the same output columns with NaN values.
- Gap: `(EMA9 − EMA21) / EMA21 × 100`; narrowing means today's gap is greater than yesterday's gap while EMA9 remains below EMA21 and is rising.
- Crossover: previous EMA9 ≤ EMA21 and current EMA9 > EMA21; a positive cross up to three completed sessions old is reported as recent.

## EMA crossover scanner

Run a daily scan after refreshing the target index and updating its history: `python -m backend.scripts.run_scanner --index NIFTY200 --rank-by smallest_gap`. Use `--limit 2` for a small run. The index is configurable (`NIFTY200` or `NIFTY500`) and defaults to NIFTY200; threshold overrides are available as CLI arguments or `SCAN_VERY_CLOSE_PCT`, `SCAN_APPROACHING_PCT`, `SCAN_DEVELOPING_PCT`, and `SCAN_RECENT_SESSIONS`.

Each match gets one classification. `CROSSED_TODAY` wins for a cross on the newest completed candle; `RECENT_CROSSOVER` means the most recent cross was bullish and one to three completed sessions old. Otherwise, below-EMA9 candidates with a narrowing negative gap are split into `VERY_CLOSE` (absolute gap ≤ 0.25%), `APPROACHING` (> 0.25% and ≤ 0.50%), or `DEVELOPING` (> 0.50% and ≤ 1.00%). An intervening bearish cross cancels the recent bullish label. MACD and RSI are saved as confirmation information and never gate eligibility.

`--rank-by` accepts `smallest_gap` (absolute EMA gap ascending), `strongest_convergence` (three-session gap improvement descending, then one-session improvement), `macd_confirmation` (bullish MACD first, then histogram), or `rsi` (RSI ascending). These modes rank all matches; they do not filter them. Each run and its ranked results are saved in SQLite, preserving earlier scan history.

Run calculation and storage tests with `python -m pytest`.
