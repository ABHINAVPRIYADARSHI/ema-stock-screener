import argparse
import json
import os
import sys

from backend.config import DB_PATH
from backend.services.scanner import RANKING_MODES, ScanConfig, run_scan
from backend.storage.database import Database


def main():
    defaults = ScanConfig()
    parser = argparse.ArgumentParser(description="Run the daily EMA 9/21 crossover scanner")
    parser.add_argument("--index", choices=["NIFTY200", "NIFTY500"], default=defaults.index_name)
    parser.add_argument("--rank-by", choices=RANKING_MODES, default=os.getenv("SCAN_RANK_BY", "smallest_gap"))
    parser.add_argument("--limit", type=int, help="Limit number of symbols for a small sample scan")
    parser.add_argument("--database", default=str(DB_PATH))
    parser.add_argument("--very-close-pct", type=float, default=defaults.very_close_pct)
    parser.add_argument("--approaching-pct", type=float, default=defaults.approaching_pct)
    parser.add_argument("--developing-pct", type=float, default=defaults.developing_pct)
    parser.add_argument("--recent-sessions", type=int, default=defaults.recent_sessions)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    config = ScanConfig(args.very_close_pct, args.approaching_pct, args.developing_pct,
                        args.recent_sessions, args.index)
    result = run_scan(db=Database(args.database), config=config, rank_by=args.rank_by, limit=args.limit)
    print(json.dumps(result, indent=2, allow_nan=False))
    if result["status"] == "failed":
        sys.exit(1)


if __name__ == "__main__":
    main()
