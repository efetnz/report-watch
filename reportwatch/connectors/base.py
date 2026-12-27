"""Shared pieces of every connector."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

TIMEOUT = (10, 300)  # seconds: connect, read


class FetchError(Exception):
    """The report could not be read. The message is shown to the user."""


@dataclass
class Snapshot:
    """What a connector returns for one report."""

    data: pd.DataFrame
    refreshed_at: datetime | None = None  # timezone aware
    refresh_state: str = "unknown"  # ok | failed | running | unknown
    refresh_message: str = ""
    notes: list[str] = field(default_factory=list)


class Connector:
    """One connection to a BI tool, shared by all of its reports."""

    required: tuple[str, ...] = ()  # keys the source must have in the config
    report_keys: tuple[str, ...] = ()  # report options this connector understands
    one_of: tuple[str, ...] = ()  # a report needs exactly one of these

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.http = requests.Session()
        retry = Retry(
            total=3,
            backoff_factor=cfg.get("retry_backoff", 2),
            status_forcelist=(429, 502, 503, 504),
            allowed_methods=None,
            raise_on_status=False,
        )
        self.http.mount("https://", HTTPAdapter(max_retries=retry))
        self.http.mount("http://", HTTPAdapter(max_retries=retry))
        self.http.verify = cfg.get("verify_ssl", True)
        self._logged_in = False
        self._login_error: FetchError | None = None

    def fetch(self, report: dict) -> Snapshot:
        # A failed login is remembered: retrying it for every report could lock the account.
        if self._login_error:
            raise self._login_error
        if not self._logged_in:
            try:
                self.login()
            except FetchError as e:
                self._login_error = e
                raise
            except requests.RequestException as e:
                self._login_error = FetchError(f"Sunucuya bağlanılamadı: {_short(e)}")
                raise self._login_error from e
            self._logged_in = True
        try:
            return self.read(report)
        except requests.RequestException as e:
            raise FetchError(f"Sunucuya bağlanılamadı: {_short(e)}") from e

    def login(self) -> None:
        pass

    def read(self, report: dict) -> Snapshot:
        raise NotImplementedError

    def logout(self) -> None:
        pass

    def close(self) -> None:
        if self._logged_in:
            try:
                self.logout()
            except requests.RequestException:
                pass
        self.http.close()

    def secret(self, key: str) -> str:
        """Read a secret from the environment variable named in the config."""
        name = self.cfg[key]
        value = os.environ.get(name)
        if not value:
            raise FetchError(f"{name} tanımlı değil. .env dosyasına ekle.")
        return value

    def call(self, method: str, url: str, what: str, **kwargs) -> requests.Response:
        """Send a request and turn HTTP errors into a readable FetchError."""
        r = self.http.request(method, url, timeout=TIMEOUT, **kwargs)
        if r.ok:
            return r
        reason = {
            401: "giriş reddedildi (kullanıcı adı, şifre veya token hatalı ya da süresi dolmuş)",
            403: "erişim izni yok",
            404: "bulunamadı (ID yanlış ya da silinmiş olabilir)",
        }.get(r.status_code, f"sunucu HTTP {r.status_code} döndü")
        detail = " ".join(r.text.split())[:300]
        raise FetchError(f"{what}: {reason}." + (f" Sunucu mesajı: {detail}" if detail else ""))


def _short(e: Exception) -> str:
    return " ".join(str(e).split())[:200]


def parse_utc(text: str | None) -> datetime | None:
    """Parse an API timestamp that is documented to be in UTC."""
    if not text:
        return None
    ts = pd.to_datetime(text, utc=True, errors="coerce")
    return None if pd.isna(ts) else ts.to_pydatetime()
