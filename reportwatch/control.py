"""Compare a report with the numbers a control query returns from the database."""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from datetime import date

import pandas as pd
from sqlalchemy import Date, bindparam, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

DEFAULTS = {"days": 5, "tolerance_pct": 0.5}
MAX_ROWS = 200_000
TIMEOUT_SECONDS = 300
PARAMS = ("start", "end", "next_day")
_WRITES = re.compile(
    r"\b(insert|update|delete|merge|drop|alter|truncate|create|replace\s+into|into|grant|revoke|exec|execute|call)\b",
    re.IGNORECASE,
)


class ControlError(Exception):
    """The comparison could not be made. The message is shown to the user."""


# ------------------------------------------------------------------ the query

def _code_only(sql: str) -> str:
    """The query without comments, string literals and quoted names."""
    return re.sub(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"[^\"]*\"|\[[^\]]*\]|`[^`]*`", " ", sql, flags=re.DOTALL)


def used_params(sql: str) -> set[str]:
    return {p for p in PARAMS if re.search(rf"(?<![:\w]):{p}\b", _code_only(sql))}


def query_problem(sql: str) -> str | None:
    """Why this query is not accepted, or None. The database user should be read-only as well."""
    code = _code_only(sql).strip().rstrip(";").strip()
    if not re.match(r"(select|with)\b", code, re.IGNORECASE):
        return "yalnızca SELECT sorgusu yazılabilir"
    if ";" in code:
        return "tek bir sorgu olmalı"
    found = _WRITES.search(code)
    return f"sorguda '{found.group(0)}' kullanılamaz, yalnızca okuma yapılabilir" if found else None


class Databases:
    """Runs control queries. Reports that share a query share its result."""

    def __init__(self, cfg: dict[str, dict]):
        self.cfg = cfg
        self._engines: dict = {}
        self._results: dict[tuple, pd.DataFrame | ControlError] = {}

    def query(self, name: str, sql: str, start: date | None, end: date | None) -> pd.DataFrame:
        key = (name, " ".join(sql.split()), start, end)
        if key not in self._results:
            try:
                self._results[key] = self._run(name, sql, start, end)
            except ControlError as e:
                self._results[key] = e
        result = self._results[key]
        if isinstance(result, ControlError):
            raise result
        return result.copy()

    def _engine(self, name: str):
        if name not in self._engines:
            variable = self.cfg[name]["url_env"]
            url = os.environ.get(variable)
            if not url:
                raise ControlError(f"{variable} tanımlı değil. .env dosyasına ekle.")
            try:
                self._engines[name] = create_engine(url)
            except ModuleNotFoundError as e:
                raise ControlError(f"Veritabanı sürücüsü kurulu değil: pip install {e.name}") from e
            except SQLAlchemyError as e:
                raise ControlError(f"{variable} içindeki veritabanı adresi geçersiz.") from e
        return self._engines[name]

    def _run(self, name: str, sql: str, start, end) -> pd.DataFrame:
        engine = self._engine(name)
        values = {"start": start, "end": end, "next_day": end and end + pd.Timedelta(days=1).to_pytimedelta()}
        used = used_params(sql)
        statement = text(sql.strip().rstrip(";")).bindparams(
            *(bindparam(p, value=values[p], type_=Date) for p in used))
        box: dict = {}

        def work():
            try:
                with engine.connect() as connection:  # never committed
                    result = connection.execute(statement)
                    box["rows"] = result.fetchmany(MAX_ROWS + 1)
                    box["columns"] = list(result.keys())
            except Exception as e:  # drivers raise their own types
                box["error"] = e

        # A hanging database must not hold back the morning summary.
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        limit = self.cfg[name].get("timeout_seconds", TIMEOUT_SECONDS)
        thread.join(limit)
        if thread.is_alive():
            raise ControlError(f"Sorgu {limit} saniyede bitmedi.")
        if "error" in box:
            e = box["error"]
            message = " ".join(str(getattr(e, "orig", None) or e).split())
            if engine.url.password:
                message = message.replace(str(engine.url.password), "***")
            raise ControlError(f"Sorgu çalışmadı: {message[:300]}")
        if len(box["rows"]) > MAX_ROWS:
            raise ControlError(f"Sorgu {MAX_ROWS} satırdan fazla döndürdü. GROUP BY ile özetle.")
        return pd.DataFrame([tuple(r) for r in box["rows"]], columns=box["columns"])

    def close(self) -> None:
        for engine in self._engines.values():
            engine.dispose()


# ------------------------------------------------------------- the comparison

@dataclass
class Difference:
    where: tuple[str, ...]  # for example ("25.12.2026", "Ege")
    report: float | None  # None: this group is missing there
    database: float | None

    @property
    def size(self) -> float:
        return abs((self.report or 0) - (self.database or 0))


def match_columns(result: pd.DataFrame, wanted: list[str]) -> pd.DataFrame:
    """Rename query columns to the report's names. Some databases change upper and lower case."""
    names = {c.casefold(): c for c in wanted}
    renamed = {c: c if c in wanted else names.get(str(c).casefold()) for c in result.columns}
    unknown = [str(c) for c, target in renamed.items() if target is None]
    if unknown:
        raise ControlError(
            f"Sorgunun döndürdüğü kolon raporda yok: {', '.join(unknown)}. "
            f"AS ile raporun kolon adını ver ({', '.join(wanted[:8])}).")
    out = result.rename(columns=renamed)
    if out.columns.duplicated().any():
        raise ControlError("Sorgu aynı adla birden fazla kolon döndürüyor.")
    return out


def label(value) -> str:
    """The same code can arrive as 12, 12.0 or '12'."""
    if value is None or pd.isna(value):
        return "(boş)"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip() or "(boş)"


def compare(report: pd.DataFrame, database: pd.DataFrame, keys: list[str], metric: str,
            mean: bool, tolerance_pct: float) -> tuple[list[Difference], int, int]:
    """Returns (differences, largest first; compared groups; groups found on both sides).

    Both tables hold text keys and a numeric metric.
    """
    def totals(df: pd.DataFrame) -> pd.Series:
        groups = df.groupby(keys)[metric] if keys else None
        if mean and (len(df) if groups is None else groups.size().max()) > 1:
            raise ControlError(
                f"'{metric}' bir oran, toplanamaz. Sorgu ve rapor aynı kırılımda, tekil satırlar döndürmeli.")
        if groups is None:
            return pd.Series({("toplam",): df[metric].sum(min_count=1)})
        out = groups.sum(min_count=1)
        out.index = [k if isinstance(k, tuple) else (k,) for k in out.index]
        return out

    ours, theirs = totals(report).to_dict(), totals(database).to_dict()
    out = []
    for where in ours.keys() | theirs.keys():
        a, b = (None if v is None or pd.isna(v) else float(v) for v in (ours.get(where), theirs.get(where)))
        # Half a cent covers rounding in the report.
        if abs((a or 0) - (b or 0)) > abs(b or 0) * tolerance_pct / 100 + 0.005:
            out.append(Difference(where, a, b))
    out.sort(key=lambda d: (-d.size, d.where))
    return out, len(ours.keys() | theirs.keys()), len(ours.keys() & theirs.keys())
