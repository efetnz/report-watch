"""Tableau Server / Cloud connector: view data as CSV plus extract refresh jobs."""
from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import quoteattr

import pandas as pd

from .base import Connector, FetchError, Snapshot, parse_utc

NS = {"t": "http://tableau.com/api"}
NAMES, VALUES = "Measure Names", "Measure Values"


class Tableau(Connector):
    required = ("server", "token_name_env", "token_secret_env")
    report_keys = ("view_id", "extract_name")
    one_of = ("view_id",)

    def login(self) -> None:
        self.api = f"{self.cfg['server'].rstrip('/')}/api/{self.cfg.get('api_version', '3.21')}"
        body = (
            "<tsRequest><credentials"
            f" personalAccessTokenName={quoteattr(self.secret('token_name_env'))}"
            f" personalAccessTokenSecret={quoteattr(self.secret('token_secret_env'))}>"
            f"<site contentUrl={quoteattr(self.cfg.get('site', ''))} /></credentials></tsRequest>"
        )
        r = self.call(
            "POST",
            f"{self.api}/auth/signin",
            "Tableau girişi",
            data=body.encode(),
            headers={"Content-Type": "application/xml", "Accept": "application/xml"},
        )
        credentials = ET.fromstring(r.content).find("t:credentials", NS)
        self.site = f"{self.api}/sites/{credentials.find('t:site', NS).get('id')}"
        self.http.headers["X-Tableau-Auth"] = credentials.get("token")

    def logout(self) -> None:
        self.http.post(f"{self.api}/auth/signout", timeout=10)

    def read(self, report: dict) -> Snapshot:
        r = self.call("GET", f"{self.site}/views/{report['view_id']}/data", "Tableau görünümü")
        text = r.content.decode("utf-8-sig")
        if text.strip():
            df = pd.read_csv(io.StringIO(text), keep_default_na=False, na_values=[""])
        else:
            df = pd.DataFrame()
        snap = Snapshot(data=widen_measures(df))
        if report.get("extract_name"):
            try:
                self._extract_job(report["extract_name"], snap)
            except FetchError as e:
                snap.notes.append(f"Extract yenileme durumu okunamadı (site yöneticisi izni ister). {e}")
        return snap

    def _extract_job(self, name: str, snap: Snapshot) -> None:
        if "," in name:
            raise FetchError("extract_name virgül içeremez; Tableau filtreleri virgülle ayırıyor.")
        since = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        r = self.call(
            "GET",
            f"{self.site}/jobs",
            "Tableau işleri",
            params={
                "filter": f"jobType:eq:refresh_extracts,title:eq:{name},createdAt:gt:{since}",
                "pageSize": 100,
            },
            headers={"Accept": "application/xml"},
        )
        jobs = ET.fromstring(r.content).findall(".//t:backgroundJob", NS)
        if not jobs:
            snap.notes.append(f"'{name}' adlı extract için son 3 günde yenileme kaydı bulunamadı.")
            return
        jobs.sort(key=lambda j: j.get("createdAt") or "", reverse=True)
        last = jobs[0]
        if last.get("status") == "Failed":
            snap.refresh_state = "failed"
        elif not last.get("endedAt"):
            snap.refresh_state = "running"
        else:
            snap.refresh_state = "ok"
        done = [j for j in jobs if j.get("endedAt") and j.get("status") != "Failed"]
        if done:
            snap.refreshed_at = parse_utc(done[0].get("endedAt"))


def widen_measures(df: pd.DataFrame) -> pd.DataFrame:
    """Views with several measures arrive in long form. Give each measure its own column."""
    if NAMES not in df.columns or VALUES not in df.columns:
        return df
    keys = [c for c in df.columns if c not in (NAMES, VALUES)]
    work = df.copy()
    # Repeated rows must survive, otherwise the duplicate check would never see them.
    work["_n"] = work.groupby(keys + [NAMES], dropna=False).cumcount()
    work["_row"] = work.groupby(keys + ["_n"], dropna=False, sort=False).ngroup()
    wide = work.pivot(index="_row", columns=NAMES, values=VALUES)
    first = work.drop_duplicates("_row").set_index("_row")[keys]
    return first.join(wide).reset_index(drop=True)
