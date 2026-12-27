"""CSV / Excel connector, for exports and scheduled report subscriptions."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import load_workbook

from .base import Connector, FetchError, Snapshot


class Files(Connector):
    report_keys = ("path", "sheet", "header_row", "separator", "encoding")
    one_of = ("path",)

    def read(self, report: dict) -> Snapshot:
        path = self._newest(report["path"])
        header = report.get("header_row", 1) - 1
        try:
            if path.suffix.lower() in (".xlsx", ".xlsm"):
                df = read_excel(path, report.get("sheet"), header)
            else:
                # Keep texts such as "#N/A" as they are, so the checks can find them.
                df = pd.read_csv(
                    path,
                    sep=report.get("separator"),
                    engine="python",
                    encoding=report.get("encoding", "utf-8-sig"),
                    header=header,
                    keep_default_na=False,
                    na_values=[""],
                )
        except Exception as e:  # pandas raises many types for broken files
            raise FetchError(f"{path.name} okunamadı: {e}") from e
        modified = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
        return Snapshot(data=df, refreshed_at=modified, refresh_state="ok",
                        notes=[f"Okunan dosya: {path.name}"])

    def _newest(self, pattern: str) -> Path:
        """The path may contain wildcards; the most recently modified match wins."""
        p = Path(self.cfg.get("_base_dir", ".")) / Path(pattern).expanduser()
        matches = [
            m for m in p.parent.glob(p.name)
            if m.is_file() and not m.name.startswith("~$")
        ]
        if not matches:
            raise FetchError(f"Dosya bulunamadı: {p}")
        return max(matches, key=lambda m: m.stat().st_mtime)


def read_excel(path: Path, sheet: str | None, header: int) -> pd.DataFrame:
    """pandas turns error cells such as #DIV/0! into blanks, so the cells are read directly."""
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = [list(r) for r in (book[sheet] if sheet else book.worksheets[0]).iter_rows(values_only=True)]
    finally:
        book.close()
    if len(rows) <= header:
        return pd.DataFrame()
    df = pd.DataFrame(rows[header + 1 :], columns=rows[header])
    df = df.loc[:, [c is not None for c in df.columns]]
    return df.dropna(how="all").reset_index(drop=True).infer_objects()
