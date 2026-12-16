"""Download/update daily history in bounded batches or inspect local completeness."""
import argparse
import json
from pathlib import Path

from backend.config import (DB_PATH, HISTORY_BATCH_PAUSE, HISTORY_BATCH_SIZE,
                            HISTORY_DEFAULT_YEARS, HISTORY_DIR)
from backend.services.historical_data import HistoricalData
from backend.services.stock_universe import to_yahoo_symbol
from backend.storage.database import Database


def _parse_symbols(value: str) -> list[dict[str, str]]:
    symbols = []
    for item in value.split(","):
        symbol = item.strip().upper()
        if not symbol:
            continue
        symbols.append({"symbol": symbol, "name": symbol, "yahoo_symbol": to_yahoo_symbol(symbol)})
    if not symbols:
        raise ValueError("--symbols must include at least one symbol")
    return symbols


def main():
    parser = argparse.ArgumentParser(description="Manage cached daily OHLCV history")
    parser.add_argument("--database", type=Path, default=DB_PATH)
    parser.add_argument("--history-dir", type=Path, default=HISTORY_DIR)
    sub = parser.add_subparsers(dest="command", required=True)
    update = sub.add_parser("update", help="Download missing or stale daily history")
    update.add_argument("--index", choices=["NIFTY200", "NIFTY500"], default="NIFTY200")
    update.add_argument("--symbols", help="Comma-separated small sample/explicit symbols")
    update.add_argument("--limit", type=int, help="Limit number of universe members (useful for a sample run)")
    update.add_argument("--years", type=int, default=HISTORY_DEFAULT_YEARS)
    update.add_argument("--batch-size", type=int, default=HISTORY_BATCH_SIZE)
    update.add_argument("--pause-seconds", type=float, default=HISTORY_BATCH_PAUSE)
    update.add_argument("--force", action="store_true", help="Retry even when the latest dataset is fresh")
    inspect = sub.add_parser("inspect", help="Inspect downloaded coverage and possible date gaps")
    inspect.add_argument("--index", choices=["NIFTY200", "NIFTY500"], default="NIFTY200")
    inspect.add_argument("--symbol", help="Inspect one symbol")
    inspect.add_argument("--all-datasets", action="store_true", help="Inspect metadata for all downloaded symbols")
    args = parser.parse_args()
    db = Database(args.database)
    service = HistoricalData(directory=args.history_dir, database=db)

    if args.command == "update":
        if args.batch_size < 1 or args.years < 1 or args.pause_seconds < 0:
            parser.error("batch-size/years must be positive and pause-seconds cannot be negative")
        if args.limit is not None and args.limit < 1:
            parser.error("limit must be positive")
        if args.symbols:
            members = _parse_symbols(args.symbols)
        else:
            members = db.stocks_in_index(args.index, active_only=True)
            if not members:
                parser.error(f"No {args.index} members in SQLite; refresh them with `python -m backend.scripts.refresh_universe refresh --index {args.index}`")
        if args.limit is not None:
            members = members[:args.limit]
        results = service.update_universe(members, batch_size=args.batch_size, pause_seconds=args.pause_seconds,
                                          years=args.years, force=args.force)
        counts = {}
        for result in results:
            counts[result["status"]] = counts.get(result["status"], 0) + 1
        print(json.dumps({"index": args.index if not args.symbols else "explicit-sample", "requested": len(members),
                          "batch_size": args.batch_size, "status_counts": counts, "results": results}, indent=2))
        return

    if args.symbol:
        symbols = [args.symbol.strip().upper()]
    elif args.all_datasets:
        symbols = None
    else:
        symbols = [row["symbol"] for row in db.stocks_in_index(args.index, active_only=True)]
    entries = service.inspect(symbols)
    known = {item["symbol"] for item in entries}
    if symbols is not None:
        entries += [{"symbol":symbol,"status":"missing","row_count":0,"file_exists":False} for symbol in symbols if symbol not in known]
    counts = {"ready": 0, "partial": 0, "stale": 0, "failed": 0, "no_data": 0, "missing": 0, "missing_file": 0}
    for item in entries:
        if not item.get("file_exists") and item.get("status") not in ("missing", "no_data", "failed"):
            status = "missing_file"
        elif item.get("status") in ("success", "cached") and item.get("file_exists"):
            status = "ready"
        else:
            status = item.get("status", "missing")
        counts[status] = counts.get(status, 0) + 1
    print(json.dumps({"index": args.index, "datasets": len(entries), "status_counts": counts, "items": entries}, indent=2))


if __name__ == "__main__":
    main()
