"""Adjusted daily OHLCV cache backed by per-symbol Parquet and SQLite metadata."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import hashlib
from pathlib import Path
import re
import time as time_module
from zoneinfo import ZoneInfo

import pandas as pd

from backend.config import HISTORY_DEFAULT_YEARS, HISTORY_DIR
from backend.services.data_provider import MarketDataError, MarketDataProvider, YahooFinanceProvider
from backend.services.stock_universe import to_yahoo_symbol
from backend.storage.database import Database

MARKET_TZ = ZoneInfo("Asia/Kolkata")
PRICE_ADJUSTMENT = "split_dividend_adjusted"
OHLCV_COLUMNS = ["Open", "High", "Low", "Close", "Volume"]


def normalize_ohlcv(frame: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Normalize yfinance/provider columns, dates and invalid rows without fabricating candles."""
    quality = {"duplicate_rows": 0, "invalid_rows": 0, "columns_missing": []}
    if frame is None or frame.empty:
        return pd.DataFrame(columns=OHLCV_COLUMNS), quality
    out = frame.copy()
    if isinstance(out.columns, pd.MultiIndex):
        # yfinance may use either (Price, Ticker) or (Ticker, Price) column order.
        field_level = None
        aliases = {"open", "high", "low", "close", "volume"}
        for level in range(out.columns.nlevels):
            values = {str(v).strip().casefold() for v in out.columns.get_level_values(level)}
            if len(values & aliases) >= 3:
                field_level = level
                break
        if field_level is None:
            quality["columns_missing"] = OHLCV_COLUMNS
            return pd.DataFrame(columns=OHLCV_COLUMNS), quality
        out.columns = out.columns.get_level_values(field_level)
    out.columns = [str(c).strip().title() for c in out.columns]
    out = out.loc[:, ~pd.Index(out.columns).duplicated(keep="last")]
    quality["columns_missing"] = [c for c in OHLCV_COLUMNS if c not in out.columns]
    if quality["columns_missing"]:
        return pd.DataFrame(columns=OHLCV_COLUMNS), quality
    out = out[OHLCV_COLUMNS]
    idx = pd.to_datetime(out.index, errors="coerce")
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert(MARKET_TZ).tz_localize(None)
    out.index = idx.normalize()
    out = out.loc[~out.index.isna()]
    quality["duplicate_rows"] = int(out.index.duplicated(keep="last").sum())
    out = out[~out.index.duplicated(keep="last")].sort_index()
    for column in OHLCV_COLUMNS:
        out[column] = pd.to_numeric(out[column], errors="coerce")
    valid = out[OHLCV_COLUMNS].notna().all(axis=1)
    valid &= (out[["Open", "High", "Low", "Close"]] > 0).all(axis=1)
    valid &= out["Volume"] >= 0
    valid &= out["High"] >= out[["Open", "Close", "Low"]].max(axis=1)
    valid &= out["Low"] <= out[["Open", "Close", "High"]].min(axis=1)
    quality["invalid_rows"] = int((~valid).sum())
    out = out.loc[valid]
    out.index.name = "Date"
    return out, quality


def last_completed_weekday(now: datetime | None = None) -> date:
    """Conservative session cutoff; after 18:00 IST, today's daily bar may be complete."""
    now = now or datetime.now(MARKET_TZ)
    candidate = now.date() if now.timetz().replace(tzinfo=None) >= time(18, 0) else now.date() - timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    return candidate


class HistoricalData:
    def __init__(self, provider: MarketDataProvider | None = None, directory: Path = HISTORY_DIR,
                 database: Database | None = None, retry_cooldown_minutes: int = 30):
        self.provider = provider or YahooFinanceProvider()
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = database or Database()
        self.retry_cooldown = timedelta(minutes=retry_cooldown_minutes)

    def _path(self, symbol: str) -> Path:
        raw = symbol.upper()
        safe = re.sub(r"[^A-Z0-9_-]", "_", raw)
        if safe != raw:
            safe += "_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        return self.directory / f"{safe}.parquet"

    def _read_cache(self, symbol: str) -> pd.DataFrame:
        path = self._path(symbol)
        if not path.exists():
            return pd.DataFrame(columns=OHLCV_COLUMNS)
        frame = pd.read_parquet(path)
        normalized, _ = normalize_ohlcv(frame)
        return normalized

    def _completed_only(self, frame: pd.DataFrame, now: datetime | None = None) -> pd.DataFrame:
        if frame.empty:
            return frame
        completed_through = last_completed_weekday(now)
        return frame.loc[frame.index.date <= completed_through]

    def _metadata_result(self, symbol: str, yahoo_symbol: str, frame: pd.DataFrame, status: str,
                         error: str | None = None, quality: dict | None = None, success: bool = False):
        quality = quality or {"duplicate_rows": 0, "invalid_rows": 0}
        path = self._path(symbol)
        first_date = frame.index.min().date().isoformat() if not frame.empty else None
        last_date = frame.index.max().date().isoformat() if not frame.empty else None
        self.database.save_historical_dataset(symbol, yahoo_symbol, file_path=str(path) if path.exists() else None,
            row_count=len(frame), first_date=first_date, last_date=last_date, status=status, error=error,
            duplicate_rows=quality.get("duplicate_rows", 0), invalid_rows=quality.get("invalid_rows", 0), success=success)
        return {"symbol": symbol, "yahoo_symbol": yahoo_symbol, "status": status, "rows": len(frame),
                "first_date": first_date, "last_date": last_date, "error": error,
                "duplicate_rows": quality.get("duplicate_rows", 0), "invalid_rows": quality.get("invalid_rows", 0),
                "path": str(path) if path.exists() else None}

    def update_symbol(self, symbol: str, yahoo_symbol: str | None = None, years: int = HISTORY_DEFAULT_YEARS,
                      force: bool = False, now: datetime | None = None) -> dict:
        symbol = symbol.strip().upper()
        yahoo_symbol = yahoo_symbol or to_yahoo_symbol(symbol)
        if not re.fullmatch(r"[A-Z0-9&-]+\.NS", yahoo_symbol.upper()):
            raise ValueError(f"Invalid Yahoo Finance NSE ticker: {yahoo_symbol!r}")
        yahoo_symbol = yahoo_symbol.upper()
        path = self._path(symbol)
        cache_error = None
        try:
            cached = self._read_cache(symbol)
        except Exception as exc:
            cached = pd.DataFrame(columns=OHLCV_COLUMNS)
            cache_error = f"Existing Parquet cache could not be read: {exc}"
        if not cached.empty:
            # Prune any partial/current session bars left by earlier versions of the cache.
            cached = self._completed_only(cached, now)
        metadata = self.database.historical_dataset(symbol)
        now_local = now.astimezone(MARKET_TZ) if now and now.tzinfo else (now.replace(tzinfo=MARKET_TZ) if now else datetime.now(MARKET_TZ))
        expected = last_completed_weekday(now_local)
        attempted = (metadata or {}).get("last_attempt_at")
        if not force and attempted:
            try:
                attempt_time = datetime.fromisoformat(attempted).astimezone(MARKET_TZ)
                if attempt_time.date() == now_local.date():
                    cached_failure = metadata.get("status") in ("failed", "stale", "no_data")
                    if cached_failure and now_local - attempt_time < self.retry_cooldown:
                        return {"symbol": symbol, "yahoo_symbol": yahoo_symbol,
                                "status": "cached_after_failure" if not cached.empty else metadata.get("status"),
                                "rows": len(cached), "first_date": cached.index.min().date().isoformat() if not cached.empty else None,
                                "last_date": cached.index.max().date().isoformat() if not cached.empty else None,
                                "error": metadata.get("error"), "path": str(path) if path.exists() else None}
                    completed_enough = not cached.empty and cached.index.max().date() >= expected
                    should_retry_after_close = attempt_time.hour < 18 <= now_local.hour
                    if metadata.get("status") in ("success", "partial", "cached") and (completed_enough or not should_retry_after_close):
                        cached_status = "cached" if completed_enough else metadata.get("status")
                        return {"symbol": symbol, "yahoo_symbol": yahoo_symbol, "status": cached_status, "rows": len(cached),
                                "first_date": cached.index.min().date().isoformat() if not cached.empty else None,
                                "last_date": cached.index.max().date().isoformat() if not cached.empty else None,
                                "error": metadata.get("error"), "path": str(path) if path.exists() else None}
            except (TypeError, ValueError):
                pass

        start = cached.index.max().date() if not cached.empty else now_local.date() - timedelta(days=365 * years)
        end = now_local.date() + timedelta(days=1)
        try:
            raw = self.provider.history(yahoo_symbol, start=start, end=end)
            fresh, quality = normalize_ohlcv(raw)
            fresh = self._completed_only(fresh, now_local)
            if fresh.empty:
                message = "Provider returned no completed daily OHLCV rows"
                status = "stale" if not cached.empty else "no_data"
                return self._metadata_result(symbol, yahoo_symbol, cached, status, message, quality, success=False)
            merged = pd.concat([cached, fresh]) if not cached.empty else fresh
            merged, merged_quality = normalize_ohlcv(merged)
            merged = self._completed_only(merged, now_local)
            # Overlap between cache and incremental download is expected; only count duplicates
            # inside the provider's response as a data-quality issue.
            if merged.empty:
                return self._metadata_result(symbol, yahoo_symbol, cached, "stale", "No valid completed rows after normalization", quality)
            temp_path = path.with_suffix(".parquet.tmp")
            merged.to_parquet(temp_path, index=True)
            temp_path.replace(path)
            status = "partial" if quality["duplicate_rows"] or quality["invalid_rows"] or quality["columns_missing"] else "success"
            return self._metadata_result(symbol, yahoo_symbol, merged, status, cache_error, quality, success=True)
        except Exception as exc:
            kind = getattr(exc, "kind", "network")
            message = f"{kind}: {exc}"
            status = "stale" if not cached.empty else "failed"
            return self._metadata_result(symbol, yahoo_symbol, cached, status, message, success=False)

    def get(self, symbol: str, years: int = HISTORY_DEFAULT_YEARS) -> pd.DataFrame:
        result = self.update_symbol(symbol, years=years)
        try:
            frame = self._read_cache(symbol)
        except Exception as exc:
            raise RuntimeError(f"Unable to read cached history for {symbol}: {exc}") from exc
        if result["status"] in ("failed", "no_data") and frame.empty:
            raise RuntimeError(result["error"] or f"No history available for {symbol}")
        return frame

    def update_universe(self, stocks: list[dict], batch_size: int = 10, pause_seconds: float = 1.0,
                        years: int = HISTORY_DEFAULT_YEARS, force: bool = False,
                        now: datetime | None = None) -> list[dict]:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        results = []
        for offset in range(0, len(stocks), batch_size):
            batch = stocks[offset:offset + batch_size]
            for stock in batch:
                symbol = stock["symbol"]
                yahoo_symbol = stock.get("yahoo_symbol") or to_yahoo_symbol(symbol)
                results.append(self.update_symbol(symbol, yahoo_symbol, years=years, force=force, now=now))
            if pause_seconds > 0 and offset + batch_size < len(stocks):
                time_module.sleep(pause_seconds)
        return results

    def inspect(self, symbols: list[str] | None = None) -> list[dict]:
        rows = self.database.historical_datasets(symbols)
        for row in rows:
            path = Path(row["file_path"]) if row.get("file_path") else self._path(row["symbol"])
            row["file_exists"] = path.is_file()
            if row["file_exists"]:
                try:
                    frame = self._read_cache(row["symbol"])
                    row["actual_row_count"] = len(frame)
                    row["actual_first_date"] = frame.index.min().date().isoformat() if not frame.empty else None
                    row["actual_last_date"] = frame.index.max().date().isoformat() if not frame.empty else None
                    expected = last_completed_weekday()
                    row["expected_last_weekday"] = expected.isoformat()
                    row["behind_expected_calendar_days"] = max(0, (expected - frame.index.max().date()).days) if not frame.empty else None
                    # Calendar gaps > 4 days are potential missing sessions; holidays can also cause them.
                    days = frame.index.to_series().diff().dt.days if not frame.empty else pd.Series(dtype=float)
                    row["potential_large_gaps"] = int((days > 4).sum())
                except Exception as exc:
                    row["read_error"] = str(exc)
        return rows
