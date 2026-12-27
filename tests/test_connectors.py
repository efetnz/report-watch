import pandas as pd
import pytest

from reportwatch.connectors import CONNECTORS, FetchError
from reportwatch.connectors import microstrategy
from reportwatch.demo import refresh, sources, stamp
from reportwatch.demo.data import sales
from reportwatch.demo.server import FakeBI, FakeReport
from reportwatch.parsing import to_dates, to_number


def connect(url, source, **extra):
    cfg = {**sources(url)[source], **extra}
    return CONNECTORS[cfg["type"]](cfg)


def same_data(got: pd.DataFrame, want: pd.DataFrame, today):
    assert set(got.columns) == set(want.columns)
    got = got.assign(Tarih=to_dates(got["Tarih"], today))
    for c in ("Ciro", "Sipariş"):
        got[c] = to_number(got[c])
    order = ["Tarih", "Bölge", "Kanal"]
    pd.testing.assert_frame_equal(
        got[want.columns].sort_values(order).reset_index(drop=True),
        want.sort_values(order).reset_index(drop=True), check_dtype=False)


PBI = {"workspace_id": "w", "dataset_id": "x", "table": "Satis"}
OPTIONS = {"mstr": {"report_id": "x"}, "pbi": PBI, "tableau": {"view_id": "x"}}


@pytest.mark.parametrize("source", OPTIONS)
def test_data_arrives_unchanged(source, today, monkeypatch):
    monkeypatch.setattr(microstrategy, "PAGE_SIZE", 100)  # forces paging
    df = sales(today)
    with FakeBI({"x": FakeReport(df, {"refreshes": []})}) as bi:
        connector = connect(bi.url, source)
        same_data(connector.fetch(OPTIONS[source]).data, df, today)
        connector.close()


@pytest.mark.parametrize("source", OPTIONS)
def test_wrong_password_is_tried_once(source, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "wrong")
    with FakeBI({}) as bi:
        connector = connect(bi.url, source)
        for _ in range(3):
            with pytest.raises(FetchError, match="giriş reddedildi"):
                connector.fetch(OPTIONS[source])
        assert len(bi.requests) == 1


@pytest.mark.parametrize("source", OPTIONS)
def test_unknown_report(source):
    with FakeBI({}) as bi, pytest.raises(FetchError, match="bulunamadı"):
        connect(bi.url, source).fetch(OPTIONS[source])


def test_server_down():
    with pytest.raises(FetchError, match="bağlanılamadı"):
        connect("http://127.0.0.1:9", "mstr").fetch({"report_id": "x"})


def test_missing_secret(monkeypatch):
    monkeypatch.delenv("DEMO_PASSWORD")
    with pytest.raises(FetchError, match="DEMO_PASSWORD"):
        connect("http://127.0.0.1:9", "mstr").fetch({"report_id": "x"})


def test_microstrategy_slow_and_prompted(today):
    df = sales(today, days=5)
    with FakeBI({"s": FakeReport(df, {"slow": True}), "p": FakeReport(df, {"prompted": True})}) as bi:
        connector = connect(bi.url, "mstr")
        assert len(connector.fetch({"report_id": "s"}).data) == len(df)
        with pytest.raises(FetchError, match="prompt"):
            connector.fetch({"report_id": "p"})


def test_microstrategy_metrics_on_rows_and_several_forms():
    body = {
        "definition": {"grid": {
            "metricsPosition": {"axis": "rows", "index": 0},
            "columns": [{"name": "Store", "type": "attribute", "forms": [{"name": "ID"}, {"name": "DESC"}],
                         "elements": [{"formValues": ["1", "Ankara"]}, {"formValues": ["Total"]}]}],
            "rows": [{"type": "templateMetrics", "elements": [{"name": "Revenue"}, {"name": "Cost"}]}]}},
        "data": {"headers": {"columns": [[0, 1]], "rows": [[0], [1]]},
                 "metricValues": {"raw": [[10, 11], [5, 6]]}},
    }
    df = microstrategy.parse_grid(body)
    assert df.to_dict("list") == {"Store@ID": ["1", "Total"], "Store@DESC": ["Ankara", "Total"],
                                  "Revenue": [10, 11], "Cost": [5, 6]}


@pytest.mark.parametrize("fmt", ["%m/%d/%Y %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"])
def test_cube_time_formats(fmt):
    ts = pd.Timestamp("2026-12-16 05:30:00", tz="UTC")
    assert microstrategy.parse_cube_time(ts.strftime(fmt)) == ts


def test_powerbi_refresh_states(today):
    def state(*entries):
        bi.reports["x"] = FakeReport(sales(today, days=3), {"refreshes": list(entries)})
        return connector.fetch(PBI)

    with FakeBI({}) as bi:
        connector = connect(bi.url, "pbi")
        assert state(refresh("Completed", 1)).refresh_state == "ok"
        assert state(refresh("Unknown", 0), refresh("Completed", 24)).refresh_state == "running"
        failed = state(refresh("Failed", 1, "Boom"), refresh("Completed", 25))
        assert (failed.refresh_state, failed.refresh_message) == ("failed", "Boom")
        assert failed.refreshed_at is not None


def test_powerbi_truncated_result_is_not_trusted(today):
    with FakeBI({"x": FakeReport(sales(today, days=3), {"truncated": True, "refreshes": []})}) as bi:
        with pytest.raises(FetchError, match="100000 rows"):
            connect(bi.url, "pbi").fetch(PBI)


def test_tableau_failed_extract_and_duplicates(today):
    df = sales(today, days=3)
    df = pd.concat([df, df.iloc[:2]])
    jobs = [{"title": "E", "id": "1", "status": "Failed", "createdAt": stamp(2), "endedAt": stamp(1.9)},
            {"title": "E", "id": "2", "status": "Success", "createdAt": stamp(26), "endedAt": stamp(25)}]
    with FakeBI({"x": FakeReport(df, {"jobs": jobs})}) as bi:
        snap = connect(bi.url, "tableau").fetch({"view_id": "x", "extract_name": "E"})
    assert snap.refresh_state == "failed" and snap.refreshed_at is not None
    assert len(snap.data) == len(df)


@pytest.mark.parametrize("suffix", ["xlsx", "csv"])
def test_files_keep_error_cells(suffix, tmp_path):
    df = pd.DataFrame({"Bölge": ["Ege", "Marmara", "Akdeniz"], "Ciro": ["#DIV/0!", 5, "#N/A"]})
    path = tmp_path / f"rapor_1.{suffix}"
    df.to_excel(path, index=False) if suffix == "xlsx" else df.to_csv(path, index=False)
    connector = CONNECTORS["file"]({"type": "file", "_base_dir": tmp_path})
    got = connector.fetch({"path": f"rapor_*.{suffix}"}).data
    assert [str(v) for v in got["Ciro"]] == ["#DIV/0!", "5", "#N/A"]
    with pytest.raises(FetchError, match="bulunamadı"):
        connector.fetch({"path": "yok.csv"})
