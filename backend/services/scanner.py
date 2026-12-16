"""Daily EMA crossover scanner built on the shared indicator and data services."""
from dataclasses import dataclass
from datetime import datetime
import math
import os
from zoneinfo import ZoneInfo

import pandas as pd

from backend.services.historical_data import HistoricalData, last_completed_weekday
from backend.services.indicators import calculate_indicators
from backend.services.stock_universe import StockUniverse
from backend.storage.database import Database

MARKET_TZ = ZoneInfo("Asia/Kolkata")
RANKING_MODES = ("smallest_gap", "strongest_convergence", "macd_confirmation", "rsi")


@dataclass(frozen=True)
class ScanConfig:
    very_close_pct: float = float(os.getenv("SCAN_VERY_CLOSE_PCT", "0.25"))
    approaching_pct: float = float(os.getenv("SCAN_APPROACHING_PCT", "0.50"))
    developing_pct: float = float(os.getenv("SCAN_DEVELOPING_PCT", "1.00"))
    recent_sessions: int = int(os.getenv("SCAN_RECENT_SESSIONS", "3"))
    index_name: str = os.getenv("SCANNER_INDEX", "NIFTY200").upper().replace(" ", "")

    def __post_init__(self):
        if not (0 < self.very_close_pct < self.approaching_pct < self.developing_pct):
            raise ValueError("Gap thresholds must satisfy 0 < very_close < approaching < developing")
        if self.recent_sessions < 1:
            raise ValueError("recent_sessions must be at least 1")
        if self.index_name not in ("NIFTY200", "NIFTY500"):
            raise ValueError("index_name must be NIFTY200 or NIFTY500")


def _number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def classify(frame: pd.DataFrame, config: ScanConfig = ScanConfig()) -> str | None:
    """Return one mutually exclusive signal for a frame already processed by the indicator engine."""
    needed = {"EMA9", "EMA21", "EMA_gap_pct", "EMA_gap_change"}
    if not needed.issubset(frame.columns) or len(frame) < 2:
        return None
    current = frame.iloc[-1]
    if any(_number(current.get(key)) is None for key in ("EMA9", "EMA21", "EMA_gap_pct")):
        return None

    # The most recent cross direction wins, so an intervening bearish cross cannot
    # leave a contradictory recent-bullish label on a stock now below EMA21.
    ema9, ema21 = pd.to_numeric(frame["EMA9"], errors="coerce"), pd.to_numeric(frame["EMA21"], errors="coerce")
    bullish = (ema9.shift(1) <= ema21.shift(1)) & (ema9 > ema21)
    bearish = (ema9.shift(1) >= ema21.shift(1)) & (ema9 < ema21)
    last_cross = None
    for position in range(1, len(frame)):
        if bool(bullish.iloc[position]):
            last_cross = ("bullish", position)
        elif bool(bearish.iloc[position]):
            last_cross = ("bearish", position)
    if last_cross and last_cross[0] == "bullish":
        age = len(frame) - 1 - last_cross[1]
        if age == 0:
            return "CROSSED_TODAY"
        if 1 <= age <= config.recent_sessions:
            return "RECENT_CROSSOVER"

    gap = _number(current["EMA_gap_pct"])
    previous_gap = _number(frame.iloc[-2].get("EMA_gap_pct"))
    gap_change = _number(current.get("EMA_gap_change"))
    below = float(current["EMA9"]) < float(current["EMA21"])
    narrowing = gap_change is not None and gap_change > 0
    if below and gap < 0 and narrowing:
        magnitude = abs(gap)
        if magnitude <= config.very_close_pct:
            return "VERY_CLOSE"
        if magnitude <= config.approaching_pct:
            return "APPROACHING"
        if magnitude <= config.developing_pct:
            return "DEVELOPING"
    return None


def scan_symbol(symbol: str, name: str, history: pd.DataFrame,
                config: ScanConfig = ScanConfig(), now: datetime | None = None) -> dict | None:
    """Calculate all scan fields through the shared indicator engine and classify one stock."""
    if history is None or history.empty or "Close" not in history.columns:
        return None
    cutoff = last_completed_weekday(now)
    dates = pd.to_datetime(history.index, errors="coerce")
    daily = history.loc[(~dates.isna()) & (dates.date <= cutoff)]
    if daily.empty:
        return None
    indicators = calculate_indicators(daily)
    classification = classify(indicators, config)
    if classification is None:
        return None
    latest = indicators.iloc[-1]
    candle_date = indicators.index[-1].date().isoformat()
    gap = _number(latest.get("EMA_gap_pct"))
    prior_gap = _number(indicators.iloc[-2].get("EMA_gap_pct"))
    gap_change = gap - prior_gap if gap is not None and prior_gap is not None else None
    return {
        "scan_date": candle_date, "candle_date": candle_date, "symbol": symbol.upper(), "name": name,
        "latest_price": _number(latest.get("Close")), "close": _number(latest.get("Close")),
        "ema9": _number(latest.get("EMA9")), "ema21": _number(latest.get("EMA21")),
        "gap_pct": gap, "gap_change": gap_change,
        "gap_change_3d": _number(latest.get("EMA_gap_change_3d")),
        "gap_change_5d": _number(latest.get("EMA_gap_change_5d")),
        "ema9_slope": _number(latest.get("EMA9_slope_pct")),
        "ema21_slope": _number(latest.get("EMA21_slope_pct")),
        "macd": _number(latest.get("MACD")), "macd_signal": _number(latest.get("MACD_signal")),
        "macd_histogram": _number(latest.get("MACD_histogram")),
        "rsi": _number(latest.get("RSI14")), "rsi14": _number(latest.get("RSI14")),
        "volume": _number(latest.get("Volume")), "average_volume": _number(latest.get("AverageVolume20")),
        "classification": classification, "category": classification,
    }


def rank_results(results: list[dict], mode: str = "smallest_gap") -> list[dict]:
    """Rank scan rows; MACD and RSI are ranking context, never scan filters."""
    if mode not in RANKING_MODES:
        raise ValueError(f"rank mode must be one of: {', '.join(RANKING_MODES)}")

    def val(row, key, fallback=None):
        number = _number(row.get(key))
        return fallback if number is None else number

    if mode == "smallest_gap":
        key = lambda row: (abs(val(row, "gap_pct", math.inf)), -(val(row, "gap_change", -math.inf)), row.get("symbol", ""))
    elif mode == "strongest_convergence":
        key = lambda row: (-val(row, "gap_change_3d", val(row, "gap_change", -math.inf)), abs(val(row, "gap_pct", math.inf)), row.get("symbol", ""))
    elif mode == "macd_confirmation":
        key = lambda row: (-(val(row, "macd", -math.inf) > val(row, "macd_signal", math.inf)), -val(row, "macd_histogram", -math.inf), abs(val(row, "gap_pct", math.inf)), row.get("symbol", ""))
    else:
        key = lambda row: (val(row, "rsi", math.inf), abs(val(row, "gap_pct", math.inf)), row.get("symbol", ""))
    ranked = [dict(row) for row in sorted(results, key=key)]
    for rank, row in enumerate(ranked, start=1):
        row["rank"] = rank
    return ranked


def run_scan(db: Database | None = None, universe: StockUniverse | None = None,
             history: HistoricalData | None = None, run_id: int | None = None,
             index_name: str | None = None, rank_by: str | None = None,
             config: ScanConfig | None = None, limit: int | None = None) -> dict:
    """Run one daily scan, storing every matching result as an immutable scan run."""
    db = db or Database()
    config = config or ScanConfig()
    index_name = (index_name or config.index_name).upper().replace(" ", "")
    rank_by = rank_by or os.getenv("SCAN_RANK_BY", "smallest_gap")
    if rank_by not in RANKING_MODES:
        raise ValueError(f"rank_by must be one of: {', '.join(RANKING_MODES)}")
    universe = universe or StockUniverse(db)
    history = history or HistoricalData(database=db)
    stocks = universe.list(index_name=index_name)
    if limit is not None:
        if limit < 1:
            raise ValueError("limit must be positive")
        stocks = stocks[:limit]
    if not stocks:
        raise RuntimeError(f"{index_name} universe is empty; refresh it before scanning")
    run_id = run_id or db.begin_run()
    results, errors = [], []
    now = datetime.now(MARKET_TZ)
    try:
        for stock in stocks:
            try:
                candles = history.get(stock["symbol"])
                match = scan_symbol(stock["symbol"], stock.get("name", ""), candles, config, now=now)
                if match:
                    results.append(match)
            except Exception as exc:
                errors.append({"symbol": stock["symbol"], "error": str(exc)})
        ranked = rank_results(results, rank_by)
        error_text = "; ".join(f"{item['symbol']}: {item['error']}" for item in errors)[:2000]
        if errors and len(errors) == len(stocks):
            db.finish_run(run_id, ranked, error_text or "Every stock failed", scanned_count=len(stocks))
            status = "failed"
        else:
            db.finish_run(run_id, ranked, scanned_count=len(stocks))
            status = "success"
        counts = {}
        for result in ranked:
            category = result["classification"]
            counts[category] = counts.get(category, 0) + 1
        return {"run_id": run_id, "index": index_name, "status": status, "scanned": len(stocks),
                "matches": len(ranked), "errors": errors, "classification_counts": counts,
                "rank_by": rank_by, "results": ranked}
    except Exception as exc:
        db.finish_run(run_id, results, str(exc), scanned_count=len(stocks))
        raise
