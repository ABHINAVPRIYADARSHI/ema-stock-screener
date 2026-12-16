from datetime import datetime, timedelta
from types import SimpleNamespace
import sys

import pandas as pd
import pytest

from backend.services.data_provider import MarketDataError, YahooFinanceProvider
from backend.services.historical_data import HistoricalData, last_completed_weekday, normalize_ohlcv
from backend.storage.database import Database
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Kolkata")


class SampleProvider:
    def __init__(self, frame=None, error=None):
        self.frame, self.error, self.calls = frame, error, []

    def history(self, symbol, start=None, end=None):
        self.calls.append((symbol, start, end))
        if self.error:
            raise self.error
        return self.frame.copy() if self.frame is not None else pd.DataFrame()


def sample_frame(dates):
    index = pd.DatetimeIndex(dates)
    return pd.DataFrame({"Open":[10.0]*len(index), "High":[12.0]*len(index), "Low":[9.0]*len(index),
                         "Close":[11.0]*len(index), "Volume":[1000]*len(index)}, index=index)


def test_normalizes_multiindex_timezone_and_bad_rows():
    dates = pd.date_range("2025-01-01", periods=3, tz="UTC")
    columns = pd.MultiIndex.from_product([["Open","High","Low","Close","Volume"], ["ABC.NS"]])
    frame = pd.DataFrame([[10,12,9,11,100],[10,8,9,11,100],[10,12,9,11,100]], index=dates, columns=columns)
    frame = pd.concat([frame, frame.iloc[[2]]])
    result, quality = normalize_ohlcv(frame)
    assert list(result.columns) == ["Open","High","Low","Close","Volume"]
    assert result.index.tz is None
    assert len(result) == 2
    assert quality["duplicate_rows"] == 1
    assert quality["invalid_rows"] == 1


def test_two_symbol_sample_download_persists_parquet_and_sqlite_metadata(tmp_path):
    now = datetime.now(TZ).replace(hour=19, minute=0, second=0, microsecond=0)
    session = last_completed_weekday(now)
    frame = sample_frame([pd.Timestamp(session)])
    provider = SampleProvider(frame)
    db = Database(tmp_path / "sample.sqlite3")
    service = HistoricalData(provider, tmp_path / "history", db)
    results = service.update_universe([
        {"symbol":"AAA","yahoo_symbol":"AAA.NS"},
        {"symbol":"BBB","yahoo_symbol":"BBB.NS"},
    ], batch_size=1, pause_seconds=0, now=now)
    assert [r["status"] for r in results] == ["success","success"]
    assert [call[0] for call in provider.calls] == ["AAA.NS","BBB.NS"]
    assert len(list((tmp_path / "history").glob("*.parquet"))) == 2
    assert {r["symbol"] for r in db.historical_datasets()} == {"AAA","BBB"}
    assert db.historical_dataset("AAA")["adjustment"] == "split_dividend_adjusted"


def test_same_session_refresh_uses_cache_without_provider_call(tmp_path):
    now = datetime.now(TZ).replace(hour=19, minute=0, second=0, microsecond=0)
    provider = SampleProvider(sample_frame([pd.Timestamp(last_completed_weekday(now))]))
    service = HistoricalData(provider, tmp_path / "history", Database(tmp_path / "cache.sqlite3"))
    service.update_symbol("AAA", now=now)
    result = service.update_symbol("AAA", now=now)
    assert result["status"] == "cached"
    assert len(provider.calls) == 1


def test_network_failure_keeps_cache_and_records_stale_status(tmp_path):
    now = datetime.now(TZ).replace(hour=19, minute=0, second=0, microsecond=0)
    session = last_completed_weekday(now)
    db = Database(tmp_path / "stale.sqlite3")
    history_dir = tmp_path / "history"
    service = HistoricalData(SampleProvider(sample_frame([pd.Timestamp(session)])), history_dir, db)
    service.update_symbol("AAA", now=now)
    stale_service = HistoricalData(SampleProvider(error=MarketDataError("Too many requests", "rate_limit")), history_dir, db)
    result = stale_service.update_symbol("AAA", force=True, now=now + timedelta(days=1))
    assert result["status"] == "stale"
    assert result["rows"] == 1
    assert db.historical_dataset("AAA")["status"] == "stale"
    assert len(stale_service._read_cache("AAA")) == 1


def test_empty_provider_response_is_recorded_without_fabricating_candles(tmp_path):
    db = Database(tmp_path / "empty.sqlite3")
    service = HistoricalData(SampleProvider(pd.DataFrame()), tmp_path / "history", db)
    result = service.update_symbol("MISSING")
    assert result["status"] == "no_data"
    assert result["rows"] == 0
    assert db.historical_dataset("MISSING")["status"] == "no_data"


def test_yfinance_provider_retries_and_requests_adjusted_daily_data(monkeypatch):
    calls = []
    class FakeTicker:
        def __init__(self, ticker): self.ticker = ticker
        def history(self, **kwargs):
            calls.append((self.ticker, kwargs))
            if len(calls) == 1:
                raise RuntimeError("429 Too Many Requests")
            return sample_frame([pd.Timestamp("2025-01-01")])
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(Ticker=FakeTicker))
    provider = YahooFinanceProvider(retries=1, retry_delay=0)
    result = provider.history("abc", start=None, end=None)
    assert len(result) == 1
    assert calls[-1][0] == "ABC.NS"
    assert calls[-1][1]["interval"] == "1d"
    assert calls[-1][1]["auto_adjust"] is True
    assert calls[-1][1]["raise_errors"] is True


def test_inspect_reports_missing_parquet_files(tmp_path):
    db = Database(tmp_path / "inspect.sqlite3")
    db.save_historical_dataset("ABC", "ABC.NS", row_count=0, status="no_data", error="missing symbol")
    rows = HistoricalData(SampleProvider(), tmp_path / "history", db).inspect()
    assert rows[0]["file_exists"] is False
    assert rows[0]["status"] == "no_data"
