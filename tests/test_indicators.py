import numpy as np
import pandas as pd
import pytest

from backend.services.indicators import INDICATOR_COLUMNS, calculate_indicators


def prices(values, include_volume=True):
    idx = pd.bdate_range("2025-01-01", periods=len(values))
    data = {"Open": values, "High": values, "Low": values, "Close": values}
    if include_volume:
        data["Volume"] = [1000] * len(values)
    return pd.DataFrame(data, index=idx)


def test_ema_values_use_first_close_seed_and_span_warmup():
    source = prices(list(map(float, range(1, 31))))
    result = calculate_indicators(source)
    expected = 1.0
    alpha = 2 / (9 + 1)
    for close in range(2, 31):
        expected = alpha * close + (1 - alpha) * expected
    assert result.iloc[-1]["EMA9"] == pytest.approx(expected)
    assert result["EMA9"].iloc[:8].isna().all()
    assert result.iloc[8]["EMA9"] == pytest.approx(5.67108864)
    assert result["EMA21"].iloc[:20].isna().all()
    assert result.iloc[20]["EMA21"] == pytest.approx(12.486436280241435)


def test_macd_line_signal_and_histogram_match_known_recursive_values():
    result = calculate_indicators(prices(list(map(float, range(1, 41)))))
    assert result["MACD"].iloc[:25].isna().all()
    assert result["MACD_signal"].iloc[:33].isna().all()
    assert result.iloc[-1]["MACD"] == pytest.approx(6.386727317589834, abs=1e-10)
    assert result.iloc[-1]["MACD_signal"] == pytest.approx(6.143887057853109, abs=1e-10)
    assert result.iloc[-1]["MACD_histogram"] == pytest.approx(0.24284025973672474, abs=1e-10)


def test_rsi_uses_wilder_seed_and_recursive_smoothing():
    closes = [10,12,11,13,12,14,13,15,14,16,15,17,16,18,17,19]
    result = calculate_indicators(prices(closes))
    assert result["RSI14"].iloc[:14].isna().all()
    assert result.iloc[14]["RSI14"] == pytest.approx(66.6666666667)
    assert result.iloc[15]["RSI14"] == pytest.approx(69.7674418605)


def test_insufficient_history_returns_stable_columns_and_expected_nans():
    source = prices(list(map(float, range(1, 26))), include_volume=False)
    result = calculate_indicators(source)
    assert list(result.columns[-len(INDICATOR_COLUMNS):]) == list(INDICATOR_COLUMNS)
    assert result["EMA21"].iloc[:20].isna().all()
    assert result["MACD"].isna().all()
    assert result["MACD_signal"].isna().all()
    assert result["RSI14"].iloc[14:].notna().all()
    assert result["AverageVolume20"].isna().all()
    pd.testing.assert_frame_equal(result[source.columns], source)


def test_missing_close_resets_indicator_warmups_and_preserves_input_value():
    closes = [float(x) for x in range(1, 61)]
    closes[20] = np.nan
    source = prices(closes)
    result = calculate_indicators(source)
    assert pd.isna(result.iloc[20]["Close"])
    assert pd.isna(result.iloc[20]["EMA9"])
    assert result.iloc[29]["EMA9"] == pytest.approx(26.67108864)
    assert pd.isna(result.iloc[40]["EMA21"])
    assert pd.notna(result.iloc[41]["EMA21"])
    assert pd.isna(result.iloc[45]["MACD"])
    assert pd.notna(result.iloc[46]["MACD"])
    assert pd.isna(result.iloc[53]["MACD_signal"])
    assert pd.notna(result.iloc[54]["MACD_signal"])
    assert pd.isna(result.iloc[34]["RSI14"])
    assert pd.notna(result.iloc[35]["RSI14"])


def test_flat_and_one_directional_series_have_defined_rsi_limits():
    flat = calculate_indicators(prices([100.0] * 40))
    rising = calculate_indicators(prices(list(map(float, range(1, 50)))))
    falling = calculate_indicators(prices(list(map(float, range(50, 1, -1)))))
    assert flat.iloc[-1]["RSI14"] == pytest.approx(50)
    assert rising.iloc[-1]["RSI14"] == pytest.approx(100)
    assert falling.iloc[-1]["RSI14"] == pytest.approx(0)


def test_requires_close_column_and_does_not_mutate_source():
    source = prices([1.0,2.0,3.0])
    original = source.copy(deep=True)
    calculate_indicators(source)
    pd.testing.assert_frame_equal(source, original)
    with pytest.raises(ValueError):
        calculate_indicators(pd.DataFrame({"Open": [1]}))


def test_indicator_columns_are_recomputed_in_a_stable_order():
    source = prices([float(x) for x in range(1, 31)])
    source["EMA9"] = -999
    result = calculate_indicators(source)
    assert list(result.columns[-len(INDICATOR_COLUMNS):]) == list(INDICATOR_COLUMNS)
    assert result["EMA9"].iloc[-1] != -999
    assert result.columns.tolist().count("EMA9") == 1
