from datetime import date

import pandas as pd
from fastapi.testclient import TestClient

import backend.main as api
from backend.storage.database import Database


class FakeHistory:
    def __init__(self):
        idx = pd.bdate_range("2025-01-01", periods=60)
        closes = [100.0 + i * 0.1 for i in range(len(idx))]
        self.frame = pd.DataFrame({"Open":closes,"High":[v+1 for v in closes],"Low":[v-1 for v in closes],
                                   "Close":closes,"Volume":[1000+i for i in range(len(idx))]}, index=idx)
    def get(self, symbol):
        if symbol != "AAA":
            raise RuntimeError("sample history unavailable")
        return self.frame.copy()
    def update_universe(self, stocks, **_kwargs):
        return [{"symbol": row["symbol"], "status": "ready"} for row in stocks]


def setup_api(tmp_path, monkeypatch):
    database = Database(tmp_path / "api.sqlite3")
    database.replace_stock_universe([
        {"symbol":"AAA","name":"Alpha Ltd","sector":"Technology","yahoo_symbol":"AAA.NS"},
        {"symbol":"BBB","name":"Beta Ltd","sector":"Finance","yahoo_symbol":"BBB.NS"},
    ], source="api-test", index_name="NIFTY500")
    database.replace_stock_universe([
        {"symbol":"AAA","name":"Alpha Ltd","sector":"Technology","yahoo_symbol":"AAA.NS"},
    ], source="api-test", index_name="NIFTY200")
    monkeypatch.setattr(api, "db", lambda: database)
    monkeypatch.setattr(api, "universe", lambda: __import__("backend.services.stock_universe", fromlist=["StockUniverse"]).StockUniverse(database))
    monkeypatch.setattr(api, "historical", lambda: FakeHistory())
    return database, TestClient(api.app)


def result(symbol, classification, gap, gap_change, macd, signal, rsi):
    return {"scan_date":"2025-01-02","symbol":symbol,"name":symbol+" Company",
            "latest_price":100.0,"close":100.0,"ema9":99.9,"ema21":100.0,
            "gap_pct":gap,"gap_change":gap_change,"gap_change_3d":gap_change*2,"gap_change_5d":gap_change*3,
            "macd":macd,"macd_signal":signal,"macd_histogram":macd-signal,
            "rsi":rsi,"rsi14":rsi,"volume":1000,"average_volume":900,
            "classification":classification,"category":classification}


def test_health_and_swagger_documentation(tmp_path, monkeypatch):
    _database, client = setup_api(tmp_path, monkeypatch)
    health = client.get("/api/health")
    assert health.status_code == 200 and health.json()["status"] == "ok"
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").json()["info"]["title"] == "EMA Crossover Scanner API"


def test_stock_list_pagination_search_and_index_selection(tmp_path, monkeypatch):
    _database, client = setup_api(tmp_path, monkeypatch)
    page = client.get("/api/stocks?index=NIFTY500&page=1&page_size=1").json()
    assert page["total"] == 2 and page["pages"] == 2 and len(page["items"]) == 1
    assert page["items"][0]["symbol"] == "AAA"
    assert client.get("/api/stocks?index=NIFTY200").json()["total"] == 1
    assert client.get("/api/stocks?search=beta").json()["items"][0]["symbol"] == "BBB"
    assert client.get("/api/stocks?page_size=201").status_code == 422


def test_scanner_results_pagination_filters_and_sorting(tmp_path, monkeypatch):
    database, client = setup_api(tmp_path, monkeypatch)
    run_id = database.begin_run()
    database.finish_run(run_id, [
        result("AAA","VERY_CLOSE",-0.2,0.08,1.0,0.2,61),
        result("BBB","APPROACHING",-0.4,0.03,-0.3,0.1,45),
    ])
    page = client.get("/api/scanner/results?page=1&page_size=1&sort_by=gap").json()
    assert page["total"] == 2 and page["items"][0]["symbol"] == "AAA"
    assert client.get("/api/scanner/results?classification=VERY_CLOSE").json()["total"] == 1
    filtered = client.get("/api/scanner/results?rsi_min=60&macd_bullish=true&ema_gap_min=-0.3&ema_gap_max=0").json()
    assert [row["symbol"] for row in filtered["items"]] == ["AAA"]
    assert client.get("/api/scanner/results?macd_max=0").json()["items"][0]["symbol"] == "BBB"
    convergence = client.get("/api/scanner/results?sort_by=convergence").json()
    assert convergence["items"][0]["symbol"] == "AAA" and convergence["order"] == "desc"
    symbol_order = client.get("/api/scanner/results?sort_by=symbol&order=desc").json()
    assert symbol_order["items"][0]["symbol"] == "BBB"
    assert client.get("/api/scanner/results?rsi_min=90&rsi_max=10").status_code == 422
    assert client.get("/api/scanner/results?classification=UNKNOWN").status_code == 422


def test_scanner_status_reports_latest_success(tmp_path, monkeypatch):
    database, client = setup_api(tmp_path, monkeypatch)
    run_id = database.begin_run()
    database.finish_run(run_id, [result("AAA","CROSSED_TODAY",0.1,0.1,1,0.1,60)])
    response = client.get("/api/scanner/status")
    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert response.json()["last_successful_run_id"] == run_id
    assert response.json()["last_successful_match_count"] == 1


def test_trigger_scan_and_reject_concurrent_run(tmp_path, monkeypatch):
    database, client = setup_api(tmp_path, monkeypatch)
    monkeypatch.setattr(api, "_run_reserved", lambda *_args: None)
    first = client.post("/api/scanner/run?index=NIFTY200&rank_by=rsi")
    assert first.status_code == 202
    assert first.json()["index"] == "NIFTY200"
    second = client.post("/api/scanner/run")
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "scan_already_running"
    assert client.post("/api/scanner/run?rank_by=nope").status_code == 422


def test_stock_metadata_and_symbol_validation(tmp_path, monkeypatch):
    _database, client = setup_api(tmp_path, monkeypatch)
    response = client.get("/api/stocks/aaa.ns")
    assert response.status_code == 200
    assert response.json()["symbol"] == "AAA"
    assert response.json()["latest"]["ema9"] is not None
    assert client.get("/api/stocks/UNKNOWN").status_code == 404
    assert client.get("/api/stocks/bad.symbol").status_code == 422


def test_chart_history_is_chart_friendly_and_validates_dates(tmp_path, monkeypatch):
    _database, client = setup_api(tmp_path, monkeypatch)
    response = client.get("/api/stocks/AAA/history?start=2025-02-01&end=2025-02-10")
    assert response.status_code == 200
    body = response.json()
    assert body["interval"] == "1d" and body["price_adjustment"] == "split_dividend_adjusted"
    assert set(("time","open","high","low","close","volume")) <= body["series"][0].keys()
    assert client.get("/api/stocks/AAA/history?start=2025-02-10&end=2025-02-01").status_code == 422
    assert client.get("/api/stocks/UNKNOWN/history").status_code == 404


def test_chart_indicators_reuse_shared_engine(tmp_path, monkeypatch):
    _database, client = setup_api(tmp_path, monkeypatch)
    body = client.get("/api/stocks/AAA/indicators").json()
    assert body["count"] == 60
    last = body["series"][-1]
    assert {"time","ema9","ema21","macd","macd_signal","macd_histogram","rsi14","gap_pct"} <= last.keys()
    assert last["ema9"] is not None and last["rsi14"] is not None


def test_cors_allows_configured_frontend_origin(tmp_path, monkeypatch):
    _database, client = setup_api(tmp_path, monkeypatch)
    response = client.options("/api/health", headers={"Origin":"http://localhost:5173", "Access-Control-Request-Method":"GET"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_history_update_triggers_background_job_and_rejects_conflicts(tmp_path, monkeypatch):
    database, client = setup_api(tmp_path, monkeypatch)
    with api._history_lock:
        api._history_state.update({
            "status": "idle", "index": None, "started_at": None, "finished_at": None,
            "requested": 0, "status_counts": {}, "error": None,
        })
    assert client.get("/api/history/status").json()["status"] == "idle"
    accepted = client.post("/api/history/update?index=NIFTY200")
    assert accepted.status_code == 202
    assert accepted.json()["requested"] == 1
    status = client.get("/api/history/status").json()
    assert status["status"] == "success"
    assert status["status_counts"] == {"ready": 1}

    with api._history_lock:
        api._history_state["status"] = "running"
    assert client.post("/api/history/update?index=NIFTY200").status_code == 409

    with api._history_lock:
        api._history_state["status"] = "idle"
    empty_db = Database(tmp_path / "empty.sqlite3")
    monkeypatch.setattr(api, "db", lambda: empty_db)
    assert client.post("/api/history/update?index=NIFTY500").status_code == 409


def test_chart_history_and_indicators_support_resampled_intervals(tmp_path, monkeypatch):
    _database, client = setup_api(tmp_path, monkeypatch)
    daily = client.get("/api/stocks/AAA/history?interval=1d").json()
    weekly = client.get("/api/stocks/AAA/history?interval=1w").json()
    monthly = client.get("/api/stocks/AAA/history?interval=1mo").json()
    assert daily["interval"] == "1d" and weekly["interval"] == "1w" and monthly["interval"] == "1mo"
    assert daily["count"] > weekly["count"] > monthly["count"] > 0
    weekly_ind = client.get("/api/stocks/AAA/indicators?interval=1w").json()
    assert weekly_ind["interval"] == "1w" and weekly_ind["count"] == weekly["count"]
    assert client.get("/api/stocks/AAA/history?interval=5m").status_code == 422
