"""Canonical indicator engine for adjusted daily OHLCV data.

EMA values are recursively seeded from the first close in each uninterrupted data
segment and are exposed after ``span`` valid closes. Missing/non-finite closes
break a segment; calculations restart after the gap. RSI uses Wilder's initial
simple-average seed followed by Wilder's recursive smoothing.
"""
import numpy as np
import pandas as pd


INDICATOR_COLUMNS = (
    "EMA9", "EMA21", "MACD", "MACD_signal", "MACD_histogram", "RSI14",
    "EMA_gap_pct", "EMA_gap_change", "EMA_gap_change_3d", "EMA_gap_change_5d", "EMA9_slope_pct",
    "EMA21_slope_pct", "AverageVolume20",
)


def _finite_segments(values: pd.Series):
    array = values.to_numpy(dtype=float, na_value=np.nan)
    valid = np.isfinite(array)
    start = None
    for i, is_valid in enumerate(valid):
        if is_valid and start is None:
            start = i
        elif not is_valid and start is not None:
            yield start, i
            start = None
    if start is not None:
        yield start, len(array)


def _segmented_ema(values: pd.Series, span: int) -> pd.Series:
    """Recursive EMA, hidden until a full span of consecutive closes is present."""
    result = pd.Series(np.nan, index=values.index, dtype=float)
    for start, end in _finite_segments(values):
        segment = values.iloc[start:end]
        result.iloc[start:end] = segment.ewm(span=span, adjust=False, min_periods=span).mean().to_numpy()
    return result


def _wilder_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    result = pd.Series(np.nan, index=close.index, dtype=float)
    for start, end in _finite_segments(close):
        prices = close.iloc[start:end].to_numpy(dtype=float)
        changes = np.diff(prices)
        if len(changes) < period:
            continue
        gains = np.maximum(changes, 0.0)
        losses = np.maximum(-changes, 0.0)
        avg_gain = float(gains[:period].mean())
        avg_loss = float(losses[:period].mean())

        def rsi_value(gain: float, loss: float) -> float:
            if loss == 0:
                return 50.0 if gain == 0 else 100.0
            if gain == 0:
                return 0.0
            relative_strength = gain / loss
            return 100.0 - 100.0 / (1.0 + relative_strength)

        result.iloc[start + period] = rsi_value(avg_gain, avg_loss)
        for change_index in range(period, len(changes)):
            avg_gain = ((period - 1) * avg_gain + gains[change_index]) / period
            avg_loss = ((period - 1) * avg_loss + losses[change_index]) / period
            result.iloc[start + change_index + 1] = rsi_value(avg_gain, avg_loss)
    return result


def calculate_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    """Return a sorted copy of OHLCV data with a stable set of indicator columns.

    Required input: a ``Close`` column. Original input columns and values are
    preserved. Missing/non-numeric close values remain in the input column and
    produce NaN indicators; each gap restarts EMA, MACD and RSI warm-up.
    MACD signal starts after nine valid MACD observations. Output columns are
    appended in ``INDICATOR_COLUMNS`` order, including for short/empty inputs.
    """
    if "Close" not in frame.columns:
        raise ValueError("OHLCV data must contain a Close column")
    # Recompute prior derived columns instead of retaining stale values or
    # inheriting their original positions in the output schema.
    prior_indicators = [column for column in INDICATOR_COLUMNS if column in frame.columns]
    out = frame.drop(columns=prior_indicators).copy().sort_index()
    close = pd.to_numeric(out["Close"], errors="coerce").astype(float)
    close = close.where(np.isfinite(close))

    ema9 = _segmented_ema(close, 9)
    ema21 = _segmented_ema(close, 21)
    ema12 = _segmented_ema(close, 12)
    ema26 = _segmented_ema(close, 26)
    macd = ema12 - ema26
    macd_signal = _segmented_ema(macd, 9)

    out["EMA9"] = ema9
    out["EMA21"] = ema21
    out["MACD"] = macd
    out["MACD_signal"] = macd_signal
    out["MACD_histogram"] = macd - macd_signal
    out["RSI14"] = _wilder_rsi(close, 14)
    out["EMA_gap_pct"] = ((ema9 - ema21) / ema21.where(ema21 != 0)) * 100
    out["EMA_gap_change"] = out["EMA_gap_pct"].diff()
    out["EMA_gap_change_3d"] = out["EMA_gap_pct"] - out["EMA_gap_pct"].shift(3)
    out["EMA_gap_change_5d"] = out["EMA_gap_pct"] - out["EMA_gap_pct"].shift(5)
    out["EMA9_slope_pct"] = ema9.pct_change(fill_method=None) * 100
    out["EMA21_slope_pct"] = ema21.pct_change(fill_method=None) * 100
    if "Volume" in out.columns:
        volume = pd.to_numeric(out["Volume"], errors="coerce")
        out["AverageVolume20"] = volume.rolling(20, min_periods=1).mean()
    else:
        out["AverageVolume20"] = np.nan

    # Assignment above keeps the historical output schema stable and explicit.
    return out
