"""Power BI connector: refresh history plus a DAX query on the dataset."""
from __future__ import annotations

import json

import pandas as pd

from .base import Connector, FetchError, Snapshot, parse_utc


class PowerBI(Connector):
    required = ("tenant_id_env", "client_id_env", "client_secret_env")
    report_keys = ("workspace_id", "dataset_id", "table", "dax")
    one_of = ("table", "dax")

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.api = cfg.get("api_url", "https://api.powerbi.com").rstrip("/")
        self.auth = cfg.get("login_url", "https://login.microsoftonline.com").rstrip("/")

    def login(self) -> None:
        r = self.call(
            "POST",
            f"{self.auth}/{self.secret('tenant_id_env')}/oauth2/v2.0/token",
            "Power BI girişi",
            data={
                "grant_type": "client_credentials",
                "client_id": self.secret("client_id_env"),
                "client_secret": self.secret("client_secret_env"),
                "scope": "https://analysis.windows.net/powerbi/api/.default",
            },
        )
        self.http.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    def read(self, report: dict) -> Snapshot:
        base = (
            f"{self.api}/v1.0/myorg/groups/{report['workspace_id']}"
            f"/datasets/{report['dataset_id']}"
        )
        snap = Snapshot(data=self._query(base, report))
        try:
            self._refresh_info(base, snap)
        except FetchError as e:
            snap.notes.append(f"Yenileme geçmişi okunamadı. {e}")
        return snap

    def _refresh_info(self, base: str, snap: Snapshot) -> None:
        r = self.call("GET", f"{base}/refreshes", "Yenileme geçmişi", params={"$top": 10})
        # "Disabled" entries were skipped by a selective refresh, so they say nothing.
        runs = [x for x in r.json().get("value", []) if x.get("status") != "Disabled"]
        done = [x for x in runs if x.get("status") == "Completed"]
        if done:
            snap.refreshed_at = parse_utc(done[0].get("endTime"))
        if not runs:
            return
        last = runs[0]
        if last["status"] == "Completed":
            snap.refresh_state = "ok"
        elif last["status"] == "Failed":
            snap.refresh_state = "failed"
            snap.refresh_message = _error_code(last.get("serviceExceptionJson"))
        elif not last.get("endTime"):
            # The API reports a refresh in progress as "Unknown" without an endTime.
            snap.refresh_state = "running"

    def _query(self, base: str, report: dict) -> pd.DataFrame:
        table = str(report.get("table", "")).replace("'", "''")
        dax = report.get("dax") or f"EVALUATE '{table}'"
        r = self.call(
            "POST",
            f"{base}/executeQueries",
            "Power BI sorgusu",
            json={"queries": [{"query": dax}], "serializerSettings": {"includeNulls": True}},
        )
        body = r.json()
        result = (body.get("results") or [{}])[0]
        tables = result.get("tables") or [{}]
        # Too many rows still returns HTTP 200, with partial data and an error object.
        error = body.get("error") or result.get("error") or tables[0].get("error")
        if error:
            raise FetchError(
                f"Power BI sorgusu eksik veya hatalı sonuç döndürdü: {_message(error)} "
                "Satır sınırı aşıldıysa 'dax' ile veriyi özetle ya da son günlerle sınırla."
            )
        df = pd.DataFrame(tables[0].get("rows", []))
        short = [c[c.rfind("[") + 1 : -1] if c.endswith("]") else c for c in df.columns]
        if len(set(short)) == len(short):
            df.columns = short
        return df


def _message(error: dict) -> str:
    details = error.get("details") or error.get("pbi.error", {}).get("details") or ""
    text = error.get("message") or json.dumps(details, ensure_ascii=False) or error.get("code", "")
    return " ".join(str(text).split())[:300]


def _error_code(raw: str | None) -> str:
    try:
        return json.loads(raw or "{}").get("errorCode", "")
    except ValueError:
        return str(raw)[:200]
