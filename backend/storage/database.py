import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from backend.config import DB_PATH


class Database:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS scan_runs(id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL, error TEXT, scanned_count INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS scan_results(run_id INTEGER NOT NULL, symbol TEXT NOT NULL, category TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(run_id,symbol), FOREIGN KEY(run_id) REFERENCES scan_runs(id));
            CREATE TABLE IF NOT EXISTS scanner_results(
                run_id INTEGER NOT NULL REFERENCES scan_runs(id), scan_date TEXT NOT NULL, symbol TEXT NOT NULL,
                latest_price REAL, ema9 REAL, ema21 REAL, gap_pct REAL, gap_change REAL,
                gap_change_3d REAL, gap_change_5d REAL, ema9_slope REAL, ema21_slope REAL,
                macd REAL, macd_signal REAL, macd_histogram REAL, rsi REAL, volume REAL,
                average_volume REAL, classification TEXT NOT NULL, rank INTEGER NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY(run_id,symbol)
            );
            CREATE TABLE IF NOT EXISTS stocks(
                symbol TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', exchange TEXT NOT NULL DEFAULT 'NSE',
                yahoo_symbol TEXT NOT NULL DEFAULT '', sector TEXT, active INTEGER NOT NULL DEFAULT 1,
                last_updated TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_scan ON scan_runs(status) WHERE status='running';
            CREATE TABLE IF NOT EXISTS universe_snapshots(
                id INTEGER PRIMARY KEY, captured_at TEXT NOT NULL, source TEXT NOT NULL,
                member_count INTEGER NOT NULL, checksum TEXT NOT NULL, index_name TEXT NOT NULL DEFAULT 'NIFTY500'
            );
            CREATE TABLE IF NOT EXISTS universe_index_members(
                index_name TEXT NOT NULL, symbol TEXT NOT NULL REFERENCES stocks(symbol),
                active INTEGER NOT NULL DEFAULT 1, last_updated TEXT NOT NULL,
                PRIMARY KEY(index_name,symbol)
            );
            CREATE TABLE IF NOT EXISTS universe_snapshot_members(
                snapshot_id INTEGER NOT NULL REFERENCES universe_snapshots(id) ON DELETE CASCADE,
                symbol TEXT NOT NULL, name TEXT NOT NULL, yahoo_symbol TEXT NOT NULL,
                sector TEXT, exchange TEXT NOT NULL, PRIMARY KEY(snapshot_id,symbol)
            );
            CREATE TABLE IF NOT EXISTS universe_rejections(
                id INTEGER PRIMARY KEY, rejected_at TEXT NOT NULL, source TEXT NOT NULL,
                raw_symbol TEXT, company_name TEXT, reason TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS historical_datasets(
                symbol TEXT PRIMARY KEY, yahoo_symbol TEXT NOT NULL, interval TEXT NOT NULL DEFAULT '1d',
                adjustment TEXT NOT NULL DEFAULT 'split_dividend_adjusted', file_path TEXT,
                row_count INTEGER NOT NULL DEFAULT 0, first_date TEXT, last_date TEXT,
                last_attempt_at TEXT, last_success_at TEXT, status TEXT NOT NULL, error TEXT,
                duplicate_rows INTEGER NOT NULL DEFAULT 0, invalid_rows INTEGER NOT NULL DEFAULT 0
            );
            """)
            run_columns = {row[1] for row in db.execute("PRAGMA table_info(scan_runs)")}
            if "scanned_count" not in run_columns:
                db.execute("ALTER TABLE scan_runs ADD COLUMN scanned_count INTEGER NOT NULL DEFAULT 0")
            # Migrate databases created before universe management was introduced.
            columns = {row[1] for row in db.execute("PRAGMA table_info(stocks)")}
            for name, declaration in (("yahoo_symbol", "TEXT NOT NULL DEFAULT ''"), ("sector", "TEXT"), ("active", "INTEGER NOT NULL DEFAULT 1"), ("last_updated", "TEXT")):
                if name not in columns:
                    db.execute(f"ALTER TABLE stocks ADD COLUMN {name} {declaration}")
            snapshot_columns = {row[1] for row in db.execute("PRAGMA table_info(universe_snapshots)")}
            if "index_name" not in snapshot_columns:
                db.execute("ALTER TABLE universe_snapshots ADD COLUMN index_name TEXT NOT NULL DEFAULT 'NIFTY500'")
            db.execute("UPDATE stocks SET yahoo_symbol=symbol || '.NS' WHERE yahoo_symbol=''")
            db.execute("INSERT OR IGNORE INTO universe_index_members(index_name,symbol,active,last_updated) SELECT 'NIFTY500',symbol,active,COALESCE(last_updated,?) FROM stocks", (datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat(),))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def save_universe(self, stocks):
        self.replace_stock_universe(stocks, source="manual")

    def replace_stock_universe(self, stocks, source: str, rejected=(), index_name: str = "NIFTY500"):
        """Atomically upsert active constituents, deactivate removals, and snapshot changes."""
        today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
        now = datetime.now(timezone.utc).isoformat()
        rows = sorted(({
            "symbol": s["symbol"], "name": s.get("name") or s["symbol"],
            "yahoo_symbol": s.get("yahoo_symbol") or f"{s['symbol']}.NS",
            "sector": s.get("sector") or None, "exchange": s.get("exchange", "NSE"),
        } for s in stocks), key=lambda r: r["symbol"])
        import hashlib
        checksum = hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        index_name = index_name.upper().replace(" ", "")
        with self.connect() as db:
            current = [dict(row) for row in db.execute("""SELECT s.symbol,s.name,s.yahoo_symbol,s.sector,s.exchange
                FROM stocks s JOIN universe_index_members m ON m.symbol=s.symbol
                WHERE m.index_name=? AND m.active=1 ORDER BY s.symbol""", (index_name,))]
            snapshot_rows = [{"symbol":r["symbol"],"name":r["name"],"yahoo_symbol":r["yahoo_symbol"],"sector":r["sector"],"exchange":r["exchange"]} for r in rows]
            changed = current != snapshot_rows
            db.execute("UPDATE universe_index_members SET active=0,last_updated=? WHERE index_name=? AND active=1", (today,index_name))
            if index_name == "NIFTY500":
                db.execute("UPDATE stocks SET active=0, last_updated=? WHERE active=1", (today,))
            db.executemany("""INSERT INTO stocks(symbol,name,exchange,yahoo_symbol,sector,active,last_updated)
                VALUES(:symbol,:name,:exchange,:yahoo_symbol,:sector,:stock_active,:last_updated)
                ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, exchange=excluded.exchange,
                yahoo_symbol=excluded.yahoo_symbol, sector=excluded.sector,
                active=CASE WHEN :index_name='NIFTY500' THEN 1 ELSE stocks.active END,last_updated=excluded.last_updated""",
                [{**r,"last_updated":today,"stock_active":1 if index_name == "NIFTY500" else 0,"index_name":index_name} for r in rows])
            db.executemany("""INSERT INTO universe_index_members(index_name,symbol,active,last_updated) VALUES(?,?,1,?)
                ON CONFLICT(index_name,symbol) DO UPDATE SET active=1,last_updated=excluded.last_updated""",
                [(index_name,r["symbol"],today) for r in rows])
            if changed:
                cur = db.execute("INSERT INTO universe_snapshots(captured_at,source,member_count,checksum,index_name) VALUES(?,?,?,?,?)", (now,source,len(rows),checksum,index_name))
                snapshot_id = cur.lastrowid
                db.executemany("INSERT INTO universe_snapshot_members(snapshot_id,symbol,name,yahoo_symbol,sector,exchange) VALUES(:snapshot_id,:symbol,:name,:yahoo_symbol,:sector,:exchange)", [{**r,"snapshot_id":snapshot_id} for r in rows])
            db.executemany("INSERT INTO universe_rejections(rejected_at,source,raw_symbol,company_name,reason) VALUES(?,?,?,?,?)", [(now,source,r.get("raw_symbol"),r.get("name"),r["reason"]) for r in rejected])
        return {"index_name": index_name, "changed": changed, "member_count": len(rows), "snapshot_created": changed, "checksum": checksum, "updated_at": today}

    def stocks(self, active_only=False):
        with self.connect() as db:
            clause = "WHERE active=1" if active_only else ""
            return [dict(r) for r in db.execute(f"SELECT symbol,name,exchange,yahoo_symbol,sector,active,last_updated FROM stocks {clause} ORDER BY symbol")]

    def stocks_in_index(self, index_name: str = "NIFTY500", active_only: bool = True):
        with self.connect() as db:
            active = "AND m.active=1" if active_only else ""
            return [dict(r) for r in db.execute(f"""SELECT s.symbol,s.name,s.exchange,s.yahoo_symbol,s.sector,
                m.active,m.last_updated FROM universe_index_members m JOIN stocks s ON s.symbol=m.symbol
                WHERE m.index_name=? {active} ORDER BY s.symbol""", (index_name.upper().replace(" ", ""),))]

    def universe_snapshots(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM universe_snapshots ORDER BY id")]

    def snapshot_members(self, snapshot_id: int):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT symbol,name,yahoo_symbol,sector,exchange FROM universe_snapshot_members WHERE snapshot_id=? ORDER BY symbol", (snapshot_id,))]

    def universe_rejections(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM universe_rejections ORDER BY id")]

    def save_historical_dataset(self, symbol: str, yahoo_symbol: str, *, interval: str = "1d",
                                adjustment: str = "split_dividend_adjusted", file_path: str | None = None,
                                row_count: int = 0, first_date: str | None = None, last_date: str | None = None,
                                status: str, error: str | None = None, duplicate_rows: int = 0,
                                invalid_rows: int = 0, success: bool = False):
        now = datetime.now(ZoneInfo("Asia/Kolkata")).isoformat()
        with self.connect() as db:
            db.execute("""INSERT INTO historical_datasets
                (symbol,yahoo_symbol,interval,adjustment,file_path,row_count,first_date,last_date,last_attempt_at,last_success_at,status,error,duplicate_rows,invalid_rows)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(symbol) DO UPDATE SET yahoo_symbol=excluded.yahoo_symbol, interval=excluded.interval,
                adjustment=excluded.adjustment,file_path=COALESCE(excluded.file_path,historical_datasets.file_path),
                row_count=excluded.row_count,first_date=excluded.first_date,last_date=excluded.last_date,
                last_attempt_at=excluded.last_attempt_at,last_success_at=CASE WHEN ? THEN excluded.last_success_at ELSE historical_datasets.last_success_at END,
                status=excluded.status,error=excluded.error,duplicate_rows=excluded.duplicate_rows,invalid_rows=excluded.invalid_rows""",
                (symbol,yahoo_symbol,interval,adjustment,file_path,row_count,first_date,last_date,now,now if success else None,status,error,duplicate_rows,invalid_rows,int(success)))

    def historical_dataset(self, symbol: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM historical_datasets WHERE symbol=?", (symbol,)).fetchone()
            return dict(row) if row else None

    def historical_datasets(self, symbols: list[str] | None = None):
        with self.connect() as db:
            if symbols:
                placeholders = ",".join("?" for _ in symbols)
                rows = db.execute(f"SELECT * FROM historical_datasets WHERE symbol IN ({placeholders}) ORDER BY symbol", symbols)
            else:
                rows = db.execute("SELECT * FROM historical_datasets ORDER BY symbol")
            return [dict(row) for row in rows]

    def begin_run(self):
        with self.connect() as db:
            active = db.execute("SELECT id FROM scan_runs WHERE status='running'").fetchone()
            if active:
                raise RuntimeError("A scan is already running")
            try:
                cur = db.execute("INSERT INTO scan_runs(started_at,status) VALUES(?, 'running')", (datetime.now(timezone.utc).isoformat(),))
            except sqlite3.IntegrityError as exc:
                raise RuntimeError("A scan is already running") from exc
            return cur.lastrowid

    def finish_run(self, run_id, results, error=None, scanned_count=0):
        with self.connect() as db:
            status = "failed" if error else "success"
            db.executemany("INSERT OR REPLACE INTO scan_results(run_id,symbol,category,payload) VALUES(?,?,?,?)", [(run_id,r["symbol"],r.get("category") or r.get("classification") or "",json.dumps(r, allow_nan=False)) for r in results])
            run_date = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
            stored = []
            for rank, result in enumerate(results, start=1):
                payload = dict(result)
                payload.setdefault("rank", rank)
                classification = payload.get("classification") or payload.get("category") or ""
                payload["classification"] = classification
                stored.append((run_id,payload.get("scan_date") or run_date,payload["symbol"],
                    payload.get("latest_price", payload.get("close")),payload.get("ema9"),payload.get("ema21"),
                    payload.get("gap_pct"),payload.get("gap_change"),payload.get("gap_change_3d"),payload.get("gap_change_5d"),
                    payload.get("ema9_slope"),payload.get("ema21_slope"),payload.get("macd"),payload.get("macd_signal"),
                    payload.get("macd_histogram"),payload.get("rsi14", payload.get("rsi")),payload.get("volume"),
                    payload.get("average_volume"),classification,rank,json.dumps(payload, allow_nan=False)))
            db.executemany("""INSERT OR REPLACE INTO scanner_results
                (run_id,scan_date,symbol,latest_price,ema9,ema21,gap_pct,gap_change,gap_change_3d,gap_change_5d,
                 ema9_slope,ema21_slope,macd,macd_signal,macd_histogram,rsi,volume,average_volume,classification,rank,payload)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", stored)
            db.execute("UPDATE scan_runs SET finished_at=?,status=?,error=?,scanned_count=? WHERE id=?", (datetime.now(timezone.utc).isoformat(),status,error,scanned_count,run_id))

    def results(self):
        with self.connect() as db:
            run = db.execute("SELECT * FROM scan_runs WHERE status='success' ORDER BY id DESC LIMIT 1").fetchone()
            if not run:
                return None, []
            rows = list(db.execute("SELECT payload FROM scanner_results WHERE run_id=? ORDER BY rank,symbol", (run["id"],)))
            if not rows:
                rows = list(db.execute("SELECT payload FROM scan_results WHERE run_id=? ORDER BY symbol", (run["id"],)))
            return dict(run), [json.loads(r["payload"]) for r in rows]

    def scan_result_history(self, symbol: str | None = None, limit: int = 100):
        with self.connect() as db:
            if symbol:
                rows = db.execute("SELECT * FROM scanner_results WHERE symbol=? ORDER BY scan_date DESC,run_id DESC LIMIT ?", (symbol.upper(),limit))
            else:
                rows = db.execute("SELECT * FROM scanner_results ORDER BY scan_date DESC,run_id DESC,rank LIMIT ?", (limit,))
            return [dict(row) for row in rows]

    def status(self):
        with self.connect() as db:
            latest = db.execute("SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()
            success = db.execute("SELECT finished_at,scanned_count FROM scan_runs WHERE status='success' ORDER BY id DESC LIMIT 1").fetchone()
            return {"status": latest["status"] if latest else "idle", "started_at": latest["started_at"] if latest else None,
                    "last_successful_scan": success["finished_at"] if success else None, "error": latest["error"] if latest else None,
                    "last_successful_scanned_count": success["scanned_count"] if success else 0}


    def symbol_streaks(self) -> dict[str, int]:
        """Count consecutive daily scan dates (from latest) each symbol appeared in."""
        with self.connect() as db:
            daily_runs = list(db.execute("""
                SELECT sr.scan_date, MAX(sr.run_id) AS run_id
                FROM scanner_results sr
                JOIN scan_runs r ON r.id = sr.run_id
                WHERE r.status = 'success'
                GROUP BY sr.scan_date
                ORDER BY sr.scan_date DESC
            """))
            if not daily_runs:
                return {}
            run_ids = [row["run_id"] for row in daily_runs]
            placeholders = ",".join("?" for _ in run_ids)
            rows = db.execute(
                f"SELECT run_id, symbol FROM scanner_results WHERE run_id IN ({placeholders})",
                run_ids,
            )
            by_run: dict[int, set[str]] = {rid: set() for rid in run_ids}
            for row in rows:
                by_run[row["run_id"]].add(row["symbol"])
            latest_symbols = by_run[run_ids[0]]
            streaks: dict[str, int] = {}
            for symbol in latest_symbols:
                count = 0
                for rid in run_ids:
                    if symbol in by_run[rid]:
                        count += 1
                    else:
                        break
                streaks[symbol] = count
            return streaks
