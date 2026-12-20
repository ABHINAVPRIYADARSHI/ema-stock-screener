"""FastAPI surface for the scanner, universe and chart history services."""
from datetime import date, datetime, timezone
import math
import re
import threading
from typing import Literal

import pandas as pd
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from backend.config import (CORS_ORIGINS, HISTORY_BATCH_PAUSE,
                            HISTORY_BATCH_SIZE, HISTORY_DEFAULT_YEARS)
from backend.services.historical_data import PRICE_ADJUSTMENT, HistoricalData, last_completed_weekday
from backend.services.indicators import calculate_indicators
from backend.services.scanner import RANKING_MODES, run_scan
from backend.services.stock_universe import StockUniverse
from backend.storage.database import Database

app = FastAPI(
    title="EMA Crossover Scanner API",
    version="0.2.0",
    description="Daily NSE stock universe, EMA scanner results and adjusted OHLCV chart series.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)

CLASSIFICATIONS = ("VERY_CLOSE", "APPROACHING", "DEVELOPING", "CROSSED_TODAY", "RECENT_CROSSOVER")
SYMBOL_PATTERN = re.compile(r"^[A-Z0-9&-]{1,30}$")


def db() -> Database:
    return Database()


def universe() -> StockUniverse:
    return StockUniverse(db())


def historical() -> HistoricalData:
    database = db()
    return HistoricalData(database=database)


def _error(status: int, code: str, message: str):
    raise HTTPException(status, detail={"code": code, "message": message})


def _normalize_symbol(value: str) -> str:
    symbol = value.strip().upper()
    if symbol.endswith(".NS"):
        symbol = symbol[:-3]
    if not SYMBOL_PATTERN.fullmatch(symbol):
        _error(422, "invalid_symbol", "Symbol must be a valid NSE trading symbol")
    return symbol


def _known_stock(symbol: str) -> dict:
    symbol = _normalize_symbol(symbol)
    candidates = db().stocks_in_index("NIFTY500", active_only=True)
    candidates += db().stocks_in_index("NIFTY200", active_only=True)
    stock = next((row for row in candidates if row["symbol"] == symbol), None)
    if stock is None:
        _error(404, "symbol_not_found", f"{symbol} is not in an active supported stock universe")
    return stock


def _load_history(symbol: str) -> tuple[str, pd.DataFrame, dict]:
    stock = _known_stock(symbol)
    try:
        frame = historical().get(stock["symbol"])
    except Exception as exc:
        _error(503, "history_unavailable", f"Historical data unavailable for {stock['symbol']}: {exc}")
    frame = frame.loc[pd.to_datetime(frame.index, errors="coerce").date <= last_completed_weekday()]
    return stock["symbol"], frame, stock


def _json_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _history_series(frame: pd.DataFrame) -> list[dict]:
    rows = []
    for timestamp, row in frame.iterrows():
        item = {"time": timestamp.date().isoformat()}
        for key in ("Open", "High", "Low", "Close", "Volume"):
            if key in row:
                item[key.lower()] = _json_number(row[key])
        rows.append(item)
    return rows


def _indicator_series(frame: pd.DataFrame) -> list[dict]:
    calculated = calculate_indicators(frame)
    mapping = {
        "EMA9": "ema9", "EMA21": "ema21", "MACD": "macd", "MACD_signal": "macd_signal",
        "MACD_histogram": "macd_histogram", "RSI14": "rsi14", "EMA_gap_pct": "gap_pct",
        "EMA_gap_change": "gap_change", "EMA_gap_change_3d": "gap_change_3d",
        "EMA_gap_change_5d": "gap_change_5d",
    }
    rows = []
    for timestamp, row in calculated.iterrows():
        rows.append({"time": timestamp.date().isoformat(), **{key: _json_number(row[source]) for source, key in mapping.items()}})
    return rows


def _paginate(items: list[dict], page: int, page_size: int) -> dict:
    total = len(items)
    start = (page - 1) * page_size
    return {"items": items[start:start + page_size], "page": page, "page_size": page_size,
            "total": total, "pages": math.ceil(total / page_size) if total else 0}


@app.get("/api/health", summary="Health check", tags=["health"])
def health_check():
    """Confirm the API process and its SQLite connection are available."""
    try:
        with db().connect() as connection:
            connection.execute("SELECT 1").fetchone()
    except Exception as exc:
        _error(503, "database_unavailable", f"SQLite is unavailable: {exc}")
    return {"status": "ok", "service": "ema-crossover-scanner"}


@app.get("/api/stocks", summary="List stocks", tags=["stocks"])
def list_stocks(
    index: Literal["NIFTY200", "NIFTY500"] = "NIFTY500",
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
    search: str | None = Query(None, max_length=100),
):
    """List active constituents with pagination and optional symbol/name search."""
    items = universe().list(index_name=index)
    if search:
        term = search.casefold()
        items = [row for row in items if term in row["symbol"].casefold() or term in row.get("name", "").casefold()]
    result = _paginate(items, page, page_size)
    result.update({"index": index, "count": result["total"]})
    return result


@app.get("/api/scanner/results", summary="Get scanner results", tags=["scanner"])
def scan_results(
    classification: Literal["VERY_CLOSE", "APPROACHING", "DEVELOPING", "CROSSED_TODAY", "RECENT_CROSSOVER"] | None = None,
    rsi_min: float | None = Query(None, ge=0, le=100), rsi_max: float | None = Query(None, ge=0, le=100),
    macd_bullish: bool | None = None, macd_min: float | None = None, macd_max: float | None = None,
    ema_gap_min: float | None = None, ema_gap_max: float | None = None,
    sort_by: Literal["gap", "convergence", "symbol", "name", "classification", "gap_pct", "gap_change", "close", "ema9", "ema21", "macd", "macd_histogram", "rsi"] = "gap",
    order: Literal["asc", "desc"] | None = None,
    search: str | None = Query(None, max_length=100), page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    category: str | None = Query(None, include_in_schema=False),
):
    """Filter and page the most recent successful scanner run. MACD/RSI filters are optional."""
    if rsi_min is not None and rsi_max is not None and rsi_min > rsi_max:
        _error(422, "invalid_range", "rsi_min must be less than or equal to rsi_max")
    if macd_min is not None and macd_max is not None and macd_min > macd_max:
        _error(422, "invalid_range", "macd_min must be less than or equal to macd_max")
    if ema_gap_min is not None and ema_gap_max is not None and ema_gap_min > ema_gap_max:
        _error(422, "invalid_range", "ema_gap_min must be less than or equal to ema_gap_max")
    database = db()
    run, items = database.results()
    items = items or []
    streaks = database.symbol_streaks()
    for row in items:
        row["streak_days"] = streaks.get(row.get("symbol", ""), 1)
    summary = {
        "matches": len(items),
        "approaching": sum(1 for row in items if (row.get("classification") or row.get("category", "")).upper() in ("APPROACHING", "DEVELOPING")),
        "very_close": sum(1 for row in items if (row.get("classification") or row.get("category", "")).upper() == "VERY_CLOSE"),
        "fresh_crossovers": sum(1 for row in items if (row.get("classification") or row.get("category", "")).upper() in ("CROSSED_TODAY", "RECENT_CROSSOVER")),
    }
    if category and classification:
        _error(422, "conflicting_filters", "Use classification or category, not both")
    legacy_categories = {"bullish_today":"CROSSED_TODAY", "recent_bullish_crossover":"RECENT_CROSSOVER"}
    selected_classification = classification or (legacy_categories.get(category.casefold(), category.upper()) if category else None)
    if selected_classification:
        if selected_classification not in CLASSIFICATIONS:
            _error(422, "invalid_classification", f"classification must be one of: {', '.join(CLASSIFICATIONS)}")
        items = [row for row in items if (row.get("classification") or row.get("category", "")).upper() == selected_classification]
    if search:
        term = search.casefold()
        items = [row for row in items if term in row.get("symbol", "").casefold() or term in row.get("name", "").casefold()]
    if rsi_min is not None:
        items = [row for row in items if _json_number(row.get("rsi14", row.get("rsi"))) is not None and _json_number(row.get("rsi14", row.get("rsi"))) >= rsi_min]
    if rsi_max is not None:
        items = [row for row in items if _json_number(row.get("rsi14", row.get("rsi"))) is not None and _json_number(row.get("rsi14", row.get("rsi"))) <= rsi_max]
    if macd_bullish is not None:
        selected = []
        for row in items:
            macd, signal = _json_number(row.get("macd")), _json_number(row.get("macd_signal"))
            if macd is not None and signal is not None and (macd > signal) == macd_bullish:
                selected.append(row)
        items = selected
    if macd_min is not None:
        items = [row for row in items if _json_number(row.get("macd")) is not None and _json_number(row.get("macd")) >= macd_min]
    if macd_max is not None:
        items = [row for row in items if _json_number(row.get("macd")) is not None and _json_number(row.get("macd")) <= macd_max]
    if ema_gap_min is not None:
        items = [row for row in items if _json_number(row.get("gap_pct")) is not None and _json_number(row.get("gap_pct")) >= ema_gap_min]
    if ema_gap_max is not None:
        items = [row for row in items if _json_number(row.get("gap_pct")) is not None and _json_number(row.get("gap_pct")) <= ema_gap_max]

    alias_sort = {"gap_pct":"gap", "gap_change":"gap_change_1d"}
    effective_sort = alias_sort.get(sort_by, sort_by)
    resolved_order = order or ("desc" if effective_sort in ("convergence", "gap_change_1d") else "asc")
    if effective_sort in ("symbol", "name", "classification"):
        key_name = "name" if effective_sort == "name" else effective_sort
        items.sort(key=lambda row: row.get(key_name, "").casefold(), reverse=resolved_order == "desc")
    else:
        def sort_value(row):
            if effective_sort == "gap":
                value = _json_number(row.get("gap_pct"))
                return abs(value) if value is not None else None
            if effective_sort == "convergence":
                value = _json_number(row.get("gap_change_3d"))
                return value if value is not None else _json_number(row.get("gap_change"))
            numeric_key = {"gap_change_1d":"gap_change", "macd_histogram":"macd_histogram", "rsi":"rsi14"}.get(effective_sort, effective_sort)
            if numeric_key == "rsi" and row.get("rsi14") is None:
                numeric_key = "rsi"
            if numeric_key == "close":
                numeric_key = "latest_price"
            if numeric_key == "gap_change":
                return _json_number(row.get(numeric_key))
            return _json_number(row.get(numeric_key))
        present = [row for row in items if sort_value(row) is not None]
        absent = [row for row in items if sort_value(row) is None]
        present.sort(key=sort_value, reverse=resolved_order == "desc")
        items = present + absent
    result = _paginate(items, page, page_size)
    result.update({"count": result["total"], "scan": run, "summary": summary, "sort_by": sort_by, "order": resolved_order})
    return result


@app.get("/api/scanner/status", summary="Scanner status", tags=["scanner"])
def scan_status():
    """Return current state and the most recent successful scan timestamp."""
    status = db().status()
    last_run, results = db().results()
    status["last_successful_run_id"] = last_run.get("id") if last_run else None
    status["last_successful_match_count"] = len(results)
    return status


def _run_reserved(run_id: int, index: str, rank_by: str):
    database = db()
    try:
        run_scan(database, StockUniverse(database), HistoricalData(database=database), run_id=run_id,
                 index_name=index, rank_by=rank_by)
    except Exception as exc:
        database.finish_run(run_id, [], str(exc))


@app.post("/api/scanner/run", status_code=202, summary="Trigger a scanner run", tags=["scanner"])
def trigger_scan(
    background: BackgroundTasks,
    index: Literal["NIFTY200", "NIFTY500"] = "NIFTY200",
    rank_by: Literal["smallest_gap", "strongest_convergence", "macd_confirmation", "rsi"] = "smallest_gap",
):
    """Reserve and queue one scan. Returns 409 when another scan is already active."""
    database = db()
    try:
        run_id = database.begin_run()
    except RuntimeError as exc:
        raise HTTPException(409, detail={"code": "scan_already_running", "message": str(exc)}) from exc
    background.add_task(_run_reserved, run_id, index, rank_by)
    return {"run_id": run_id, "status": "running", "index": index, "rank_by": rank_by}


_history_lock = threading.Lock()
_history_state: dict = {
    "status": "idle",
    "index": None,
    "started_at": None,
    "finished_at": None,
    "requested": 0,
    "status_counts": {},
    "error": None,
}


def _run_history_update(index: str, force: bool):
    try:
        database = db()
        members = database.stocks_in_index(index, active_only=True)
        results = historical().update_universe(
            members,
            batch_size=HISTORY_BATCH_SIZE,
            pause_seconds=HISTORY_BATCH_PAUSE,
            years=HISTORY_DEFAULT_YEARS,
            force=force,
        )
        counts: dict[str, int] = {}
        for item in results:
            key = item["status"]
            counts[key] = counts.get(key, 0) + 1
        with _history_lock:
            _history_state.update({
                "status": "success",
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "requested": len(members),
                "status_counts": counts,
                "error": None,
            })
    except Exception as exc:
        with _history_lock:
            _history_state.update({
                "status": "failed",
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "error": str(exc),
            })


@app.get("/api/history/status", summary="Historical data update status", tags=["history"])
def history_update_status():
    """Return current or most recent historical data update status."""
    with _history_lock:
        return dict(_history_state)


@app.post("/api/history/update", status_code=202, summary="Trigger historical data update", tags=["history"])
def trigger_history_update(
    background: BackgroundTasks,
    index: Literal["NIFTY200", "NIFTY500"] = "NIFTY200",
    force: bool = False,
):
    """Queue a background historical OHLCV update for the selected index."""
    members = db().stocks_in_index(index, active_only=True)
    if not members:
        raise HTTPException(
            409,
            detail={
                "code": "universe_empty",
                "message": f"No {index} members in SQLite; refresh the stock universe before updating history",
            },
        )
    with _history_lock:
        if _history_state["status"] == "running":
            raise HTTPException(
                409,
                detail={"code": "history_update_already_running", "message": "Historical data update is already running"},
            )
        _history_state.update({
            "status": "running",
            "index": index,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
            "requested": len(members),
            "status_counts": {},
            "error": None,
        })
    background.add_task(_run_history_update, index, force)
    return {"status": "running", "index": index, "requested": len(members)}


@app.get("/api/stocks/{symbol}", summary="Get stock metadata", tags=["stocks"])
def stock_detail(symbol: str):
    """Return stock metadata and latest cached indicator summary when available."""
    stock = _known_stock(symbol)
    latest = None
    history_error = None
    try:
        frame = historical().get(stock["symbol"])
        frame = frame.loc[pd.to_datetime(frame.index, errors="coerce").date <= last_completed_weekday()]
        if not frame.empty:
            calculated = calculate_indicators(frame)
            row = calculated.iloc[-1]
            latest = {
                "time": calculated.index[-1].date().isoformat(),
                "latest_price": _json_number(row.get("Close")), "close": _json_number(row.get("Close")),
                "ema9": _json_number(row.get("EMA9")), "ema21": _json_number(row.get("EMA21")),
                "gap_pct": _json_number(row.get("EMA_gap_pct")), "gap_change": _json_number(row.get("EMA_gap_change")),
                "gap_change_3d": _json_number(row.get("EMA_gap_change_3d")), "gap_change_5d": _json_number(row.get("EMA_gap_change_5d")),
                "ema9_slope": _json_number(row.get("EMA9_slope_pct")), "ema21_slope": _json_number(row.get("EMA21_slope_pct")),
                "macd": _json_number(row.get("MACD")), "macd_signal": _json_number(row.get("MACD_signal")),
                "macd_histogram": _json_number(row.get("MACD_histogram")),
                "rsi14": _json_number(row.get("RSI14")), "volume": _json_number(row.get("Volume")),
                "average_volume": _json_number(row.get("AverageVolume20")),
            }
    except Exception as exc:
        history_error = str(exc)
    return {**stock, "latest": latest, "history_error": history_error, "price_adjustment": PRICE_ADJUSTMENT}


def _validate_dates(start: date | None, end: date | None):
    if start and end and start > end:
        _error(422, "invalid_date_range", "start must be on or before end")


def _slice_dates(frame: pd.DataFrame, start: date | None, end: date | None):
    if start:
        frame = frame.loc[frame.index.date >= start]
    if end:
        frame = frame.loc[frame.index.date <= end]
    return frame


def _resample_ohlcv(frame: pd.DataFrame, interval: str) -> pd.DataFrame:
    if interval == "1d" or frame.empty:
        return frame
    ordered = frame.sort_index()
    if interval == "1w":
        iso = ordered.index.isocalendar()
        groups = [iso.year, iso.week]
    elif interval == "1mo":
        groups = [ordered.index.year, ordered.index.month]
    else:
        _error(422, "invalid_interval", "interval must be one of: 1d, 1w, 1mo")
    agg = ordered.groupby(groups, sort=True).agg({
        "Open": "first",
        "High": "max",
        "Low": "min",
        "Close": "last",
        "Volume": "sum",
    })
    last_dates = ordered.index.to_series().groupby(groups, sort=True).max()
    agg.index = pd.DatetimeIndex(last_dates.values)
    return agg.dropna(subset=["Open", "High", "Low", "Close"])


@app.get("/api/stocks/{symbol}/history", summary="Get OHLCV series", tags=["stocks"])
def stock_history(
    symbol: str,
    start: date | None = None,
    end: date | None = None,
    interval: Literal["1d", "1w", "1mo"] = "1d",
):
    """Return chart-friendly candles with ``time/open/high/low/close/volume`` fields."""
    _validate_dates(start, end)
    normalized, frame, _stock = _load_history(symbol)
    frame = _resample_ohlcv(_slice_dates(frame, start, end), interval)
    series = _history_series(frame)
    return {"symbol": normalized, "interval": interval, "price_adjustment": PRICE_ADJUSTMENT,
            "count": len(series), "series": series, "items": series}


@app.get("/api/stocks/{symbol}/indicators", summary="Get indicator series", tags=["stocks"])
def stock_indicators(
    symbol: str,
    start: date | None = None,
    end: date | None = None,
    interval: Literal["1d", "1w", "1mo"] = "1d",
):
    """Return chart-friendly EMA, MACD, RSI and gap series from the shared indicator engine."""
    _validate_dates(start, end)
    normalized, frame, _stock = _load_history(symbol)
    frame = _resample_ohlcv(_slice_dates(frame, start, end), interval)
    series = _indicator_series(frame)
    return {"symbol": normalized, "interval": interval, "count": len(series), "series": series, "items": series}
