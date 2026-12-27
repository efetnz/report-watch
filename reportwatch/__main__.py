"""Command line: python -m reportwatch run | columns | accept | demo"""
from __future__ import annotations

import argparse
import logging
import sys
import webbrowser
from pathlib import Path

from .checks import FAIL
from .config import Config, ConfigError, load_config
from .connectors import FetchError
from .history import History
from .runner import open_connectors, run_all
from .summary import headline, write_summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reportwatch", description="BI raporlarını kontrol eder.")
    parser.add_argument("--config", default="config.yaml", help="ayar dosyası (varsayılan: config.yaml)")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="tüm raporları kontrol et ve özeti yaz")
    run.add_argument("--open", action="store_true", help="özeti tarayıcıda aç")
    columns = commands.add_parser("columns", help="bir raporun kolonlarını göster (ayar yazarken)")
    columns.add_argument("report")
    accept = commands.add_parser("accept", help="raporun son halini yeni normal kabul et")
    accept.add_argument("report")
    demo = commands.add_parser("demo", help="sahte raporlarla dene")
    demo.add_argument("--open", action="store_true", help="özeti tarayıcıda aç")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)

    if args.command == "demo":
        from .demo import run_demo

        return _finish(*run_demo(Path("demo_output")), args.open)
    try:
        config = load_config(args.config)
        if args.command == "run":
            _log_to_file(config)
            return _finish(run_all(config), config.output_dir, args.open)
        if args.command == "columns":
            return _columns(config, _find(config, args.report))
        return _accept(config, _find(config, args.report))
    except (ConfigError, FetchError) as e:
        print(f"Hata: {e}", file=sys.stderr)
        return 2


def _finish(outcomes, folder: Path, open_browser: bool) -> int:
    path = write_summary(outcomes, folder)
    print(f"\n{headline(outcomes)}. Özet: {path.resolve()}")
    if open_browser:
        webbrowser.open(path.resolve().as_uri())
    return 1 if any(o.status == FAIL for o in outcomes) else 0


def _log_to_file(config: Config) -> None:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(config.output_dir / "run.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logging.getLogger().addHandler(handler)


def _find(config: Config, name: str) -> dict:
    for report in config.reports:
        if report["name"] == name:
            return report
    raise ConfigError(f"'{name}' adlı rapor yok. Tanımlı olanlar: {', '.join(r['name'] for r in config.reports)}")


def _columns(config: Config, report: dict) -> int:
    connector = open_connectors(config)[report["source"]]
    try:
        snap = connector.fetch(report)
    finally:
        connector.close()
    print(f"{len(snap.data)} satır\n")
    for c in snap.data.columns:
        sample = ", ".join(str(v) for v in snap.data[c].dropna().unique()[:3])
        print(f"  {c}  (örnek: {sample})")
    return 0


def _accept(config: Config, report: dict) -> int:
    history = History(config.history_db)
    when = history.accept(report["name"])
    history.close()
    if not when:
        print("Bu rapor için kayıtlı çalışma yok.", file=sys.stderr)
        return 2
    print(f"'{report['name']}' raporunun {when} tarihli hali yeni normal kabul edildi.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
