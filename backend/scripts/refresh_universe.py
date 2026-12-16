import argparse
import json
from pathlib import Path

from backend.config import DB_PATH
from backend.services.stock_universe import StockUniverse
from backend.storage.database import Database


def main():
    parser = argparse.ArgumentParser(description="Refresh or inspect NIFTY 200/500 constituent universes")
    sub = parser.add_subparsers(dest="command", required=True)
    refresh = sub.add_parser("refresh", help="Fetch official constituents and save to SQLite")
    refresh.add_argument("--index", choices=["NIFTY200", "NIFTY500"], default="NIFTY500")
    refresh.add_argument("--source-url", default=None)
    refresh.add_argument("--fallback-csv", type=Path, default=None)
    refresh.add_argument("--minimum-constituents", type=int, default=None)
    refresh.add_argument("--no-fallback", action="store_true", help="Fail instead of using last-good SQLite or fallback CSV")
    inspect = sub.add_parser("inspect", help="Show active universe and dated snapshots")
    inspect.add_argument("--index", choices=["NIFTY200", "NIFTY500"], default="NIFTY500")
    inspect.add_argument("--all-statuses", action="store_true", help="Include inactive symbols")
    inspect.add_argument("--snapshot-id", type=int, help="Print members of one historical snapshot")
    parser.add_argument("--database", type=Path, default=DB_PATH, help="SQLite database path")
    args = parser.parse_args()
    database = Database(args.database)

    if args.command == "refresh":
        service_options = {"minimum_constituents": args.minimum_constituents}
        if args.fallback_csv is not None:
            service_options["fallback_path"] = args.fallback_csv
        if args.source_url is not None:
            service_options["source_url"] = args.source_url
        service = StockUniverse(database, **service_options)
        print(json.dumps(service.refresh(fallback=not args.no_fallback, index_name=args.index), indent=2, ensure_ascii=False))
        return

    if args.snapshot_id is not None:
        print(json.dumps(database.snapshot_members(args.snapshot_id), indent=2, ensure_ascii=False))
        return
    members = database.stocks_in_index(args.index, active_only=not args.all_statuses)
    snapshots = [s for s in database.universe_snapshots() if s.get("index_name", "NIFTY500") == args.index]
    print(json.dumps({"index": args.index, "active_count": len(database.stocks_in_index(args.index, active_only=True)),
                      "displayed_count": len(members), "snapshots": snapshots,
                      "members": members}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
