"""Measure false alarms and missed faults on simulated reports.

    python scripts/evaluate.py [--rounds 150]
"""
from __future__ import annotations

import argparse
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from reportwatch.checks import RANK, run_checks  # noqa: E402
from reportwatch.connectors import Snapshot  # noqa: E402
from reportwatch.demo import FIELDS  # noqa: E402
from reportwatch.demo.data import FAULTS, sales  # noqa: E402

NOISE = (0.05, 0.10, 0.15)


def one_round(args: tuple[int, float]) -> dict[str, tuple[bool, bool]]:
    """For each scenario: (any alarm, alarm from the check that should catch it)."""
    seed, noise = args
    today = date(2026, 6, 1) + timedelta(days=seed)
    data = sales(today, seed, noise=noise)
    before = data[data["Tarih"] < data["Tarih"].max()]
    _, yesterday = run_checks(Snapshot(before), FIELDS, today - timedelta(days=1))
    out = {}
    for name, fault in {"": lambda d: d, **FAULTS}.items():
        results, _ = run_checks(Snapshot(fault(data)), FIELDS, today, runs=[yesterday])
        alarms = {r.check for r in results if RANK[r.status]}
        out[name] = (bool(alarms), name in alarms)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=150)
    rounds = parser.parse_args().rounds
    jobs = [(seed, noise) for noise in NOISE for seed in range(rounds)]
    with ProcessPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(one_round, jobs, chunksize=10))
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"{rounds} rounds per noise level\n")
    print(f"{'noise':<24}" + "".join(f"{n:>8.0%}" for n in NOISE))
    parts = [results[i * rounds:(i + 1) * rounds] for i in range(len(NOISE))]
    print(f"{'false alarm':<24}" + "".join(f"{sum(r[''][0] for r in p) / rounds:>8.1%}" for p in parts))
    for name in FAULTS:
        print(f"{name:<24}" + "".join(f"{sum(r[name][1] for r in p) / rounds:>8.1%}" for p in parts))


if __name__ == "__main__":
    main()
