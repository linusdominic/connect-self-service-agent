from __future__ import annotations

import logging
from datetime import UTC, date, datetime

import pytest

from contact_agent.platform import MemoryPlatform
from contact_tools.handlers import Deps
from contact_tools.store import MemoryStore

PEPPER = b"unit-test-pepper"
BUSINESS_DATE = date(2026, 11, 2)
NOW = datetime(2026, 11, 2, 15, 0, 0, tzinfo=UTC)


class RecordingNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def send_one_time_code(self, account_id: str, phone_last4: str, code: str) -> None:
        self.sent.append((account_id, phone_last4, code))


@pytest.fixture(autouse=True)
def _quiet_expected_failures() -> None:
    # Tests that make a tool fail on purpose would otherwise print its traceback.
    logging.getLogger("contact_tools.handlers").setLevel(logging.CRITICAL)


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def notifier() -> RecordingNotifier:
    return RecordingNotifier()


@pytest.fixture
def deps(store: MemoryStore, notifier: RecordingNotifier) -> Deps:
    return Deps(
        store=store,
        notifier=notifier,
        pepper=lambda: PEPPER,
        now=lambda: NOW,
        business_date=lambda: BUSINESS_DATE,
        new_code=lambda: "424242",
    )


@pytest.fixture
def platform() -> MemoryPlatform:
    return MemoryPlatform()
