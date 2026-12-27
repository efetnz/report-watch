"""Run history in a local SQLite file."""
from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

from .checks import FAIL


class History:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS runs (
                report TEXT, run_date TEXT, status TEXT, profile TEXT,
                accepted INTEGER DEFAULT 0, PRIMARY KEY (report, run_date))"""
        )

    def save(self, report: str, run_date: date, status: str, profile: dict) -> None:
        """One row per report and day; a second run on the same day replaces the first."""
        with self.db:
            self.db.execute(
                """INSERT INTO runs (report, run_date, status, profile) VALUES (?, ?, ?, ?)
                   ON CONFLICT (report, run_date)
                   DO UPDATE SET status = excluded.status, profile = excluded.profile""",
                (report, run_date.isoformat(), status, json.dumps(profile, ensure_ascii=False)),
            )

    def load(self, report: str, before: date) -> tuple[list[dict], dict | None]:
        """Earlier runs to compare with, and the last accepted profile.

        Failed runs are left out, so a broken report never becomes the new normal,
        unless the user accepted it.
        """
        rows = self.db.execute(
            "SELECT status, profile, accepted FROM runs WHERE report = ?"
            " AND (run_date < ? OR accepted = 1) ORDER BY run_date",
            (report, before.isoformat()),
        ).fetchall()
        accepted_at = max((i for i, r in enumerate(rows) if r[2]), default=None)
        accepted = json.loads(rows[accepted_at][1]) if accepted_at is not None else None
        rows = rows[accepted_at or 0:]
        return [json.loads(p) for status, p, ok in rows if status != FAIL or ok], accepted

    def accept(self, report: str) -> str | None:
        """Mark the latest run as the new normal. Returns its date, or None if there is none."""
        row = self.db.execute("SELECT MAX(run_date) FROM runs WHERE report = ?", (report,)).fetchone()
        if not row[0]:
            return None
        with self.db:
            self.db.execute(
                "UPDATE runs SET accepted = 1 WHERE report = ? AND run_date = ?", (report, row[0])
            )
        return row[0]

    def close(self) -> None:
        self.db.close()
