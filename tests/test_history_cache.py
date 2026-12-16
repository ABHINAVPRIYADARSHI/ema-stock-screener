import pandas as pd
from backend.services.historical_data import HistoricalData
from backend.storage.database import Database


class FakeProvider:
    def __init__(self, frame):
        self.frame = frame
        self.calls = []

    def history(self, symbol, start=None, end=None):
        self.calls.append((symbol, start, end))
        if start and not self.frame.empty:
            return self.frame.loc[self.frame.index >= str(start)]
        return self.frame


def test_parquet_cache_deduplicates_and_fetches_only_after_latest(tmp_path):
    base = pd.Timestamp.today().normalize() - pd.Timedelta(days=7)
    dates = pd.DatetimeIndex([base, base + pd.Timedelta(days=1), base + pd.Timedelta(days=1), base + pd.Timedelta(days=4)])
    frame = pd.DataFrame({"Open": [10,11,12,13], "High": [11,12,13,14], "Low": [9,10,11,12], "Close": [10,11,12,13], "Volume": [1,2,3,4]}, index=dates)
    provider = FakeProvider(frame)
    store = HistoricalData(provider=provider, directory=tmp_path, database=Database(tmp_path / "cache.sqlite3"))
    cached = store.get("CACHE", years=1)
    assert len(cached) == 3
    assert cached.loc[base + pd.Timedelta(days=1), "Close"] == 12
    store.get("CACHE", years=1)
    assert len(provider.calls) == 1  # Same-session refresh does not request unchanged data again.
    store.update_symbol("CACHE", years=1, force=True)  # Forced refresh re-requests the latest date for revisions.
    assert provider.calls[1][1] == (base + pd.Timedelta(days=4)).date()


def test_invalid_close_and_ohlc_range_are_removed(tmp_path):
    base = pd.Timestamp.today().normalize() - pd.Timedelta(days=5)
    dates = pd.DatetimeIndex([base, base + pd.Timedelta(days=1), base + pd.Timedelta(days=4)])
    frame = pd.DataFrame({"Open": [1,10,10], "High": [2,9,12], "Low": [0.5,11,9], "Close": [0,10,11], "Volume": [1,2,3]}, index=dates)
    cached = HistoricalData(provider=FakeProvider(frame), directory=tmp_path, database=Database(tmp_path / "bad.sqlite3")).get("BAD")
    assert list(cached["Close"]) == [11]
