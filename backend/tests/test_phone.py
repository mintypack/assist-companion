import logging
from typing import Any

import pytest

from companion.ha_client import HaError
from companion.phone import HaPhone, PhoneError, PhoneKind, PhonePolicy, notify_data

HIGH_DATA = {
    "ttl": 0,
    "priority": "high",
    "channel": "alarm_stream",
    "push": {"sound": {"name": "default", "critical": 1, "volume": 1.0}},
}


class FakeClient:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, str, str | None, dict[str, Any] | None]] = []
        self.error = error

    async def call_service(
        self, domain: str, service: str, entity_id: str | None, data: dict[str, Any] | None = None
    ) -> None:
        if self.error is not None:
            raise self.error
        self.calls.append((domain, service, entity_id, data))


class FakeSender:
    def __init__(self, error: Exception | None = None) -> None:
        self.sent: list[tuple[str, str, bool]] = []
        self.error = error

    async def send(self, title: str, text: str, high: bool) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append((title, text, high))


def test_notify_data_normal_has_no_priority_fields() -> None:
    assert notify_data("Reminder", "Take pills", False) == {
        "title": "Reminder",
        "message": "Take pills",
    }


def test_notify_data_high() -> None:
    assert notify_data("Timer", "Done", True) == {
        "title": "Timer",
        "message": "Done",
        "data": HIGH_DATA,
    }


@pytest.mark.anyio
async def test_ha_phone_calls_notify_without_target() -> None:
    client = FakeClient()
    phone = HaPhone(client, "notify.mobile_app_test_phone")  # type: ignore[arg-type]
    await phone.send("Reminder", "Take pills", False)
    assert client.calls == [
        ("notify", "mobile_app_test_phone", None, {"title": "Reminder", "message": "Take pills"})
    ]


@pytest.mark.anyio
async def test_ha_phone_wraps_ha_error() -> None:
    phone = HaPhone(FakeClient(HaError("down")), "notify.mobile_app_test_phone")  # type: ignore[arg-type]
    with pytest.raises(PhoneError):
        await phone.send("Reminder", "x", False)


@pytest.mark.anyio
async def test_policy_uses_high_for_listed_kinds() -> None:
    sender = FakeSender()
    high: frozenset[PhoneKind] = frozenset({"important", "timer"})
    policy = PhonePolicy(sender, high)
    assert await policy.notify("important", "Reminder", "a") is True
    assert await policy.notify("reminder", "Reminder", "b") is True
    assert sender.sent == [("Reminder", "a", True), ("Reminder", "b", False)]


@pytest.mark.anyio
async def test_policy_without_sender_returns_false() -> None:
    assert await PhonePolicy(None, frozenset()).notify("timer", "Timer", "x") is False


@pytest.mark.anyio
async def test_policy_returns_false_on_phone_error(caplog: pytest.LogCaptureFixture) -> None:
    policy = PhonePolicy(FakeSender(PhoneError("no")), frozenset())
    with caplog.at_level(logging.INFO, logger="companion.phone"):
        assert await policy.notify("timer", "Timer", "x") is False
    # The caller warns once per reminder, so the policy only logs at info
    assert [record.levelno for record in caplog.records] == [logging.INFO]


@pytest.mark.anyio
async def test_policy_returns_false_on_unexpected_error() -> None:
    policy = PhonePolicy(FakeSender(RuntimeError("boom")), frozenset())
    assert await policy.notify("timer", "Timer", "x") is False
