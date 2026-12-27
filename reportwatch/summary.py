"""Write the HTML summary."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from .checks import FAIL, OK, SKIP, WARN
from .runner import ReportOutcome

LABELS = {FAIL: "Sorun", WARN: "Uyarı", OK: "Tamam", SKIP: "Atlandı"}
SOURCES = {"microstrategy": "MicroStrategy", "powerbi": "Power BI", "tableau": "Tableau", "file": "Dosya"}
GROUPS = [(FAIL, "Sorun var"), (WARN, "Göz at"), (OK, "Temiz")]


def headline(outcomes: list[ReportOutcome]) -> str:
    fails = sum(o.status == FAIL for o in outcomes)
    warns = sum(o.status == WARN for o in outcomes)
    parts = []
    if fails:
        parts.append(f"{fails} raporda sorun var")
    if warns:
        parts.append(f"{warns} rapora göz atmalısın")
    return ", ".join(parts) or "Tüm raporlar temiz"


def write_summary(outcomes: list[ReportOutcome], folder: Path, now: datetime | None = None) -> Path:
    now = now or datetime.now()
    env = Environment(loader=FileSystemLoader(Path(__file__).parent), autoescape=True)
    html = env.get_template("summary.html.j2").render(
        title=f"Rapor kontrolü {now:%d.%m.%Y}",
        headline=headline(outcomes),
        time=f"{now:%d.%m.%Y %H:%M}",
        outcomes=outcomes, groups=GROUPS, label=LABELS, source=SOURCES,
    )
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{now:%Y-%m-%d}.html").write_text(html, encoding="utf-8")
    latest = folder / "latest.html"
    latest.write_text(html, encoding="utf-8")
    return latest
