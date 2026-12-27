from datetime import date

import pytest

from reportwatch.demo import FIELDS, set_demo_secrets

TODAY = date(2026, 12, 16)  # a Wednesday


@pytest.fixture
def today():
    return TODAY


@pytest.fixture
def fields():
    return dict(FIELDS)


@pytest.fixture(autouse=True)
def secrets():
    set_demo_secrets()
