import pytest

from backend.services.stock_universe import StockUniverse, normalize_constituents, parse_constituent_csv, to_yahoo_symbol
from backend.storage.database import Database


def test_symbol_conversion_handles_nse_and_existing_yahoo_format():
    assert to_yahoo_symbol("reliance") == "RELIANCE.NS"
    assert to_yahoo_symbol("M&M") == "M&M.NS"
    assert to_yahoo_symbol("TCS.NS") == "TCS.NS"
    with pytest.raises(ValueError):
        to_yahoo_symbol("bad symbol")


def test_duplicate_rows_merge_missing_metadata_and_invalid_symbols_are_rejected():
    rows, rejected, duplicates = normalize_constituents([
        {"symbol": "abc", "name": "ABC Limited", "sector": ""},
        {"symbol": "ABC.NS", "name": "", "sector": "Technology"},
        {"symbol": "not valid", "name": "Broken"},
    ], source="test")
    assert len(rows) == 1
    assert rows[0]["symbol"] == "ABC"
    assert rows[0]["yahoo_symbol"] == "ABC.NS"
    assert rows[0]["sector"] == "Technology"
    assert duplicates == 1
    assert rejected[0]["raw_symbol"] == "not valid"


def test_official_csv_field_names_are_parsed():
    rows = parse_constituent_csv("Company Name,Industry,Symbol,Series,ISIN Code\nExample Ltd,Technology,EXAMPLE,EQ,IN123456\n")
    assert rows == [{"symbol":"EXAMPLE", "name":"Example Ltd", "sector":"Technology", "exchange":"NSE"}]


def test_database_persists_members_snapshots_and_deactivates_removals(tmp_path):
    database = Database(tmp_path / "universe.sqlite3")
    service = StockUniverse(database, fallback_path=tmp_path / "missing.csv", minimum_constituents=1,
                            source=RowsSource([{"symbol":"AAA","name":"Alpha Ltd","sector":"Finance"},
                                              {"symbol":"BBB","name":"Beta Ltd","sector":"Tech"},
                                              {"symbol":"invalid symbol","name":"Bad Row"}]))
    first = service.refresh()
    assert first["snapshot_created"] is True
    assert first["rejected_count"] == 1
    assert database.universe_rejections()[0]["raw_symbol"] == "invalid symbol"
    assert database.stocks(active_only=True)[0]["yahoo_symbol"] == "AAA.NS"
    assert database.stocks(active_only=True)[0]["last_updated"]
    assert len(database.snapshot_members(database.universe_snapshots()[0]["id"])) == 2

    # Identical refreshes update last-checked dates without duplicating a historical snapshot.
    assert service.refresh()["snapshot_created"] is False
    assert len(database.universe_snapshots()) == 1

    service.source = RowsSource([{"symbol":"BBB","name":"Beta Ltd","sector":"Tech"},
                                 {"symbol":"CCC","name":"Gamma Ltd","sector":"Health"}])
    changed = service.refresh()
    assert changed["snapshot_created"] is True
    all_rows = {row["symbol"]: row for row in database.stocks()}
    assert all_rows["AAA"]["active"] == 0
    assert all_rows["CCC"]["active"] == 1
    assert len(database.universe_snapshots()) == 2


def test_unavailable_source_falls_back_to_last_known_good_database(tmp_path):
    database = Database(tmp_path / "fallback.sqlite3")
    database.replace_stock_universe([{"symbol":"ABC","name":"ABC Co","yahoo_symbol":"ABC.NS"}], "test")
    service = StockUniverse(database, fallback_path=tmp_path / "does-not-exist.csv", minimum_constituents=1, source=BrokenSource())
    result = service.refresh()
    assert result["used_fallback"] is True
    assert result["fallback_source"] == "sqlite-last-known-good"
    assert database.stocks(active_only=True)[0]["symbol"] == "ABC"


def test_unavailable_source_can_use_configured_fallback_csv(tmp_path):
    fallback = tmp_path / "backup.csv"
    fallback.write_text("Company Name,Industry,Symbol\nAlpha Ltd,Finance,ALPHA\nBeta Ltd,Technology,BETA\n", encoding="utf-8")
    service = StockUniverse(Database(tmp_path / "fallback-csv.sqlite3"), fallback_path=fallback,
                            minimum_constituents=2, source=BrokenSource())
    result = service.refresh()
    assert result["used_fallback"] is True
    assert result["fallback_source"] == "configured-csv"
    assert [row["symbol"] for row in service.list()] == ["ALPHA", "BETA"]


def test_nifty200_membership_is_separate_from_nifty500(tmp_path):
    database = Database(tmp_path / "indices.sqlite3")
    database.replace_stock_universe([{"symbol":"AAA","name":"Alpha","yahoo_symbol":"AAA.NS"},
                                     {"symbol":"BBB","name":"Beta","yahoo_symbol":"BBB.NS"}], "test-500")
    database.replace_stock_universe([{"symbol":"AAA","name":"Alpha","yahoo_symbol":"AAA.NS"}], "test-200", index_name="NIFTY200")
    assert [x["symbol"] for x in database.stocks_in_index("NIFTY500")] == ["AAA","BBB"]
    assert [x["symbol"] for x in database.stocks_in_index("NIFTY200")] == ["AAA"]
    assert database.stocks(active_only=True)[1]["symbol"] == "BBB"


class RowsSource:
    def __init__(self, rows): self.rows = rows
    def fetch(self): return self.rows


class BrokenSource:
    def fetch(self): raise OSError("source unavailable")
