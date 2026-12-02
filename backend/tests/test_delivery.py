import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from fakes import FakeClient

from companion.delivery import ReminderDelivery
from companion.runtime import ProactiveOutcome
from companion.voice import Client

STAGE = FakeClient()
HEARD = ProactiveOutcome(heard=True, failed=False, device=STAGE)
FAILED = ProactiveOutcome(heard=False, failed=True, device=STAGE)
NOTE = '[Reminder due, id r1] "call mom"'
LINE = "Reminder: call mom"
NOTIFY = {"type": "notify", "kind": "reminder", "ids": ["r1"], "texts": ["call mom"]}


class FakeTurns:
    """Answers run_proactive and announce from fixed outcomes and records the calls."""

    def __init__(self) -> None:
        self.stage = True
        self.outcome: ProactiveOutcome | None = HEARD
        self.spoken: ProactiveOutcome | None = HEARD
        self.proactive: list[tuple[str, dict[str, Any], float]] = []
        self.announced: list[tuple[str, str]] = []
        self.ended: list[Client] = []
        # Runs with the confirmation event while the turn runs, like a wake word would
        self.during_turn: Callable[[asyncio.Event], None] | None = None
        self.registered: asyncio.Event | None = None

    async def run_proactive(
        self,
        text: str,
        notify: dict[str, Any],
        grace_s: float,
        confirm: asyncio.Event | None = None,
    ) -> ProactiveOutcome | None:
        self.proactive.append((text, notify, grace_s))
        self.registered = confirm
        if self.during_turn is not None and confirm is not None:
            self.during_turn(confirm)
        return self.outcome

    async def announce(
        self, line: str, note: str, confirm: asyncio.Event | None = None
    ) -> ProactiveOutcome | None:
        self.announced.append((line, note))
        return self.spoken

    def end_confirmation(self, device: Client) -> None:
        self.ended.append(device)

    def has_stage(self) -> bool:
        return self.stage


async def attempt(delivery: ReminderDelivery, confirmed: asyncio.Event) -> str:
    return await delivery.attempt(NOTE, NOTIFY, LINE, 20, confirmed)


@pytest.mark.anyio
async def test_confirmed_during_window_is_told() -> None:
    turns = FakeTurns()
    delivery = ReminderDelivery(turns, confirm_s=5)
    confirmed = asyncio.Event()
    task = asyncio.create_task(attempt(delivery, confirmed))
    await asyncio.sleep(0.05)
    assert not task.done()
    confirmed.set()
    assert await task == "told"
    assert turns.proactive == [(NOTE, NOTIFY, 20)]
    assert turns.registered is confirmed
    assert turns.ended == [STAGE]


@pytest.mark.anyio
async def test_no_confirmation_is_missed() -> None:
    turns = FakeTurns()
    delivery = ReminderDelivery(turns, confirm_s=0.05)
    assert await attempt(delivery, asyncio.Event()) == "missed"
    assert turns.ended == [STAGE]


@pytest.mark.anyio
async def test_wake_during_window_is_told() -> None:
    turns = FakeTurns()
    turns.during_turn = lambda confirm: confirm.set()
    delivery = ReminderDelivery(turns, confirm_s=5)
    assert await asyncio.wait_for(attempt(delivery, asyncio.Event()), 1) == "told"
    assert turns.ended == [STAGE]


@pytest.mark.anyio
async def test_busy_is_busy() -> None:
    turns = FakeTurns()
    turns.outcome = None
    delivery = ReminderDelivery(turns, confirm_s=5)
    assert await attempt(delivery, asyncio.Event()) == "busy"
    assert turns.announced == []
    assert turns.ended == []


@pytest.mark.anyio
async def test_failed_turn_speaks_fixed_line_and_still_waits() -> None:
    turns = FakeTurns()
    turns.outcome = FAILED
    delivery = ReminderDelivery(turns, confirm_s=5)
    confirmed = asyncio.Event()
    task = asyncio.create_task(attempt(delivery, confirmed))
    await asyncio.sleep(0.05)
    assert turns.announced == [(LINE, NOTE)]
    assert not task.done()
    confirmed.set()
    assert await task == "told"
    assert STAGE in turns.ended


@pytest.mark.anyio
async def test_failed_turn_and_line_not_started_is_missed() -> None:
    turns = FakeTurns()
    turns.outcome = FAILED
    turns.spoken = None
    delivery = ReminderDelivery(turns, confirm_s=5)
    assert await asyncio.wait_for(attempt(delivery, asyncio.Event()), 1) == "missed"
    assert turns.ended == [STAGE]


@pytest.mark.anyio
async def test_no_stage_is_missed_at_once() -> None:
    turns = FakeTurns()
    turns.stage = False
    delivery = ReminderDelivery(turns, confirm_s=5)
    assert await asyncio.wait_for(attempt(delivery, asyncio.Event()), 1) == "missed"
    assert turns.proactive == []


@pytest.mark.anyio
async def test_already_confirmed_is_told_without_speaking() -> None:
    turns = FakeTurns()
    delivery = ReminderDelivery(turns, confirm_s=5)
    confirmed = asyncio.Event()
    confirmed.set()
    assert await attempt(delivery, confirmed) == "told"
    assert turns.proactive == []
    assert turns.announced == []
