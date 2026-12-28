"""Run the whole agent against fake reports, some of them broken on purpose."""
from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ..config import parse_config
from ..runner import run_all
from . import data as d
from .server import PASSWORD, USER, FakeBI, FakeReport

FIELDS = {
    "date_column": "Tarih",
    "key": ["Tarih", "Bölge", "Kanal"],
    "segments": ["Bölge"],
    "metrics": {"Ciro": {"min": 0}, "Sipariş": {"min": 0}},
}


CONTROL = {
    "database": "dwh",
    "sql": """
        SELECT tarih AS "Tarih", bolge AS "Bölge", SUM(ciro) AS "Ciro"
        FROM satis WHERE tarih BETWEEN :start AND :end
        GROUP BY tarih, bolge
    """,
}


def fake_database(path: Path, df) -> str:
    """A SQLite file with the source table of the sales reports. Returns its address."""
    table = df.assign(Tarih=df["Tarih"].dt.strftime("%Y-%m-%d"))
    table.columns = ["tarih", "bolge", "kanal", "ciro", "siparis"]
    db = sqlite3.connect(path)
    table.to_sql("satis", db, index=False, if_exists="replace")
    db.close()
    return f"sqlite:///{path.resolve().as_posix()}"


def sources(url: str) -> dict:
    fast = {"retry_backoff": 0, "poll_seconds": 0}
    return {
        "mstr": {"type": "microstrategy", "base_url": f"{url}/mstr", "project_id": "P1",
                 "username_env": "DEMO_USER", "password_env": "DEMO_PASSWORD", **fast},
        "pbi": {"type": "powerbi", "api_url": f"{url}/pbi", "login_url": f"{url}/pbi",
                "tenant_id_env": "DEMO_USER", "client_id_env": "DEMO_USER",
                "client_secret_env": "DEMO_PASSWORD", **fast},
        "tableau": {"type": "tableau", "server": f"{url}/tableau",
                    "token_name_env": "DEMO_USER", "token_secret_env": "DEMO_PASSWORD", **fast},
        "files": {"type": "file"},
    }


def set_demo_secrets() -> None:
    os.environ.update(DEMO_USER=USER, DEMO_PASSWORD=PASSWORD)


def stamp(hours_ago: float, fmt: str = "%Y-%m-%dT%H:%M:%SZ") -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime(fmt)


def refresh(status: str, hours_ago: float, error: str = "") -> dict:
    entry = {"refreshType": "Scheduled", "status": status, "startTime": stamp(hours_ago + 0.2)}
    if status != "Unknown":
        entry["endTime"] = stamp(hours_ago)
    if error:
        entry["serviceExceptionJson"] = '{"errorCode":"%s"}' % error
    return entry


def run_demo(folder: Path):
    """Returns (outcomes, folder), ready for the summary."""
    today = date.today()
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    set_demo_secrets()

    broken_file = d.excel_error(d.sales(today, 8))
    broken_file.assign(Tarih=broken_file["Tarih"].dt.date).to_excel(folder / "butce.xlsx", index=False)
    os.environ["DEMO_DWH"] = fake_database(folder / "dwh.db", d.sales(today, 1))
    fake = {
        "CIRO": FakeReport(d.small_gap(d.sales(today, 1))),
        "SATIS": FakeReport(d.sales(today, 1)),
        "MAGAZA": FakeReport(d.missing_region(d.sales(today, 2))),
        "STOK": FakeReport(d.stale(d.sales(today, 3)),
                           {"status": 102, "lastUpdateTime": stamp(49, "%m/%d/%Y %H:%M:%S")}),
        "musteri": FakeReport(d.sales(today, 4), {"refreshes": [refresh("Completed", 1)]}),
        "kampanya": FakeReport(d.drop(d.sales(today, 5)), {"refreshes": [refresh("Completed", 2)]}),
        "finans": FakeReport(d.stale(d.sales(today, 6)), {"refreshes": [
            refresh("Failed", 2, "ModelRefreshFailed_CredentialsNotSpecified"), refresh("Completed", 50)]}),
        "web": FakeReport(d.sales(today, 7), {"jobs": [
            {"title": "Web Extract", "id": "j1", "status": "Success", "createdAt": stamp(3), "endedAt": stamp(2.8)}]}),
        "iade": FakeReport(d.region_crash(d.sales(today, 9))),
    }
    reports = [
        {"name": "Günlük Satış", "source": "mstr", "report_id": "SATIS", "control": CONTROL},
        {"name": "Bölge Cirosu", "source": "mstr", "report_id": "CIRO", "control": CONTROL},
        {"name": "Mağaza Performansı", "source": "mstr", "report_id": "MAGAZA"},
        {"name": "Stok Durumu", "source": "mstr", "cube_id": "STOK"},
        {"name": "Silinmiş Rapor", "source": "mstr", "report_id": "YOK"},
        {"name": "Müşteri Özeti", "source": "pbi", "workspace_id": "w", "dataset_id": "musteri", "table": "Satis"},
        {"name": "Kampanya Sonuçları", "source": "pbi", "workspace_id": "w", "dataset_id": "kampanya", "table": "Satis"},
        {"name": "Finans Özeti", "source": "pbi", "workspace_id": "w", "dataset_id": "finans", "table": "Satis"},
        {"name": "Web Trafiği", "source": "tableau", "view_id": "web", "extract_name": "Web Extract"},
        {"name": "İade Analizi", "source": "tableau", "view_id": "iade"},
        {"name": "Bütçe Dosyası", "source": "files", "path": "butce.xlsx"},
    ]
    with FakeBI(fake) as server:
        config = parse_config(
            {"settings": {"output_dir": "."}, "sources": sources(server.url),
             "databases": {"dwh": {"url_env": "DEMO_DWH"}},
             "reports": [{**FIELDS, **r} for r in reports]},
            folder.resolve(),
        )
        return run_all(config, today), folder
