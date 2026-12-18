from backend.storage.database import Database
import sqlite3

def test_run_lifecycle_and_saved_results(tmp_path):
    db = Database(tmp_path / "test.db")
    rid = db.begin_run()
    db.finish_run(rid, [{"symbol": "ABC", "category": "very_close", "gap_pct": -0.2}])
    run, items = db.results()
    assert run["status"] == "success" and items[0]["symbol"] == "ABC"
    assert db.status()["last_successful_scan"] is not None

def test_prevents_duplicate_running_scan(tmp_path):
    db = Database(tmp_path / "test.db")
    db.begin_run()
    try:
        db.begin_run()
        assert False, "expected duplicate scan rejection"
    except RuntimeError:
        pass

def test_migrates_legacy_stock_table(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE stocks(symbol TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', exchange TEXT NOT NULL DEFAULT 'NSE')")
        connection.execute("INSERT INTO stocks VALUES('OLD','Old Company','NSE')")
    stock = Database(path).stocks()[0]
    assert stock["yahoo_symbol"] == "OLD.NS"
    assert stock["active"] == 1


def test_symbol_streaks_counts_consecutive_scan_dates(tmp_path):
    db = Database(tmp_path / "streaks.db")
    for scan_date, symbols in [
        ("2026-12-16", ["AAA", "BBB"]),
        ("2026-12-17", ["AAA", "CCC"]),
        ("2026-12-18", ["AAA", "BBB"]),
        ("2026-12-18", ["AAA", "BBB", "DDD"]),  # second scan same day uses latest run
    ]:
        rid = db.begin_run()
        db.finish_run(rid, [{"symbol": s, "scan_date": scan_date, "classification": "VERY_CLOSE"} for s in symbols])
    streaks = db.symbol_streaks()
    assert streaks["AAA"] == 3
    assert streaks["BBB"] == 1  # missed 2026-12-17
    assert streaks["DDD"] == 1
    assert "CCC" not in streaks
