from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from reportwatch.__main__ import main
from reportwatch.config import ConfigError, load_config, parse_config
from reportwatch.demo import FIELDS, run_demo
from reportwatch.demo.data import drop, sales
from reportwatch.history import History
from reportwatch.runner import run_all

ROOT = Path(__file__).parent.parent


def config(folder, **report):
    return parse_config({"sources": {"f": {"type": "file"}},
                         "reports": [{"name": "R", "source": "f", "path": "r.csv", **FIELDS, **report}]}, folder)


def test_demo_finds_exactly_the_broken_reports(tmp_path):
    outcomes, _ = run_demo(tmp_path / "demo")
    status = {o.name: o.status for o in outcomes}
    healthy = {"Günlük Satış", "Müşteri Özeti", "Web Trafiği"}
    found = {o.name: {r.check for r in o.results if r.status in ("fail", "warn")} for o in outcomes}
    assert found["Bölge Cirosu"] == {"Veritabanı karşılaştırması"}
    assert {n for n, s in status.items() if s == "ok"} == healthy
    assert len(status) == 11


def test_failed_run_never_becomes_the_new_normal(tmp_path, today):
    cfg = config(tmp_path)
    for i in range(3):
        day = today + timedelta(days=i)
        df = sales(day, days=70 + i)
        (drop(df) if i == 1 else df).to_csv(tmp_path / "r.csv", index=False)
        run_all(cfg, day)
    history = History(cfg.history_db)
    runs, accepted = history.load("R", today + timedelta(days=9))
    assert len(runs) == 2 and accepted is None
    history.accept("R")
    assert history.load("R", today + timedelta(days=9))[1] is not None
    history.close()


def test_one_crashing_report_does_not_stop_the_rest(tmp_path, today, monkeypatch):
    sales(today).to_csv(tmp_path / "r.csv", index=False)
    cfg = config(tmp_path)
    cfg.reports = [{**cfg.reports[0], "name": "bad"}, cfg.reports[0]]
    real = History.load
    monkeypatch.setattr(History, "load", lambda self, name, day: 1 / 0 if name == "bad" else real(self, name, day))
    outcomes = run_all(cfg, today)
    assert [(o.name, o.status) for o in outcomes] == [("bad", "fail"), ("R", "ok")]


def test_command_line(tmp_path, capsys, today):
    from datetime import date

    sales(date.today()).to_csv(tmp_path / "r.csv", index=False)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"sources": {"f": {"type": "file"}}, "reports": [
        {"name": "<b>R</b>", "source": "f", "path": "r.csv", **FIELDS}]}, allow_unicode=True), encoding="utf-8")
    base = ["--config", str(path)]
    assert main([*base, "run"]) == 0
    html = (tmp_path / "output/latest.html").read_text(encoding="utf-8")
    assert "Tüm raporlar temiz" in html and "<b>R</b>" not in html
    assert main([*base, "columns", "<b>R</b>"]) == 0
    assert "Bölge" in capsys.readouterr().out
    assert main([*base, "accept", "<b>R</b>"]) == 0
    assert main([*base, "accept", "yok"]) == 2
    assert main(["--config", str(tmp_path / "yok.yaml"), "run"]) == 2


@pytest.mark.parametrize("change,message", [
    ({"metrik": ["Ciro"]}, "metrik"), ({"source": "x"}, "tanımlı değil"),
    ({"path": None}, "path"), ({"key": "Tarih"}, "liste"), ({"metrics": {"Ciro": {"mim": 0}}}, "mim")])
def test_config_mistakes_are_explained(change, message, tmp_path):
    with pytest.raises(ConfigError, match=message):
        config(tmp_path, **change)


def test_example_config_is_valid():
    assert load_config(ROOT / "config.example.yaml").reports
