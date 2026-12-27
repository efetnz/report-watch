"""MicroStrategy (Strategy One) connector, REST API v2 for reports and cubes."""
from __future__ import annotations

import time

import pandas as pd

from .base import Connector, FetchError, Snapshot, parse_utc

PAGE_SIZE = 5000
READY = 1
PROMPT = 2
CUBE_PROCESSING = 1  # bit in the cube status


class MicroStrategy(Connector):
    required = ("base_url", "project_id", "username_env", "password_env")
    report_keys = ("report_id", "cube_id")
    one_of = ("report_id", "cube_id")

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.base = cfg["base_url"].rstrip("/")

    def login(self) -> None:
        r = self.call(
            "POST",
            f"{self.base}/api/auth/login",
            "MicroStrategy girişi",
            json={
                "loginMode": self.cfg.get("login_mode", 1),  # 1 standard, 16 LDAP
                "username": self.secret("username_env"),
                "password": self.secret("password_env"),
            },
        )
        token = r.headers.get("X-MSTR-AuthToken")
        if not token:
            raise FetchError("MicroStrategy girişi: sunucu token döndürmedi. base_url'i kontrol et.")
        # Session cookies are also required; requests.Session keeps them.
        self.http.headers["X-MSTR-AuthToken"] = token
        self.http.headers["X-MSTR-ProjectID"] = self.cfg["project_id"]

    def logout(self) -> None:
        self.http.post(f"{self.base}/api/auth/logout", timeout=10)

    def read(self, report: dict) -> Snapshot:
        kind, object_id = (
            ("cubes", report["cube_id"]) if report.get("cube_id") else ("reports", report["report_id"])
        )
        snap = Snapshot(data=self._grid(kind, object_id))
        if kind == "cubes":
            try:
                self._cube_info(object_id, snap)
            except FetchError as e:
                snap.notes.append(f"Küp bilgisi okunamadı. {e}")
        return snap

    def _grid(self, kind: str, object_id: str) -> pd.DataFrame:
        url = f"{self.base}/api/v2/{kind}/{object_id}/instances"
        body = self.call(
            "POST", url, "Rapor açılamadı", params={"offset": 0, "limit": PAGE_SIZE}, json={}
        ).json()
        url = f"{url}/{body.get('instanceId')}"
        deadline = time.monotonic() + self.cfg.get("max_wait_seconds", 600)
        while "data" not in body:
            if body.get("status") == PROMPT:
                raise FetchError(
                    "Rapor prompt cevabı bekliyor. Prompt'suz bir kopyasını kaydedip onun ID'sini kullan."
                )
            if time.monotonic() > deadline:
                raise FetchError("Rapor zamanında tamamlanmadı.")
            time.sleep(self.cfg.get("poll_seconds", 3))
            body = self.call("GET", url, "Rapor açılamadı", params={"offset": 0, "limit": PAGE_SIZE}).json()

        pages = [parse_grid(body)]
        total = body["data"]["paging"]["total"]
        for offset in range(PAGE_SIZE, total, PAGE_SIZE):
            page = self.call("GET", url, "Rapor açılamadı", params={"offset": offset, "limit": PAGE_SIZE})
            pages.append(parse_grid(page.json()))
        df = pd.concat(pages, ignore_index=True)
        if len(df) != total:
            raise FetchError(f"Rapor eksik okundu: {total} satırdan {len(df)} tanesi geldi.")
        return df

    def _cube_info(self, cube_id: str, snap: Snapshot) -> None:
        r = self.call("GET", f"{self.base}/api/cubes/", "Küp bilgisi", params={"id": cube_id})
        info = (r.json().get("cubesInfos") or [{}])[0]
        snap.refreshed_at = parse_cube_time(info.get("lastUpdateTime"))
        snap.refresh_state = "running" if int(info.get("status") or 0) & CUBE_PROCESSING else "unknown"


def parse_cube_time(text: str | None):
    """The timestamp format follows the server locale. The value is in UTC."""
    for fmt in ("%m/%d/%Y %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        ts = pd.to_datetime(text, format=fmt, utc=True, errors="coerce")
        if text and not pd.isna(ts):
            return ts.to_pydatetime()
    return parse_utc(text)


def parse_grid(body: dict) -> pd.DataFrame:
    """Turn the v2 grid JSON into a table with one column per attribute form and metric.

    Rows hold positions into the element lists of the definition. Metrics can sit on
    either axis, so attributes are read from the other one.
    """
    grid = body["definition"]["grid"]
    metric_axis = (grid.get("metricsPosition") or {}).get("axis", "columns")
    attribute_axis = "rows" if metric_axis == "columns" else "columns"
    attributes = grid.get(attribute_axis) or []
    metric_units = grid.get(metric_axis) or []

    if len(metric_units) > 1 or any(u.get("type") not in (None, "attribute") for u in attributes):
        raise FetchError(
            "Rapor çapraz tablo düzeninde. Tüm attribute'ları satıra alan bir kopyasını kullan."
        )
    metrics = [e["name"] for e in metric_units[0]["elements"]] if metric_units else []

    headers = body["data"]["headers"][attribute_axis]
    values = body["data"]["metricValues"]["raw"]
    if metric_axis == "rows":
        headers = [list(x) for x in zip(*headers)]
        values = [list(x) for x in zip(*values)]

    data: dict[str, list] = {}
    for i, attribute in enumerate(attributes):
        forms = [f["name"] for f in attribute.get("forms", [])] or [attribute["name"]]
        elements = [e.get("formValues") or [e.get("name")] for e in attribute["elements"]]
        for j, form in enumerate(forms):
            column = attribute["name"] if len(forms) == 1 else f"{attribute['name']}@{form}"
            # Totals carry a single label even when the attribute has several forms.
            data[column] = [elements[row[i]][min(j, len(elements[row[i]]) - 1)] for row in headers]
    for i, metric in enumerate(metrics):
        data[metric] = [row[i] for row in values]
    return pd.DataFrame(data)
