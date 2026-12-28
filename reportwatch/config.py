"""Load and validate config.yaml and .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from . import control
from .checks import DEFAULTS, metric_options
from .connectors import CONNECTORS

CHECK_KEYS = {
    *DEFAULTS, "date_column", "date_format", "key", "segments", "metrics",
    "required_columns", "max_empty_pct", "allow_future", "control",
}
METRIC_KEYS = {"min", "max", "agg"}
CONTROL_KEYS = {"database", "sql", *control.DEFAULTS}
LIST_KEYS = ("key", "segments", "required_columns", "total_labels")


class ConfigError(Exception):
    pass


@dataclass
class Config:
    sources: dict[str, dict]
    reports: list[dict]
    history_db: Path
    output_dir: Path
    holidays: list[date]
    databases: dict[str, dict] = field(default_factory=dict)


def load_env(path: Path) -> None:
    """Read KEY=VALUE lines. Variables that are already set win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and value.strip() and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def load_config(path: Path | str) -> Config:
    path = Path(path).resolve()
    if not path.exists():
        raise ConfigError(f"{path} bulunamadı. config.example.yaml dosyasını config.yaml olarak kopyala.")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path.name} okunamadı, yazım hatası var: {e}") from e
    load_env(path.parent / ".env")
    return parse_config(raw, path.parent)


def parse_config(raw: dict, base: Path) -> Config:
    if not isinstance(raw, dict):
        raise ConfigError("Ayar dosyası 'sources' ve 'reports' bölümlerinden oluşmalı.")
    _unknown(raw, {"settings", "sources", "databases", "defaults", "reports"}, "Ayar dosyası")
    settings = raw.get("settings") or {}
    _unknown(settings, {"history_db", "output_dir", "holidays"}, "settings")
    defaults = raw.get("defaults") or {}
    _unknown(defaults, set(DEFAULTS), "defaults")

    sources = raw.get("sources") or {}
    for name, source in sources.items():
        where = f"sources.{name}"
        if not isinstance(source, dict) or source.get("type") not in CONNECTORS:
            raise ConfigError(f"{where}: type şunlardan biri olmalı: {', '.join(CONNECTORS)}.")
        missing = [k for k in CONNECTORS[source["type"]].required if not source.get(k)]
        if missing:
            raise ConfigError(f"{where}: eksik ayar: {', '.join(missing)}.")
        source["_base_dir"] = base

    databases = raw.get("databases") or {}
    for name, database in databases.items():
        if not isinstance(database, dict) or not database.get("url_env"):
            raise ConfigError(f"databases.{name}: url_env eksik. Adres .env dosyasında durmalı.")
        _unknown(database, {"url_env", "timeout_seconds"}, f"databases.{name}")

    reports, seen = [], set()
    for i, report in enumerate(raw.get("reports") or [], 1):
        if not isinstance(report, dict) or not report.get("name"):
            raise ConfigError(f"{i}. raporun 'name' alanı yok.")
        name = report["name"] = str(report["name"])
        if name in seen:
            raise ConfigError(f"'{name}' adı iki kez kullanılmış.")
        seen.add(name)
        if report.get("source") not in sources:
            raise ConfigError(f"'{name}': source '{report.get('source')}' tanımlı değil.")
        connector = CONNECTORS[sources[report["source"]]["type"]]
        _unknown(report, {"name", "source", "link", *connector.report_keys, *CHECK_KEYS}, f"'{name}'")
        if sum(bool(report.get(k)) for k in connector.one_of) != 1:
            raise ConfigError(f"'{name}': şunlardan tam olarak biri gerekli: {', '.join(connector.one_of)}.")
        for key in connector.report_keys:
            if key.endswith(("workspace_id", "dataset_id")) and not report.get(key):
                raise ConfigError(f"'{name}': {key} eksik.")
        for key in LIST_KEYS:
            if key in report and not isinstance(report[key], list):
                raise ConfigError(f"'{name}': {key} bir liste olmalı, örnek: [Bölge].")
        if isinstance(report.get("metrics"), dict):
            for metric, options in report["metrics"].items():
                _unknown(options or {}, METRIC_KEYS, f"'{name}' / {metric}")
        if "control" in report:
            _check_control(report, databases)
        reports.append({**defaults, **report})
    if not reports:
        raise ConfigError("Ayar dosyasında hiç rapor yok.")

    try:
        holidays = [d if isinstance(d, date) else date.fromisoformat(str(d))
                    for d in settings.get("holidays") or []]
    except ValueError as e:
        raise ConfigError(f"holidays: tarihler 2027-01-01 biçiminde olmalı ({e}).") from e
    return Config(
        sources=sources,
        reports=reports,
        history_db=base / settings.get("history_db", "data/history.db"),
        output_dir=base / settings.get("output_dir", "output"),
        holidays=holidays,
        databases=databases,
    )


def _check_control(report: dict, databases: dict) -> None:
    where, options = f"'{report['name']}' / control", report["control"]
    if not isinstance(options, dict) or not options.get("sql"):
        raise ConfigError(f"{where}: sql eksik.")
    _unknown(options, CONTROL_KEYS, where)
    if options.get("database") not in databases:
        raise ConfigError(f"{where}: database '{options.get('database')}' databases bölümünde tanımlı değil.")
    if not metric_options(report):
        raise ConfigError(f"{where}: karşılaştırma için raporda metrics tanımlı olmalı.")
    days, tolerance = options.get("days", 1), options.get("tolerance_pct", 0)
    if not isinstance(days, int) or not 1 <= days <= 60:
        raise ConfigError(f"{where}: days 1 ile 60 arasında bir tam sayı olmalı.")
    if not isinstance(tolerance, (int, float)) or tolerance < 0:
        raise ConfigError(f"{where}: tolerance_pct sıfır veya pozitif bir sayı olmalı.")
    problem = control.query_problem(str(options["sql"]))
    if problem:
        raise ConfigError(f"{where}: {problem}.")
    used = control.used_params(options["sql"])
    # Without a date range the query would scan the whole table every morning.
    if report.get("date_column") and not ("start" in used and used & {"end", "next_day"}):
        raise ConfigError(
            f"{where}: sorgu tarihi sınırlamalı, örnek: WHERE tarih >= :start AND tarih < :next_day.")
    if used and not report.get("date_column"):
        raise ConfigError(f"{where}: :start ve :end kullanmak için raporda date_column gerekli.")


def _unknown(section: dict, allowed: set[str], where: str) -> None:
    """A misspelled option would silently switch a check off, so it is an error."""
    extra = sorted(set(section) - allowed)
    if extra:
        raise ConfigError(f"{where}: bilinmeyen ayar: {', '.join(map(str, extra))}.")
