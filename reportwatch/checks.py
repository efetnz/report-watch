"""All checks. Each one returns results and never raises for bad data.

Reports with a date column are judged on their latest complete period, compared with
earlier periods in the same data. Reports without one are compared with earlier runs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

import pandas as pd

from . import control
from .connectors import Snapshot
from .parsing import is_empty, is_error, to_dates, to_number

OK, SKIP, WARN, FAIL = "ok", "skip", "warn", "fail"
RANK = {OK: 0, SKIP: 0, WARN: 1, FAIL: 2}

DEFAULTS = {
    "max_age_days": 1,  # newest expected data: 1 = yesterday
    "max_refresh_age_hours": 20,  # older than this means this morning's refresh is missing
    "min_rows": 1,
    "warn_pct": 20,  # deviation from the usual level
    "fail_pct": 50,
    "sensitivity": 4,  # how many "usual deviations" away counts as unusual
    "null_increase_pct": 5,  # percentage points
    "restated_pct": 1,
    "decimal": ".",
    "total_labels": ["Total", "Toplam", "Grand Total", "Genel Toplam"],
}
MAX_SEGMENTS = 200


@dataclass
class Result:
    check: str
    status: str
    message: str


@dataclass
class Context:
    """A report's data, prepared once and shared by the checks."""

    cfg: dict
    today: date
    holidays: set[date]
    runs: list[dict]  # profiles of earlier healthy runs, oldest first
    accepted: dict | None  # profile the user accepted as the new normal
    df: pd.DataFrame
    dates: pd.Series | None = None
    periods: list[pd.Timestamp] = field(default_factory=list)  # complete periods
    current: pd.Timestamp | None = None
    daily: bool = False
    baseline: list[pd.Timestamp] = field(default_factory=list)
    numbers: dict[str, pd.Series] = field(default_factory=dict)
    dropped_totals: int = 0

    @property
    def latest(self) -> pd.DataFrame:
        return self.df if self.current is None else self.df[self.dates == self.current]

    @property
    def when(self) -> str:
        return "Bugünkü raporda" if self.current is None else f"{day(self.current)} verisinde"


# ---------------------------------------------------------------- formatting

def day(d) -> str:
    return pd.Timestamp(d).strftime("%d.%m.%Y")


def num(x: float) -> str:
    text = f"{x:,.0f}" if abs(x) >= 100 or float(x).is_integer() else f"{x:,.2f}"
    return text.translate(str.maketrans(",.", ".,"))


def names(items, limit: int = 5) -> str:
    items = [str(i) for i in items]
    extra = f" ve {len(items) - limit} tane daha" if len(items) > limit else ""
    return ", ".join(items[:limit]) + extra


# --------------------------------------------------------------- preparation

def metric_options(cfg: dict) -> dict[str, dict]:
    metrics = cfg.get("metrics") or {}
    if isinstance(metrics, list):
        return {m: {} for m in metrics}
    return {m: options or {} for m, options in metrics.items()}


def prepare(df, cfg, today, holidays=(), runs=(), accepted=None) -> Context:
    df = df.reset_index(drop=True)
    df.columns = [str(c).strip() for c in df.columns]

    labels = {t.lower() for t in cfg["total_labels"]}
    is_total = pd.Series(False, index=df.index)
    for c in df.select_dtypes("object"):
        is_total |= df[c].map(lambda v: isinstance(v, str) and v.strip().lower() in labels).astype(bool)
    df = df[~is_total].reset_index(drop=True)

    ctx = Context(cfg, today, set(holidays), list(runs), accepted, df,
                  dropped_totals=int(is_total.sum()))
    for metric in metric_options(cfg):
        if metric in df:
            ctx.numbers[metric] = to_number(df[metric], cfg["decimal"])

    column = cfg.get("date_column")
    if column in df and len(df):
        dates = to_dates(df[column], today, cfg.get("date_format"))
        if dates.notna().any():
            ctx.dates = dates
            _choose_periods(ctx)
    return ctx


def _choose_periods(ctx: Context) -> None:
    now = pd.Timestamp(ctx.today)
    known = sorted(ctx.dates.dropna().unique())
    past = [d for d in known if d <= now]
    recent = [d for d in past if past and (past[-1] - d).days < 28]
    ctx.daily = len(recent) >= 10

    if ctx.daily or len(past) < 3:
        # Today's data is usually partial, so it is only judged when the config asks for it.
        cutoff = now if ctx.cfg["max_age_days"] == 0 else now - pd.Timedelta(days=1)
        ctx.periods = [d for d in past if d <= cutoff]
    else:
        # Weekly or monthly data: a period is complete once its full length has passed.
        gap = pd.Series(past).diff().median()
        ctx.periods = [d for d in past if d + gap <= now]
    if not ctx.periods:
        ctx.periods = past
    if not ctx.periods:
        return
    ctx.current = ctx.periods[-1]

    earlier = ctx.periods[:-1]
    if ctx.accepted and ctx.accepted.get("current"):
        start = pd.Timestamp(ctx.accepted["current"])
        earlier = [d for d in earlier if d >= start]
    earlier = [d for d in earlier if d.date() not in ctx.holidays]
    if ctx.daily:
        same = [d for d in earlier
                if d.weekday() == ctx.current.weekday() and (ctx.current - d).days <= 63][-8:]
        if len(same) >= 4:
            ctx.baseline = same
            return
        weekend = ctx.current.weekday() >= 5
        earlier = [d for d in earlier if (d.weekday() >= 5) == weekend]
    ctx.baseline = earlier[-14:] if len(earlier) >= 5 else []


# -------------------------------------------------------------------- checks

def check_refresh(ctx: Context, snap: Snapshot) -> list[Result]:
    name = "Yenileme"
    if snap.refresh_state == "failed":
        detail = f" Hata: {snap.refresh_message}." if snap.refresh_message else ""
        last = f" Son başarılı yenileme: {local(snap.refreshed_at)}." if snap.refreshed_at else ""
        return [Result(name, FAIL, f"Son yenileme başarısız oldu.{detail}{last}")]
    if snap.refresh_state == "running":
        return [Result(name, WARN, "Yenileme hâlâ sürüyor, sonuçlar eksik olabilir.")]
    if snap.refreshed_at is None:
        return [Result(name, SKIP, "Yenileme zamanı bu kaynaktan alınamadı.")]
    age = (datetime.now().astimezone() - snap.refreshed_at).total_seconds() / 3600
    text = f"Son yenileme: {local(snap.refreshed_at)}"
    if age > ctx.cfg["max_refresh_age_hours"]:
        return [Result(name, FAIL, f"Rapor bu sabah yenilenmemiş. {text} ({age:.0f} saat önce).")]
    return [Result(name, OK, f"{text}.")]


def local(ts: datetime) -> str:
    return ts.astimezone().strftime("%d.%m.%Y %H:%M")


def check_structure(ctx: Context) -> list[Result]:
    cfg, have = ctx.cfg, list(ctx.df.columns)
    wanted = [cfg.get("date_column"), *cfg.get("key", []), *cfg.get("segments", []),
              *metric_options(cfg), *cfg.get("required_columns", [])]
    missing = [c for c in dict.fromkeys(wanted) if c and c not in have]
    out = []
    if ctx.runs:
        before = ctx.runs[-1]["columns"]
        missing += [c for c in before if c not in have and c not in missing]
        new = [c for c in have if c not in before]
        if new:
            out.append(Result("Kolonlar", WARN, f"Yeni kolon gelmiş: {names(new)}."))
    if missing:
        out.append(Result("Kolonlar", FAIL,
                          f"Kolon eksik: {names(missing)}. Gelen kolonlar: {names(have, 12)}."))
    return out or [Result("Kolonlar", OK, f"{len(have)} kolon, beklenen yapıda.")]


def check_rows(ctx: Context) -> list[Result]:
    n, low = len(ctx.df), ctx.cfg["min_rows"]
    if n == 0:
        return [Result("Satır sayısı", FAIL, "Rapor boş geldi.")]
    if n < low:
        return [Result("Satır sayısı", FAIL, f"{num(n)} satır geldi, en az {num(low)} bekleniyordu.")]
    return [Result("Satır sayısı", OK, f"{num(n)} satır.")]


def _working_days(ctx: Context, before: pd.Timestamp) -> set[int]:
    """Weekdays on which this report normally has data. Needs three weeks to learn."""
    window = [d for d in ctx.periods if 0 <= (before - d).days < 56]
    if not window or (before - window[0]).days < 20:
        return set(range(7))
    counts = pd.Series([d.weekday() for d in window]).value_counts()
    return {int(w) for w, n in counts.items() if n >= 2}


def check_dates(ctx: Context) -> list[Result]:
    column = ctx.cfg.get("date_column")
    if not column:
        return [Result("Güncellik", SKIP, "date_column verilmemiş, veri tarihi kontrol edilmedi.")]
    if column not in ctx.df:
        return []  # reported by check_structure
    if ctx.dates is None or not ctx.periods:
        sample = names(ctx.df[column].dropna().unique()[:3])
        return [Result("Güncellik", FAIL,
                       f"'{column}' tarihe çevrilemedi (örnek: {sample}). date_format ekle.")]
    out = []
    newest = max(d for d in ctx.dates.dropna() if d <= pd.Timestamp(ctx.today))
    expected = pd.Timestamp(ctx.today) - pd.Timedelta(days=ctx.cfg["max_age_days"])
    if ctx.daily:
        weekdays = _working_days(ctx, ctx.current)
        while expected.weekday() not in weekdays or expected.date() in ctx.holidays:
            expected -= pd.Timedelta(days=1)
    if newest < expected:
        out.append(Result("Güncellik", FAIL,
                          f"Veri eski: son tarih {day(newest)}, {day(expected)} bekleniyordu."))
    else:
        out.append(Result("Güncellik", OK, f"Son veri tarihi {day(newest)}."))

    if ctx.daily:
        out += _check_gaps(ctx)
    bad = int((ctx.dates.isna() & ~ctx.df[column].map(is_empty)).sum())
    if bad:
        out.append(Result("Tarihler", WARN, f"{num(bad)} satırda tarih okunamadı."))
    future = ctx.dates[ctx.dates > pd.Timestamp(ctx.today)]
    if len(future) and not ctx.cfg.get("allow_future"):
        out.append(Result("Tarihler", WARN,
                          f"{num(len(future))} satır ileri tarihli (en son {day(future.max())})."))
    return out


def _check_gaps(ctx: Context) -> list[Result]:
    start = max(ctx.current - pd.Timedelta(days=14), ctx.periods[0])
    if ctx.accepted and ctx.accepted.get("current"):
        start = max(start, pd.Timestamp(ctx.accepted["current"]))
    have, weekdays = set(ctx.periods), _working_days(ctx, ctx.current)
    missing = [d for d in pd.date_range(start, ctx.current)
               if d not in have and d.weekday() in weekdays and d.date() not in ctx.holidays]
    if missing:
        return [Result("Eksik gün", FAIL, f"Arada veri olmayan gün var: {names(map(day, missing))}.")]
    return [Result("Eksik gün", OK, "Son 14 günde boşluk yok.")]


def check_errors(ctx: Context) -> list[Result]:
    out = []
    latest = ctx.latest
    for c in latest.select_dtypes(["object", "float"]):
        found = latest[c][latest[c].map(is_error).astype(bool)]
        if len(found):
            out.append(Result("Hatalı değer", FAIL,
                              f"'{c}' kolonunda {num(len(found))} hatalı değer var ({names(found.unique(), 3)})."))
    for metric, values in ctx.numbers.items():
        raw = latest[metric]
        bad = raw[values.loc[latest.index].isna() & ~raw.map(is_empty) & ~raw.map(is_error)]
        if len(bad):
            out.append(Result("Hatalı değer", FAIL,
                              f"'{metric}' sayı olmalı ama {num(len(bad))} satır sayıya çevrilemedi "
                              f"(örnek: {names(bad.unique(), 3)})."))
    return out or [Result("Hatalı değer", OK, "Hata kodu veya bozuk sayı yok.")]


def _empty_pct(df: pd.DataFrame) -> dict[str, float]:
    if not len(df):
        return {}
    return {c: float(df[c].map(is_empty).mean() * 100) for c in df.columns}


def check_empty(ctx: Context, profile: dict) -> list[Result]:
    now = profile["empty_pct"]
    if ctx.baseline:
        usual = _empty_pct(ctx.df[ctx.dates.isin(ctx.baseline)])
    elif len(ctx.runs) >= 3:
        past = pd.DataFrame([r["empty_pct"] for r in ctx.runs[-30:]])
        usual = past.median().dropna().to_dict()
    else:
        usual = {}
    out = []
    for c, pct in now.items():
        limit = ctx.cfg.get("max_empty_pct", {}).get(c)
        if limit is not None:
            if pct > limit:
                out.append(Result("Boş değer", FAIL,
                                  f"{ctx.when} '{c}' %{num(pct)} boş, sınır %{num(limit)}."))
        elif c in usual:
            if pct - usual[c] > ctx.cfg["null_increase_pct"]:
                status = FAIL if pct - usual[c] > 25 else WARN
                out.append(Result("Boş değer", status,
                                  f"{ctx.when} '{c}' %{num(pct)} boş, normalde %{num(usual[c])}."))
        elif pct == 100:
            out.append(Result("Boş değer", WARN, f"{ctx.when} '{c}' tamamen boş."))
    if out:
        return out
    if not usual:
        return [Result("Boş değer", SKIP, "Karşılaştıracak geçmiş henüz yok.")]
    return [Result("Boş değer", OK, "Boş değer oranı normal.")]


def check_duplicates(ctx: Context) -> list[Result]:
    key = [c for c in ctx.cfg.get("key", []) if c in ctx.df]
    if ctx.cfg.get("key") and len(key) < len(ctx.cfg["key"]):
        return []  # a missing key column is reported by check_structure
    dup = ctx.df.duplicated(key or None, keep="first")
    n = int(dup.sum())
    if not n:
        return [Result("Mükerrer satır", OK, "Tekrar eden satır yok.")]
    if key:
        example = names(f"{k}={v}" for k, v in ctx.df.loc[dup, key].iloc[0].items())
        return [Result("Mükerrer satır", FAIL,
                       f"{num(n)} satır {' + '.join(key)} bazında tekrar ediyor (örnek: {example}).")]
    return [Result("Mükerrer satır", WARN, f"{num(n)} satır birebir tekrar ediyor.")]


def check_limits(ctx: Context) -> list[Result]:
    out, limited = [], False
    for metric, options in metric_options(ctx.cfg).items():
        if metric not in ctx.numbers:
            continue
        values = ctx.numbers[metric].loc[ctx.latest.index]
        for bound, word in (("min", "altında"), ("max", "üstünde")):
            if options.get(bound) is None:
                continue
            limited = True
            bad = values[values < options[bound]] if bound == "min" else values[values > options[bound]]
            if len(bad):
                worst = bad.min() if bound == "min" else bad.max()
                out.append(Result("Sınır", FAIL,
                                  f"{ctx.when} '{metric}' {num(len(bad))} satırda {num(options[bound])} "
                                  f"sınırının {word} (en uç: {num(worst)})."))
    if not out and limited:
        out.append(Result("Sınır", OK, "Tüm değerler tanımlı sınırların içinde."))
    return out


def deviation(value: float, past: list[float], cfg: dict) -> tuple[str, float, float]:
    """Compare with the median of the past. Returns status, usual value and change in %."""
    s = pd.Series(past, dtype=float)
    usual = float(s.median())
    # The 5% floor keeps very stable metrics from alarming on tiny moves.
    spread = max(1.4826 * float((s - usual).abs().median()), 0.05 * abs(usual))
    if spread == 0:
        return (OK if value == usual else WARN), usual, 0.0 if value == usual else float("inf")
    change = (value - usual) / abs(usual) * 100 if usual else float("inf")
    if abs(value - usual) / spread <= cfg["sensitivity"] or abs(change) < cfg["warn_pct"]:
        return OK, usual, change
    return (FAIL if abs(change) >= cfg["fail_pct"] else WARN), usual, change


def _describe(label: str, value: float, usual: float, change: float) -> str:
    if change == float("inf"):
        return f"{label}: {num(value)}, normalde {num(usual)}."
    arrow = "düşük" if change < 0 else "yüksek"
    return f"{label}: {num(value)}, normalde yaklaşık {num(usual)} (%{num(abs(change))} {arrow})."


def _series(ctx: Context, metric: str | None) -> pd.Series:
    """Metric per period; None counts rows. Missing totals stay missing instead of becoming 0."""
    if metric is None:
        return ctx.df.groupby(ctx.dates).size().astype(float)
    grouped = ctx.numbers[metric].groupby(ctx.dates)
    if metric_options(ctx.cfg)[metric].get("agg") == "mean":
        return grouped.mean()
    return grouped.sum(min_count=1)


def check_level(ctx: Context, profile: dict) -> list[Result]:
    """Is today's level unusual compared with the past?"""
    name = "Alışılmadık değer"
    if ctx.current is not None and ctx.current.date() in ctx.holidays:
        return [Result(name, SKIP, f"{day(ctx.current)} tatil, karşılaştırma yapılmadı.")]
    out, compared = [], 0
    for metric in (None, *ctx.numbers):
        label = metric or "Satır sayısı"
        value = profile["totals"].get(label)
        if value is None:
            if metric and len(ctx.latest):
                out.append(Result(name, FAIL, f"{ctx.when} '{label}' için hiç değer yok."))
            continue
        if ctx.current is not None:
            series = _series(ctx, metric)
            past = [float(series[d]) for d in ctx.baseline if d in series and pd.notna(series[d])]
        else:
            past = [r["totals"][label] for r in ctx.runs[-30:] if r["totals"].get(label) is not None]
        if len(past) < 4:
            continue
        compared += 1
        status, usual, change = deviation(value, past, ctx.cfg)
        if status != OK:
            out.append(Result(name, status, f"{ctx.when} {_describe(label, value, usual, change)}"))
    if out:
        return out
    if not compared:
        return [Result(name, SKIP, "Karşılaştıracak yeterli geçmiş henüz yok.")]
    totals = "; ".join(f"{k}: {num(v)}" for k, v in profile["totals"].items() if v is not None)
    return [Result(name, OK, f"Değerler normal seviyede. {totals}.")]


def check_segments(ctx: Context, profile: dict) -> list[Result]:
    """Did a region, store or channel vanish, appear or collapse?"""
    out, compared = [], False
    for c in ctx.cfg.get("segments", []):
        if c not in ctx.df:
            continue
        now = set(profile["segments"][c])
        if ctx.baseline:
            days = ctx.dates.groupby(ctx.df[c]).agg(lambda s: s[s.isin(ctx.baseline)].nunique())
            usual = {str(k) for k, n in days.items() if n >= 0.8 * len(ctx.baseline)}
            ever = {str(v) for v in ctx.df.loc[ctx.dates < ctx.current, c].dropna().unique()}
        elif len(ctx.runs) >= 3:
            lists = [r["segments"].get(c, []) for r in ctx.runs[-10:]]
            counts = pd.Series([v for values in lists for v in values], dtype=object).value_counts()
            usual = {k for k, n in counts.items() if n >= 0.8 * len(lists)}
            ever = set(counts.index)
        else:
            continue
        compared = True
        gone, new = sorted(usual - now), sorted(now - ever)
        if gone:
            out.append(Result("Eksik kırılım", FAIL, f"{ctx.when} '{c}' içinde yok: {names(gone)}."))
        if new and len(ever) < MAX_SEGMENTS:
            out.append(Result("Yeni kırılım", WARN, f"{ctx.when} '{c}' için ilk kez görülen: {names(new)}."))
        if ctx.baseline and ctx.current.date() not in ctx.holidays:
            out += _segment_levels(ctx, c, usual & now)
    if out:
        return out
    if not ctx.cfg.get("segments"):
        return []
    if not compared:
        return [Result("Kırılımlar", SKIP, "Karşılaştıracak geçmiş henüz yok.")]
    return [Result("Kırılımlar", OK, f"{names(ctx.cfg['segments'])}: hepsi yerinde.")]


def _segment_levels(ctx: Context, column: str, usual: set[str]) -> list[Result]:
    """Large moves inside one segment can hide in a normal looking total."""
    out = []
    for metric, options in metric_options(ctx.cfg).items():
        if metric not in ctx.numbers or options.get("agg") == "mean":
            continue
        table = ctx.numbers[metric].groupby([ctx.dates, ctx.df[column].astype(str)]).sum().unstack()
        base = table.reindex(ctx.baseline)
        share = base.median() / base.median().sum()
        hits = []
        for segment in sorted(usual):
            past = base[segment].dropna().tolist()
            if share[segment] < 0.05 or len(past) < 4:
                continue
            value = float(table.loc[ctx.current, segment])
            status, normal, change = deviation(value, past, ctx.cfg)
            if status == FAIL:
                hits.append((segment, value, normal, change))
        # When most segments move together the total check already reports it.
        if hits and len(hits) <= max(1, len(usual) // 2):
            out += [Result("Kırılımda sıçrama", WARN,
                           f"{ctx.when} {column}={s}, " + _describe(metric, v, n, ch))
                    for s, v, n, ch in hits]
    return out


def check_restated(ctx: Context, profile: dict) -> list[Result]:
    """Did already closed days change since the last run?"""
    if ctx.current is None or not ctx.numbers:
        return []
    name = "Geçmiş değişimi"
    if not ctx.runs or not ctx.runs[-1].get("daily"):
        return [Result(name, SKIP, "İlk çalışma, önceki kayıt yok.")]
    before = ctx.runs[-1]
    # The last few days may still receive late records.
    closed = pd.Timestamp(before["current"]) - pd.Timedelta(days=3)
    out = []
    for metric, old in before["daily"].items():
        now = profile["daily"].get(metric)
        if now is None:
            continue
        changed = [d for d, v in old.items()
                   if d in now and pd.Timestamp(d) <= closed
                   and abs(now[d] - v) > abs(v) * ctx.cfg["restated_pct"] / 100 + 1e-9]
        if changed:
            d = max(changed)
            out.append(Result(name, WARN,
                              f"'{metric}' geçmişe dönük {len(changed)} günde değişmiş "
                              f"(örnek {day(d)}: {num(old[d])} → {num(now[d])})."))
    return out or [Result(name, OK, "Kapanmış günler değişmemiş.")]


def check_control(ctx: Context, databases: control.Databases | None, earlier: list[Result]) -> list[Result]:
    """Compare the last closed days with the report's own control query."""
    options = ctx.cfg.get("control")
    if not options:
        return []
    name = "Veritabanı karşılaştırması"
    # A report that is already known to be stale or broken is not worth a query.
    blocking = [r.check for r in earlier if r.status == FAIL
                and r.check in ("Yenileme", "Satır sayısı", "Kolonlar", "Güncellik")]
    blocking += [r.check for r in earlier if r.status == WARN and r.check == "Yenileme"]
    if blocking:
        return [Result(name, SKIP, f"Önce şu sorun çözülmeli, sorgu çalıştırılmadı: {names(blocking)}.")]
    options = {**control.DEFAULTS, **options}
    try:
        return _compare_with_database(ctx, databases, options, name)
    except control.ControlError as e:
        return [Result(name, WARN, f"Karşılaştırma yapılamadı. {e}")]


def _compare_with_database(ctx: Context, databases, options: dict, name: str) -> list[Result]:
    start = end = None
    rows = pd.Series(True, index=ctx.df.index)
    if ctx.current is not None:
        if len(ctx.periods) > 1 and pd.Series(ctx.periods).diff().median() > pd.Timedelta(days=3):
            return [Result(name, SKIP, "Şimdilik yalnızca günlük raporlarda yapılıyor.")]
        first = max(ctx.current - pd.Timedelta(days=options["days"] - 1), ctx.periods[0])
        rows = ctx.dates.between(first, ctx.current)
        start, end = first.date(), ctx.current.date()

    database = control.match_columns(
        databases.query(options["database"], options["sql"], start, end), list(ctx.df.columns))
    metrics = [m for m in ctx.numbers if m in database]
    if not metrics:
        raise control.ControlError(f"Sorgu şu kolonlardan en az birini döndürmeli: {names(ctx.numbers)}.")
    if not len(database):
        return [Result(name, FAIL, f"Veritabanında {_span(start, end)} için hiç kayıt yok, raporda var.")]

    date_column = ctx.cfg.get("date_column")
    keys = [c for c in database.columns if c not in metrics]
    report = ctx.df.loc[rows, keys].copy()
    for c in keys:
        if c == date_column:
            report[c] = ctx.dates[rows].dt.strftime("%d.%m.%Y")
            database[c] = to_dates(database[c], ctx.today).dt.strftime("%d.%m.%Y")
        else:
            database[c] = database[c].map(control.label)
            report[c] = report[c].map(control.label)
    for m in metrics:
        report[m] = ctx.numbers[m][rows]
        database[m] = to_number(database[m].map(lambda v: float(v) if isinstance(v, Decimal) else v))

    out, compared = [], 0
    for m in metrics:
        mean = metric_options(ctx.cfg)[m].get("agg") == "mean"
        differences, compared, shared = control.compare(report, database, keys, m, mean, options["tolerance_pct"])
        if keys and not shared:
            raise control.ControlError(
                "Kırılım değerleri hiç eşleşmiyor. "
                f"Raporda: {', '.join(report[keys].iloc[0])}. Sorguda: {', '.join(database[keys].iloc[0])}.")
        if differences:
            shown = "; ".join(_difference(d) for d in differences[:3])
            more = f"; ve {len(differences) - 3} fark daha" if len(differences) > 3 else ""
            out.append(Result(name, FAIL,
                              f"'{m}' tutmuyor ({compared} karşılaştırmada {len(differences)} fark). {shown}{more}."))
    return out or [Result(name, OK, f"{names(metrics)}: {_span(start, end)} için veritabanıyla aynı "
                                    f"({compared} karşılaştırma).")]


def _span(start, end) -> str:
    if start is None:
        return "bu rapor"
    return day(end) if start == end else f"{day(start)} - {day(end)}"


def _difference(d: control.Difference) -> str:
    where = ", ".join(d.where)
    if d.report is None:
        return f"{where}: raporda yok, veritabanında {num(d.database)}"
    if d.database is None:
        return f"{where}: raporda {num(d.report)}, veritabanında yok"
    text = f"{where}: raporda {num(d.report)}, veritabanında {num(d.database)}"
    if not d.database:
        return text
    change = (d.report - d.database) / abs(d.database) * 100
    return f"{text} (%{num(abs(change))} {'eksik' if change < 0 else 'fazla'})"


# ----------------------------------------------------------------- all of it

def build_profile(ctx: Context) -> dict:
    """The small summary stored after each run. It holds totals, not rows."""
    latest = ctx.latest
    totals: dict[str, float | None] = {"Satır sayısı": float(len(latest))}
    for metric, options in metric_options(ctx.cfg).items():
        if metric in ctx.numbers:
            values = ctx.numbers[metric].loc[latest.index].dropna()
            mean = options.get("agg") == "mean"
            totals[metric] = float(values.mean() if mean else values.sum()) if len(values) else None
    daily = {}
    if ctx.current is not None:
        for metric in ctx.numbers:
            series = _series(ctx, metric).dropna()
            series = series[series.index <= ctx.current].tail(35)
            daily[metric] = {d.strftime("%Y-%m-%d"): float(v) for d, v in series.items()}
    return {
        "columns": list(ctx.df.columns),
        "current": None if ctx.current is None else ctx.current.strftime("%Y-%m-%d"),
        "totals": totals,
        "daily": daily,
        "empty_pct": _empty_pct(latest),
        "segments": {c: sorted(latest[c].dropna().astype(str).unique())[:MAX_SEGMENTS]
                     for c in ctx.cfg.get("segments", []) if c in ctx.df},
    }


def run_checks(snap: Snapshot, cfg: dict, today: date, holidays=(), runs=(), accepted=None, databases=None):
    """Return (results, profile) for one report."""
    cfg = {**DEFAULTS, **cfg}
    ctx = prepare(snap.data, cfg, today, holidays, runs, accepted)
    profile = build_profile(ctx)
    results = check_refresh(ctx, snap) + check_rows(ctx)
    if len(ctx.df):
        results += (
            check_structure(ctx)
            + check_dates(ctx)
            + check_errors(ctx)
            + check_empty(ctx, profile)
            + check_duplicates(ctx)
            + check_limits(ctx)
            + check_level(ctx, profile)
            + check_segments(ctx, profile)
            + check_restated(ctx, profile)
        )
    results += check_control(ctx, databases, results)
    if ctx.dropped_totals:
        results.append(Result("Toplam satırları", OK, f"{ctx.dropped_totals} toplam satırı hesaba katılmadı."))
    return results, profile


def worst(results: list[Result]) -> str:
    return max((r.status for r in results), key=RANK.get, default=OK) if any(
        RANK[r.status] for r in results) else OK
