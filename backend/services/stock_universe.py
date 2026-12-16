"""Refreshable NIFTY 500 universe with official-source and last-known-good fallback."""
from __future__ import annotations

import csv
import io
import os
import re
from pathlib import Path
from typing import Iterable, Protocol

import requests

from backend.config import (NIFTY200_FALLBACK_PATH, NIFTY200_SOURCE_URL,
                            UNIVERSE_FALLBACK_PATH, UNIVERSE_SOURCE_URL)
from backend.storage.database import Database

OFFICIAL_NIFTY500_URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"
OFFICIAL_NIFTY500_FALLBACK_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"
_SYMBOL = re.compile(r"^[A-Z0-9&-]+$")


class ConstituentSource(Protocol):
    def fetch(self) -> Iterable[dict[str, str]]: ...


class CsvConstituentSource:
    """Fetch NSE Indices' published constituent CSV (no market history requests)."""

    def __init__(self, url: str = UNIVERSE_SOURCE_URL, timeout: float = 20):
        self.url, self.timeout = url, timeout

    def fetch(self) -> list[dict[str, str]]:
        response = requests.get(self.url, timeout=self.timeout, headers={
            "User-Agent": "Nifty500ResearchScanner/1.0 (constituent list refresh)",
            "Accept": "text/csv,text/plain,*/*",
        })
        response.raise_for_status()
        return parse_constituent_csv(response.content.decode("utf-8-sig"))


def parse_constituent_csv(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("Constituent CSV is empty or has no header")
    fields = {name.strip().casefold(): name for name in reader.fieldnames if name}
    symbol_col = next((fields[k] for k in ("symbol", "trading symbol", "nse symbol") if k in fields), None)
    name_col = next((fields[k] for k in ("company name", "company", "name") if k in fields), None)
    sector_col = next((fields[k] for k in ("industry", "sector") if k in fields), None)
    if not symbol_col:
        raise ValueError("Constituent CSV is missing a Symbol column")
    return [{"symbol": (r.get(symbol_col) or "").strip(),
             "name": (r.get(name_col) or "").strip() if name_col else "",
             "sector": (r.get(sector_col) or "").strip() if sector_col else "",
             "exchange": "NSE"} for r in reader]


def to_yahoo_symbol(nse_symbol: str) -> str:
    """Convert a bare NSE trading symbol to Yahoo's NSE ticker convention."""
    symbol = (nse_symbol or "").strip().upper()
    if symbol.endswith(".NS"):
        symbol = symbol[:-3]
    if not _SYMBOL.fullmatch(symbol):
        raise ValueError(f"Invalid NSE trading symbol: {nse_symbol!r}")
    return f"{symbol}.NS"


def normalize_constituents(rows: Iterable[dict], source: str):
    """Normalize, reject malformed symbols and merge duplicate source rows deterministically."""
    accepted: dict[str, dict[str, str]] = {}
    rejected: list[dict[str, str]] = []
    duplicates = 0
    for raw in rows:
        original = str(raw.get("symbol", "") or "").strip()
        try:
            yahoo_symbol = to_yahoo_symbol(original)
        except ValueError as exc:
            rejected.append({"raw_symbol": original or None, "name": str(raw.get("name", "") or "").strip(), "reason": str(exc)})
            continue
        symbol = yahoo_symbol[:-3]
        item = {"symbol": symbol, "name": str(raw.get("name", "") or "").strip() or symbol,
                "yahoo_symbol": yahoo_symbol, "sector": str(raw.get("sector", "") or "").strip(),
                "exchange": str(raw.get("exchange", "NSE") or "NSE").strip().upper()}
        if item["exchange"] != "NSE":
            rejected.append({"raw_symbol": original, "name": item["name"], "reason": f"Unsupported exchange: {item['exchange']}"})
            continue
        if symbol in accepted:
            duplicates += 1
            current = accepted[symbol]
            for key in ("name", "sector"):
                if (not current[key] or current[key] == symbol) and item[key]:
                    current[key] = item[key]
            continue
        accepted[symbol] = item
    return list(accepted.values()), rejected, duplicates


class StockUniverse:
    def __init__(self, database: Database | None = None, fallback_path: Path = UNIVERSE_FALLBACK_PATH,
                 source_url: str | None = None, minimum_constituents: int | None = None,
                 source: ConstituentSource | None = None):
        self.database = database or Database()
        self.fallback_path = Path(fallback_path)
        self.source_url = source_url
        self.minimum_constituents = minimum_constituents
        self.source = source

    def list(self, active_only: bool = True, index_name: str = "NIFTY500") -> list[dict]:
        return self.database.stocks_in_index(index_name=index_name, active_only=active_only)

    def refresh(self, fallback: bool = True, index_name: str = "NIFTY500") -> dict:
        index_name = index_name.upper().replace(" ", "")
        if index_name not in ("NIFTY200", "NIFTY500"):
            raise ValueError("index_name must be NIFTY200 or NIFTY500")
        default_url = NIFTY200_SOURCE_URL if index_name == "NIFTY200" else UNIVERSE_SOURCE_URL
        default_fallback = NIFTY200_FALLBACK_PATH if index_name == "NIFTY200" else UNIVERSE_FALLBACK_PATH
        source_url = self.source_url or default_url
        fallback_path = self.fallback_path if self.fallback_path != UNIVERSE_FALLBACK_PATH or index_name == "NIFTY500" else default_fallback
        minimum = self.minimum_constituents
        if minimum is None:
            env = "SCANNER_NIFTY200_MINIMUM" if index_name == "NIFTY200" else "SCANNER_UNIVERSE_MINIMUM"
            minimum = int(os.getenv(env, "150" if index_name == "NIFTY200" else "400"))
        source = self.source or CsvConstituentSource(source_url)
        source_errors: list[str] = []
        try:
            raw_rows = list(source.fetch())
            result = self._commit(raw_rows, source_name=source_url, index_name=index_name, minimum=minimum)
            result.update({"used_fallback": False, "source_errors": []})
            return result
        except Exception as exc:
            source_errors.append(f"{type(exc).__name__}: {exc}")
            if not fallback:
                raise RuntimeError("Official constituent source failed: " + source_errors[-1]) from exc

        # Prefer a previously accepted SQLite universe. It is the last known good snapshot.
        cached = self.list(active_only=True, index_name=index_name)
        if len(cached) >= minimum:
            return {"member_count": len(cached), "duplicate_count": 0, "rejected_count": 0,
                    "snapshot_created": False, "used_fallback": True, "fallback_source": "sqlite-last-known-good",
                    "source_errors": source_errors, "updated_at": max((x.get("last_updated") or "" for x in cached), default="")}

        try:
            fallback_rows = self._read_fallback_csv(fallback_path)
            result = self._commit(fallback_rows, source_name=f"fallback:{fallback_path}", index_name=index_name, minimum=minimum)
            result.update({"used_fallback": True, "fallback_source": "configured-csv", "source_errors": source_errors})
            return result
        except Exception as exc:
            source_errors.append(f"Fallback CSV: {type(exc).__name__}: {exc}")
        raise RuntimeError("Official source and configured fallback unavailable; no valid cached universe exists. " + " | ".join(source_errors))

    def _commit(self, raw_rows: Iterable[dict], source_name: str, index_name: str, minimum: int) -> dict:
        rows, rejected, duplicates = normalize_constituents(raw_rows, source_name)
        if len(rows) < minimum:
            raise ValueError(f"Only {len(rows)} valid unique symbols; minimum required is {minimum}")
        persisted = self.database.replace_stock_universe(rows, source_name, rejected, index_name=index_name)
        return {**persisted, "duplicate_count": duplicates, "rejected_count": len(rejected), "rejections": rejected}

    def _read_fallback_csv(self, fallback_path: Path) -> list[dict[str, str]]:
        if not fallback_path.is_file():
            raise FileNotFoundError(f"Fallback CSV not found: {fallback_path}")
        with fallback_path.open(encoding="utf-8-sig", newline="") as file:
            return parse_constituent_csv(file.read())
