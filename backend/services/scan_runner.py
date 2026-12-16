from backend.services.historical_data import HistoricalData
from backend.services.scanner import scan_symbol
from backend.services.stock_universe import StockUniverse
from backend.storage.database import Database


def run_scan(db: Database | None = None, universe: StockUniverse | None = None, history: HistoricalData | None = None, run_id: int | None = None):
    db = db or Database()
    universe, history = universe or StockUniverse(db), history or HistoricalData()
    stocks = universe.list()
    if not stocks:
        raise RuntimeError("Stock universe is empty; run `python -m backend.scripts.refresh_universe refresh` first")
    run_id = run_id or db.begin_run()
    results, errors = [], []
    try:
        for stock in stocks:
            try:
                result = scan_symbol(stock["symbol"], stock.get("name", ""), history.get(stock["symbol"]))
                if result:
                    results.append(result)
            except Exception as exc:
                errors.append(f"{stock['symbol']}: {exc}")
        db.finish_run(run_id, results, "; ".join(errors)[:2000] if len(errors) == len(stocks) else None, scanned_count=len(stocks))
        return {"run_id": run_id, "scanned": len(stocks), "matches": len(results), "errors": len(errors)}
    except Exception as exc:
        db.finish_run(run_id, results, str(exc), scanned_count=len(stocks))
        raise
