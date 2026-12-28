import time
from datetime import timedelta
from decimal import Decimal

import pandas as pd
import pytest

from reportwatch import control
from reportwatch.checks import FAIL, OK, SKIP, WARN, run_checks
from reportwatch.config import ConfigError, parse_config
from reportwatch.connectors import Snapshot
from reportwatch.control import Databases, query_problem, used_params
from reportwatch.demo import CONTROL, FIELDS, fake_database
from reportwatch.demo.data import drop, last_day, sales, small_gap, stale

NAME = "Veritabanı karşılaştırması"


@pytest.fixture
def databases(tmp_path, today, monkeypatch):
    monkeypatch.setenv("TEST_DWH", fake_database(tmp_path / "dwh.db", sales(today)))
    db = Databases({"dwh": {"url_env": "TEST_DWH"}})
    db.runs = 0
    real = db._run

    def counted(*args):
        db.runs += 1
        return real(*args)

    db._run = counted
    yield db
    db.close()


def check(df, today, databases, **changes):
    cfg = {**FIELDS, "control": {**CONTROL, **changes.pop("control", {})}, **changes}
    results, _ = run_checks(Snapshot(df), cfg, today, databases=databases)
    return next(r for r in results if r.check == NAME), results


def test_matching_numbers(today, databases):
    result, _ = check(sales(today), today, databases)
    assert result.status == OK and "20 karşılaştırma" in result.message


def test_gap_that_statistics_miss(today, databases):
    result, results = check(small_gap(sales(today)), today, databases)
    assert result.status == FAIL
    assert "14.12.2026, Ege" in result.message and "%8,00 eksik" in result.message
    assert [r.check for r in results if r.status in (WARN, FAIL)] == [NAME]


def test_tolerance(today, databases):
    df = small_gap(sales(today), 0.997)
    assert check(df, today, databases)[0].status == OK
    assert check(df, today, databases, control={"tolerance_pct": 0.1})[0].status == FAIL


def test_missing_and_extra_groups(today, databases):
    df = sales(today)
    df = df[~(last_day(df) & (df["Bölge"] == "Ege"))]
    df.loc[last_day(df) & (df["Bölge"] == "Akdeniz"), "Bölge"] = "Trakya"
    message = check(df, today, databases)[0].message
    assert "Ege: raporda yok" in message
    assert "Akdeniz: raporda yok" in message and "3 fark" in message


def test_rows_of_today_are_left_out(today, databases):
    df = drop(sales(today + timedelta(days=1), days=71), 0.1)  # today is half loaded
    assert check(df, today, databases)[0].status == OK


def test_stale_report_costs_no_query(today, databases):
    assert check(stale(sales(today)), today, databases)[0].status == SKIP
    assert databases.runs == 0


def test_shared_query_runs_once(today, databases):
    for _ in range(3):
        check(sales(today), today, databases)
    assert databases.runs == 1


def test_timestamps_use_next_day(today, databases):
    sql = """SELECT tarih AS "Tarih", SUM(ciro) AS "Ciro"
             FROM (SELECT tarih, tarih || ' 15:30:00' AS an, ciro FROM satis)
             WHERE an >= :start AND an < :next_day GROUP BY tarih"""
    result, _ = check(sales(today), today, databases, control={"sql": sql})
    assert result.status == OK and "5 karşılaştırma" in result.message


class Fixed:
    """Stands in for a database that returns a given table."""

    def __init__(self, df):
        self.df = df

    def query(self, *args):
        return self.df.copy()


def test_upper_case_names_decimals_and_codes(today):
    report = pd.DataFrame({"Mağaza": ["1", "2"], "Ciro": [10.5, 20.0]})
    result = pd.DataFrame({"MAĞAZA": [1, 2.0], "CIRO": [Decimal("10.50"), Decimal("20")]})
    cfg = {"metrics": ["Ciro"], "control": CONTROL}
    results, _ = run_checks(Snapshot(report), cfg, today, databases=Fixed(result))
    assert next(r for r in results if r.check == NAME).status == OK


def test_ratio_must_be_at_the_same_grain(today):
    report = pd.DataFrame({"Bölge": ["Ege", "Ege"], "Marj": [0.1, 0.3]})
    cfg = {"metrics": {"Marj": {"agg": "mean"}}, "control": CONTROL}
    results, _ = run_checks(Snapshot(report), cfg, today,
                            databases=Fixed(pd.DataFrame({"Bölge": ["Ege"], "Marj": [0.2]})))
    found = next(r for r in results if r.check == NAME)
    assert found.status == WARN and "toplanamaz" in found.message


@pytest.mark.parametrize("table,status,words", [
    (pd.DataFrame({"Tarih": [], "Bölge": [], "Ciro": []}), FAIL, "hiç kayıt yok"),
    (pd.DataFrame({"Tarih": ["2026-12-15"], "Region": ["Ege"], "Ciro": [1]}), WARN, "Region"),
    (pd.DataFrame({"Tarih": ["2026-12-15"], "Bölge": ["Ege"]}), WARN, "en az birini"),
    (pd.DataFrame({"Tarih": ["2026-12-15"], "Bölge": ["R-01"], "Ciro": [1]}), WARN, "hiç eşleşmiyor"),
])
def test_unusable_results_are_explained(table, status, words, today):
    result, _ = check(sales(today), today, Fixed(table))
    assert result.status == status and words in result.message


def broken(today, monkeypatch, url, sql=CONTROL["sql"]):
    if url:
        monkeypatch.setenv("TEST_DWH", url)
    else:
        monkeypatch.delenv("TEST_DWH", raising=False)
    db = Databases({"dwh": {"url_env": "TEST_DWH"}})
    result, _ = check(sales(today), today, db, control={"sql": sql})
    db.close()
    assert result.status == WARN  # the report itself is not to blame
    return result.message


def test_database_problems_are_warnings(today, monkeypatch, tmp_path):
    good = fake_database(tmp_path / "x.db", sales(today))
    assert "TEST_DWH" in broken(today, monkeypatch, None)
    assert "gizli" not in broken(today, monkeypatch, "olmayan://kullanici:gizli@host/db")
    missing = f"sqlite:///{(tmp_path / 'yok' / 'x.db').as_posix()}"
    assert "Sorgu çalışmadı" in broken(today, monkeypatch, missing)
    assert "satislar" in broken(today, monkeypatch, good, "SELECT * FROM satislar WHERE :start < :end")


def test_hanging_database(today, databases):
    databases.cfg["dwh"]["timeout_seconds"] = 0.1
    engine = databases._engine("dwh")

    class Slow:
        url = engine.url
        dispose = engine.dispose

        def connect(self):
            time.sleep(2)
            return engine.connect()

    databases._engines["dwh"] = Slow()
    began = time.monotonic()
    result, _ = check(sales(today), today, databases)
    assert result.status == WARN and "bitmedi" in result.message
    assert time.monotonic() - began < 1.9


def test_too_many_rows(today, databases, monkeypatch):
    monkeypatch.setattr(control, "MAX_ROWS", 3)
    assert "GROUP BY" in check(sales(today), today, databases)[0].message


@pytest.mark.parametrize("sql,ok", [
    ("SELECT 1", True),
    ("  -- not\n WITH a AS (SELECT 1) SELECT * FROM a;", True),
    ("SELECT 'delete; drop' AS \"update\", [create] FROM t", True),
    ("SELECT REPLACE(a, 'x', 'y'), updated_at FROM t", True),
    ("DELETE FROM t", False),
    ("SELECT 1; DROP TABLE t", False),
    ("WITH a AS (DELETE FROM t RETURNING *) SELECT * FROM a", False),
    ("SELECT * INTO yeni FROM t", False),
    ("/* SELECT */ UPDATE t SET a = 1", False),
    ("EXEC sp_x", False),
])
def test_only_reading_is_allowed(sql, ok):
    assert (query_problem(sql) is None) == ok


def test_parameters_are_found_outside_texts_and_casts():
    assert used_params("SELECT a::start, ':end' FROM t WHERE d >= :start AND d < :next_day") == {"start", "next_day"}


@pytest.mark.parametrize("control_changes,report_changes,message", [
    ({"sql": "DROP TABLE satis"}, {}, "SELECT"),
    ({"sql": "SELECT * FROM satis"}, {}, "tarihi sınırlamalı"),
    ({"database": "x"}, {}, "tanımlı değil"),
    ({"days": 0}, {}, "days"),
    ({"tolerance_pct": -1}, {}, "tolerance_pct"),
    ({"tolerans": 1}, {}, "tolerans"),
    ({}, {"metrics": []}, "metrics"),
    ({}, {"date_column": None}, "date_column"),
])
def test_config_mistakes(control_changes, report_changes, message, tmp_path):
    report = {"name": "R", "source": "f", "path": "r.csv", **FIELDS, **report_changes,
              "control": {**CONTROL, **control_changes}}
    raw = {"sources": {"f": {"type": "file"}}, "databases": {"dwh": {"url_env": "X"}}, "reports": [report]}
    with pytest.raises(ConfigError, match=message):
        parse_config(raw, tmp_path)
