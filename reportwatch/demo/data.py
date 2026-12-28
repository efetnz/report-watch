"""Realistic fake report data, plus the faults that break it."""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

REGIONS = {"Marmara": 0.40, "Ege": 0.22, "İç Anadolu": 0.20, "Akdeniz": 0.18}
CHANNELS = ("Mağaza", "Online")
WEEKDAY = (0.90, 0.88, 0.92, 1.00, 1.15, 1.35, 1.20)  # Monday first


def sales(today: date, seed: int = 0, days: int = 70, noise: float = 0.05) -> pd.DataFrame:
    """Daily sales up to yesterday, with weekly rhythm, slow growth and noise."""
    rng = np.random.default_rng(seed)
    rows = []
    for i, d in enumerate(pd.date_range(end=pd.Timestamp(today) - pd.Timedelta(days=1), periods=days)):
        level = 1_000_000 * WEEKDAY[d.weekday()] * (1 + 0.001 * i) * rng.normal(1, noise)
        for region, share in REGIONS.items():
            for channel, part in zip(CHANNELS, (0.7, 0.3)):
                revenue = level * share * part * rng.normal(1, noise)
                rows.append((d, region, channel, round(revenue, 2), int(revenue / rng.normal(450, 10))))
    return pd.DataFrame(rows, columns=["Tarih", "Bölge", "Kanal", "Ciro", "Sipariş"])


def last_day(df: pd.DataFrame) -> pd.Series:
    return df["Tarih"] == df["Tarih"].max()


# Each fault takes healthy data and returns a broken copy.

def stale(df):
    return df[df["Tarih"] < df["Tarih"].max() - pd.Timedelta(days=1)]


def missing_day(df):
    return df[df["Tarih"] != df["Tarih"].max() - pd.Timedelta(days=3)]


def missing_region(df):
    return df[~(last_day(df) & (df["Bölge"] == "Ege"))]


def drop(df, factor=0.35):
    out = df.copy()
    out.loc[last_day(df), "Ciro"] *= factor
    return out


def double_load(df):
    return pd.concat([df, df[last_day(df)]], ignore_index=True)


def nulls(df):
    out = df.copy()
    out.loc[out.index[last_day(df)][::3], "Sipariş"] = np.nan
    return out


def excel_error(df):
    out = df.astype({"Ciro": object})
    out.loc[out.index[last_day(df)][:2], "Ciro"] = "#DIV/0!"
    return out


def negative(df):
    out = df.copy()
    out.loc[out.index[last_day(df)][0], "Ciro"] = -5000.0
    return out


def lost_column(df):
    return df.drop(columns="Sipariş")


def region_crash(df):
    out = df.copy()
    out.loc[last_day(df) & (df["Bölge"] == "Akdeniz"), "Ciro"] *= 0.1
    return out


def small_gap(df, factor=0.92):
    """Too small to look unusual: one region is a little short on one day."""
    out = df.copy()
    day_before = df["Tarih"].max() - pd.Timedelta(days=1)
    out.loc[(df["Tarih"] == day_before) & (df["Bölge"] == "Ege"), "Ciro"] *= factor
    return out


FAULTS = {
    "Güncellik": stale,
    "Eksik gün": missing_day,
    "Eksik kırılım": missing_region,
    "Alışılmadık değer": drop,
    "Mükerrer satır": double_load,
    "Boş değer": nulls,
    "Hatalı değer": excel_error,
    "Sınır": negative,
    "Kolonlar": lost_column,
    "Kırılımda sıçrama": region_crash,
}
