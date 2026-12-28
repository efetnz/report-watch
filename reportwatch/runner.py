"""Fetch every report, check it and remember the outcome."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date

from .checks import FAIL, RANK, Result, run_checks, worst
from .config import Config
from .connectors import CONNECTORS, Connector, FetchError
from .control import Databases
from .history import History

log = logging.getLogger("reportwatch")


@dataclass
class ReportOutcome:
    name: str
    source: str
    status: str
    results: list[Result]
    link: str | None = None
    notes: list[str] = field(default_factory=list)


def open_connectors(config: Config) -> dict[str, Connector]:
    return {name: CONNECTORS[s["type"]](s) for name, s in config.sources.items()}


def run_all(config: Config, today: date | None = None) -> list[ReportOutcome]:
    today = today or date.today()
    connectors = open_connectors(config)
    history = History(config.history_db)
    databases = Databases(config.databases)
    outcomes = []
    try:
        for report in config.reports:
            outcome = _run_one(report, connectors[report["source"]], history, databases, today, config)
            outcome.source = config.sources[report["source"]]["type"]
            log.info("%-4s %s", outcome.status, outcome.name)
            for r in outcome.results:
                if RANK[r.status]:
                    log.info("     - %s: %s", r.check, r.message)
            outcomes.append(outcome)
    finally:
        for connector in connectors.values():
            connector.close()
        databases.close()
        history.close()
    return sorted(outcomes, key=lambda o: -RANK[o.status])


def _run_one(report, connector, history, databases, today, config) -> ReportOutcome:
    name, link = report["name"], report.get("link")
    try:
        snap = connector.fetch(report)
        runs, accepted = history.load(name, today)
        results, profile = run_checks(snap, report, today, config.holidays, runs, accepted, databases)
        status = worst(results)
        history.save(name, today, status, profile)
        return ReportOutcome(name, "", status, results, link, snap.notes)
    except FetchError as e:
        return ReportOutcome(name, "", FAIL, [Result("Rapora erişim", FAIL, str(e))], link)
    except Exception as e:  # one broken report must not stop the others
        log.exception("Unexpected error in %s", name)
        message = f"Rapor kontrol edilemedi: {type(e).__name__}: {e}. Ayrıntı run.log dosyasında."
        return ReportOutcome(name, "", FAIL, [Result("Agent hatası", FAIL, message)], link)
