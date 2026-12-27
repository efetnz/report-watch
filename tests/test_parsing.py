from datetime import date

import numpy as np
import pandas as pd
import pytest

from reportwatch.parsing import to_dates, to_number

TODAY = date(2026, 12, 16)


def test_numbers():
    s = pd.Series(["1,234.50", "₺2,000", "(15)", "12%", "-", "abc", None, 7, "#DIV/0!"])
    np.testing.assert_allclose(to_number(s), [1234.5, 2000, -15, 0.12, np.nan, np.nan, np.nan, 7, np.nan])


def test_turkish_numbers():
    s = pd.Series(["1.234,50", "2.000 TL", "1.234"])
    np.testing.assert_allclose(to_number(s, decimal=","), [1234.5, 2000, 1234])


@pytest.mark.parametrize("fmt", [
    "%Y-%m-%d", "%Y-%m-%dT%H:%M:%SZ", "%d.%m.%Y", "%m/%d/%Y", "%d/%m/%Y", "%B %d, %Y", "%Y%m%d"])
def test_date_formats_are_recognised(fmt):
    days = pd.date_range("2026-11-10", "2026-12-15")
    parsed = to_dates(pd.Series(days.strftime(fmt)), TODAY)
    assert list(parsed) == list(days)


def test_ambiguous_dates_prefer_the_past():
    # Read as month/day these would be 12 January and 12 February, read as day/month 1-2 December.
    parsed = to_dates(pd.Series(["01/12/2026", "02/12/2026"]), TODAY)
    assert parsed.max() <= pd.Timestamp(TODAY)
