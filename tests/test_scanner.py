from datetime import datetime
import sqlite3
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.services.scanner import ScanConfig, classify, rank_results, run_scan, scan_symbol
from backend.storage.database import Database

TZ = ZoneInfo("Asia/Kolkata")


def signals(ema9, ema21):
    gap = [(a - b) / b * 100 for a, b in zip(ema9, ema21)]
    return pd.DataFrame({"EMA9":ema9, "EMA21":ema21, "EMA_gap_pct":gap,
                         "EMA_gap_change":pd.Series(gap).diff().to_list()},
                        index=pd.bdate_range("2025-01-01", periods=len(ema9)))


def test_very_close_threshold_includes_exact_boundary():
    assert classify(signals([99.7,99.75], [100,100])) == "VERY_CLOSE"


@pytest.mark.parametrize("gap,expected", [
    (-0.250001, "APPROACHING"),
    (-0.50, "APPROACHING"),
    (-0.500001, "DEVELOPING"),
    (-1.00, "DEVELOPING"),
])
def test_approaching_and_developing_boundaries(gap, expected):
    previous_gap = gap - 0.05
    previous_ema = 100 + 100 * previous_gap / 100
    current_ema = 100 + 100 * gap / 100
    frame = signals([previous_ema,current_ema], [100,100])
    assert classify(frame) == expected


def test_gap_outside_developing_threshold_is_not_classified():
    assert classify(signals([98.9,98.95], [100,100])) is None


def test_approach_categories_require_gap_narrowing():
    assert classify(signals([99.7,99.5], [100,100])) is None
    assert classify(signals([99.5,99.5], [100,100])) is None


def test_bullish_cross_on_latest_completed_bar_is_crossed_today():
    assert classify(signals([99.9,100.0,100.1], [100,100,100])) == "CROSSED_TODAY"


@pytest.mark.parametrize("age", [1,2,3])
def test_recent_bullish_cross_recognized_for_previous_three_sessions(age):
    values = [99.0] + [100.1 + i * 0.1 for i in range(age + 1)]
    assert classify(signals(values, [100.0] * len(values))) == "RECENT_CROSSOVER"


def test_cross_outside_recent_window_is_not_returned():
    frame = signals([99.0,101.0,101.1,101.2,101.3,101.4], [100.0]*6)
    assert classify(frame) is None


def test_intervening_bearish_cross_cancels_recent_bullish_label():
    frame = signals([99.0,101.0,99.0], [100.0]*3)
    assert classify(frame) is None


def test_configurable_thresholds_and_validation():
    config = ScanConfig(very_close_pct=0.1, approaching_pct=0.4, developing_pct=0.9)
    assert classify(signals([99.5,99.7], [100,100]), config) == "APPROACHING"
    with pytest.raises(ValueError):
        ScanConfig(very_close_pct=0.5, approaching_pct=0.4, developing_pct=1.0)


def test_scan_symbol_uses_only_completed_bars_and_returns_all_metrics():
    values = [100.0]*50 + [99.0]*10 + [99.1,99.2,99.3]
    index = pd.bdate_range("2025-01-01", periods=len(values))
    history = pd.DataFrame({"Open":values,"High":[v+0.1 for v in values],"Low":[v-0.1 for v in values],
                            "Close":values,"Volume":[1000]*len(values)}, index=index)
    result = scan_symbol("sample", "Sample Ltd", history, now=datetime(2025,3,28,12,tzinfo=TZ))
    assert result is not None
    assert result["scan_date"] == "2025-03-27"
    assert result["classification"] == "VERY_CLOSE"
    for field in ("latest_price","ema9","ema21","gap_pct","gap_change","gap_change_3d","gap_change_5d",
                  "ema9_slope","ema21_slope","macd","macd_signal","macd_histogram","rsi","volume","average_volume"):
        assert field in result


def test_ranking_modes_and_macd_rsi_are_informational():
    rows = [
        {"symbol":"A","gap_pct":-0.2,"gap_change":0.03,"gap_change_3d":0.08,"macd":1,"macd_signal":0,"macd_histogram":0.2,"rsi":55},
        {"symbol":"B","gap_pct":-0.1,"gap_change":0.01,"gap_change_3d":0.02,"macd":-1,"macd_signal":0,"macd_histogram":-0.2,"rsi":48},
    ]
    assert [r["symbol"] for r in rank_results(rows,"smallest_gap")] == ["B","A"]
    assert [r["symbol"] for r in rank_results(rows,"strongest_convergence")] == ["A","B"]
    assert [r["symbol"] for r in rank_results(rows,"macd_confirmation")] == ["A","B"]
    assert [r["symbol"] for r in rank_results(rows,"rsi")] == ["B","A"]
    assert len(rows) == 2  # ranking is not a MACD or RSI filter


def test_scan_results_persist_required_fields_and_history(tmp_path):
    db = Database(tmp_path / "scan.sqlite3")
    run1 = db.begin_run()
    result = {"scan_date":"2025-01-03","symbol":"ABC","latest_price":12.5,"ema9":12.1,"ema21":12.0,
              "gap_pct":0.8,"gap_change":0.1,"gap_change_3d":0.2,"gap_change_5d":0.3,
              "macd":0.4,"macd_signal":0.3,"macd_histogram":0.1,"rsi":61,"classification":"CROSSED_TODAY"}
    db.finish_run(run1,[result])
    run2 = db.begin_run()
    db.finish_run(run2,[{**result,"scan_date":"2025-01-06","latest_price":13.0}])
    rows = db.scan_result_history("ABC")
    assert len(rows) == 2
    assert rows[0]["latest_price"] == 13.0
    assert rows[0]["classification"] == "CROSSED_TODAY"
    assert rows[1]["gap_change_5d"] == 0.3
    with db.connect() as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(scanner_results)")}
    assert {"scan_date","symbol","latest_price","ema9","ema21","gap_pct","gap_change","macd","macd_histogram","rsi","classification"} <= columns


def test_run_scan_uses_services_and_persists_ranked_match(tmp_path):
    values = [100.0]*50 + [99.0]*10 + [99.1,99.2,99.3]
    index = pd.bdate_range("2025-01-01", periods=len(values))
    candles = pd.DataFrame({"Open":values,"High":[v+0.1 for v in values],"Low":[v-0.1 for v in values],
                            "Close":values,"Volume":[1000]*len(values)}, index=index)

    class Universe:
        def list(self, index_name):
            assert index_name == "NIFTY200"
            return [{"symbol":"SAMPLE","name":"Sample Ltd"}]
    class History:
        def get(self, symbol):
            assert symbol == "SAMPLE"
            return candles

    db = Database(tmp_path / "run-scan.sqlite3")
    result = run_scan(db=db, universe=Universe(), history=History(),
                      config=ScanConfig(index_name="NIFTY200"), rank_by="strongest_convergence")
    assert result["status"] == "success"
    assert result["classification_counts"] == {"VERY_CLOSE":1}
    run, rows = db.results()
    assert run["status"] == "success"
    assert rows[0]["symbol"] == "SAMPLE"
    assert rows[0]["rank"] == 1
