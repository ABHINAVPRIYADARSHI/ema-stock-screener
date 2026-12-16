"""Provider boundary: scanner code depends only on the daily history interface."""
from abc import ABC, abstractmethod
from datetime import date
import os
import time
import pandas as pd


class MarketDataError(RuntimeError):
    def __init__(self, message: str, kind: str = "network"):
        super().__init__(message)
        self.kind = kind


class MarketDataProvider(ABC):
    @abstractmethod
    def history(self, symbol: str, start: date | None = None, end: date | None = None) -> pd.DataFrame:
        """Return daily OHLCV indexed by trading date."""


class YahooFinanceProvider(MarketDataProvider):
    def __init__(self, retries: int | None = None, retry_delay: float | None = None):
        self.retries = int(os.getenv("YFINANCE_RETRIES", "2")) if retries is None else retries
        self.retry_delay = float(os.getenv("YFINANCE_RETRY_DELAY_SECONDS", "2")) if retry_delay is None else retry_delay

    def history(self, symbol: str, start: date | None = None, end: date | None = None) -> pd.DataFrame:
        try:
            import yfinance as yf
        except ImportError as exc:
            raise RuntimeError("Install yfinance to download market data") from exc
        ticker = symbol.strip().upper() if symbol.strip().upper().endswith(".NS") else f"{symbol.strip().upper()}.NS"
        last_error = None
        for attempt in range(self.retries + 1):
            try:
                # Ticker.history exposes raise_errors, unlike download(), which often turns a
                # transport failure into a silent empty frame.
                frame = yf.Ticker(ticker).history(start=start, end=end, interval="1d", auto_adjust=True,
                                                  actions=False, timeout=20, raise_errors=True)
                if frame is None:
                    return pd.DataFrame()
                return frame
            except Exception as exc:
                last_error = exc
                message = str(exc)
                lowered = message.lower()
                kind = "rate_limit" if "429" in message or "rate limit" in lowered or "too many requests" in lowered else "network"
                if attempt >= self.retries:
                    raise MarketDataError(f"Yahoo Finance {kind} error for {ticker}: {message}", kind=kind) from exc
                time.sleep(self.retry_delay * (2 ** attempt))
        raise MarketDataError(f"Yahoo Finance request failed for {ticker}: {last_error}")
