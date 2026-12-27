from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from reportwatch.checks import FAIL, OK, WARN, run_checks, worst
from reportwatch.connectors import Snapshot
from reportwatch.demo.data import FAULTS, drop, last_day, lost_column, sales


def problems(results):
    return {r.check: r.status for r in results if r.status in (WARN, FAIL)}


def check(df, cfg, today, **kw):
    return run_checks(Snapshot(df), cfg, today, **kw)


def test_healthy_report_is_clean(fields, today):
    results, _ = check(sales(today), fields, today)
    assert problems(results) == {}


@pytest.mark.parametrize("name", FAULTS)
def test_every_fault_is_reported_by_its_own_check(name, fields, today):
    _, yesterday = check(sales(today - timedelta(days=1)), fields, today - timedelta(days=1))
    results, _ = check(FAULTS[name](sales(today)), fields, today, runs=[yesterday])
    assert name in problems(results)


def test_empty_report(fields, today):
    results, _ = check(sales(today).iloc[:0], fields, today)
    assert problems(results) == {"Satır sayısı": FAIL}
    results, _ = check(pd.DataFrame(), fields, today)
    assert problems(results) == {"Satır sayısı": FAIL}


def test_partial_data_of_today_is_not_judged(fields, today):
    df = sales(today + timedelta(days=1))  # includes today
    results, profile = check(drop(df, 0.05), fields, today)
    assert problems(results) == {}
    assert profile["current"] == "2026-12-15"


def test_report_without_weekend_data_is_clean_on_monday(fields):
    monday = date(2026, 12, 14)
    df = sales(monday)
    results, _ = check(df[df["Tarih"].dt.weekday < 5], fields, monday)
    assert problems(results) == {}


def test_holiday_does_not_alarm(fields, today):
    df = sales(today)
    df = df[~last_day(df)]
    assert problems(check(df, fields, today)[0])["Güncellik"] == FAIL
    assert problems(check(df, fields, today, holidays=[date(2026, 12, 15)])[0]) == {}


def monthly(today_month_level=1.0):
    months = pd.date_range("2025-06-01", "2026-12-01", freq="MS")
    values = [1000.0 + i for i in range(len(months))]
    values[-1] *= today_month_level
    return pd.DataFrame({"Ay": months, "Ciro": values})


def test_monthly_report_skips_the_running_month(today):
    cfg = {"date_column": "Ay", "metrics": ["Ciro"], "max_age_days": 35}
    results, profile = check(monthly(0.4), cfg, today)
    assert problems(results) == {}
    assert profile["current"] == "2026-11-01"
    df = monthly()
    df.loc[df["Ay"] == "2026-11-01", "Ciro"] = 300
    assert problems(check(df, cfg, today)[0]) == {"Alışılmadık değer": FAIL}


def test_report_without_dates_uses_earlier_runs(today):
    cfg = {"segments": ["Depo"], "metrics": ["Stok"]}
    good = pd.DataFrame({"Depo": ["A", "B", "C"], "Stok": [100, 200, 300]})
    runs = [check(good, cfg, today)[1] for _ in range(5)]
    assert problems(check(good, cfg, today, runs=runs)[0]) == {}
    found = problems(check(good.iloc[:2], cfg, today, runs=runs)[0])
    assert found["Eksik kırılım"] == FAIL and "Alışılmadık değer" in found


def test_first_run_does_not_claim_to_have_compared(today):
    results, _ = check(pd.DataFrame({"A": [1, 2]}), {"metrics": ["A"]}, today)
    assert {r.status for r in results if r.check == "Alışılmadık değer"} == {"skip"}


def test_restated_history(fields, today):
    df = sales(today - timedelta(days=1))
    _, before = check(df, fields, today - timedelta(days=1))
    now = sales(today, seed=1, days=71)  # same days, other values
    assert "Geçmiş değişimi" in problems(check(now, fields, today, runs=[before])[0])
    df2 = pd.concat([df, df[last_day(df)].assign(Tarih=pd.Timestamp(today) - pd.Timedelta(days=1))])
    assert "Geçmiş değişimi" not in problems(check(df2, fields, today, runs=[before])[0])


def test_accepting_a_new_level_silences_it(fields, today):
    df = sales(today)
    df.loc[last_day(df), "Ciro"] *= 0.3
    results, profile = check(df, fields, today)
    assert "Alışılmadık değer" in problems(results)
    assert problems(check(df, fields, today, runs=[profile], accepted=profile)[0]) == {}


def test_total_rows_are_ignored(fields, today):
    df = sales(today).astype({"Tarih": object})
    total = pd.DataFrame([{"Tarih": "Toplam", "Bölge": None, "Kanal": None, "Ciro": 9e9, "Sipariş": 1}])
    results, _ = check(pd.concat([df, total]), fields, today)
    assert problems(results) == {}


def test_renamed_configured_column_does_not_crash(fields, today):
    df = sales(today).rename(columns={"Tarih": "Date", "Ciro": "Revenue"})
    results, _ = check(df, fields, today)
    message = next(r.message for r in results if r.check == "Kolonlar")
    assert "Tarih" in message and "Ciro" in message and "Revenue" in message


def test_whole_metric_empty_on_last_day(fields, today):
    df = sales(today)
    df.loc[last_day(df), "Ciro"] = np.nan
    found = problems(check(df, fields, today)[0])
    assert found["Boş değer"] == FAIL and found["Alışılmadık değer"] == FAIL


@pytest.mark.parametrize("state,hours,expected", [
    ("ok", 2, OK), ("ok", 30, FAIL), ("failed", 30, FAIL), ("running", 30, WARN)])
def test_refresh_state(state, hours, expected, fields, today):
    at = datetime.now(timezone.utc) - timedelta(hours=hours)
    results, _ = run_checks(Snapshot(sales(today), at, state), fields, today)
    assert worst([r for r in results if r.check == "Yenileme"]) == expected


def test_lost_column_without_config(today):
    df = sales(today)
    _, before = check(df, {}, today)
    results, _ = check(lost_column(df), {}, today, runs=[before])
    assert problems(results) == {"Kolonlar": FAIL}


@pytest.mark.parametrize("weird", [
    pd.DataFrame({"Tarih": [None, None], "Ciro": [None, None]}),
    pd.DataFrame({"Tarih": ["abc", "def"], "Ciro": ["x", "y"]}),
    pd.DataFrame({"Tarih": ["2030-01-01"], "Ciro": [1]}),
    pd.DataFrame({"Tarih": [20261215, 20261214], "Ciro": [True, False]}),
    pd.DataFrame({1: [1], 2: [2]}),
])
def test_strange_data_never_crashes(weird, fields, today):
    results, profile = check(weird, fields, today)
    assert results and profile
