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


class FakeTurns:
    """Answers run_proactive and announce from fixed outcomes and records the calls."""

    def __init__(self) -> None:
        self.stage = True
        self.outcome: ProactiveOutcome | None = HEARD
        self.spoken: ProactiveOutcome | None = HEARD
        self.proactive: list[tuple[str, float]] = []
        self.announced: list[tuple[str, str]] = []
        self.ended: list[Client] = []
        # Runs with the confirmation event while the turn runs, like a spoken reply would
        self.during_turn: Callable[[asyncio.Event], None] | None = None
        self.registered: asyncio.Event | None = None
        self.error: Exception | None = None
        self.messages: list[dict[str, Any]] = []

    async def run_proactive(
        self,
        text: str,
        grace_s: float,
        confirm: asyncio.Event | None = None,
    ) -> ProactiveOutcome | None:
        self.proactive.append((text, grace_s))
        self.registered = confirm
        if self.error is not None:
            raise self.error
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

    async def broadcast(self, message: dict[str, Any]) -> None:
        self.messages.append(message)


async def attempt(delivery: ReminderDelivery, confirmed: asyncio.Event) -> str:
    return await delivery.attempt(NOTE, LINE, 20, confirmed)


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
    assert turns.proactive == [(NOTE, 20)]
    # The turn gets its own event, so no registration outlives the try
    assert turns.registered is not None and turns.registered is not confirmed
    assert turns.ended == [STAGE]


@pytest.mark.anyio
async def test_no_confirmation_is_missed() -> None:
    turns = FakeTurns()
    delivery = ReminderDelivery(turns, confirm_s=0.05)
    assert await attempt(delivery, asyncio.Event()) == "missed"
    assert turns.ended == [STAGE]


@pytest.mark.anyio
async def test_voice_during_window_is_told() -> None:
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


@pytest.mark.anyio
async def test_voice_after_a_failing_try_does_not_confirm() -> None:
    turns = FakeTurns()
    turns.error = RuntimeError("turn broke")
    delivery = ReminderDelivery(turns, confirm_s=5)
    confirmed = asyncio.Event()
    with pytest.raises(RuntimeError):
        await attempt(delivery, confirmed)
    assert turns.registered is not None
    # A spoken reply on that stage later sets the leftover registration
    turns.registered.set()
    assert not confirmed.is_set()


@pytest.mark.anyio
async def test_silent_try_speaks_nothing_and_shows_stage() -> None:
    turns = FakeTurns()
    delivery = ReminderDelivery(turns, confirm_s=5)
    confirmed = asyncio.Event()
    task = asyncio.create_task(delivery.attempt(NOTE, LINE, 20, confirmed, silent=True))
    await asyncio.sleep(0.01)
    confirmed.set()
    assert await task == "told"
    assert turns.proactive == []
    assert turns.announced == []
    assert turns.messages == [{"type": "show_stage"}]


@pytest.mark.anyio
async def test_silent_try_without_confirmation_is_missed() -> None:
    turns = FakeTurns()
    delivery = ReminderDelivery(turns, confirm_s=0.05)
    result = await delivery.attempt(NOTE, LINE, 20, asyncio.Event(), silent=True)
    assert result == "missed"
    assert turns.proactive == []


@pytest.mark.anyio
async def test_silent_try_without_stage_is_missed() -> None:
    turns = FakeTurns()
    turns.stage = False
    delivery = ReminderDelivery(turns, confirm_s=5)
    result = await asyncio.wait_for(
        delivery.attempt(NOTE, LINE, 20, asyncio.Event(), silent=True), 1
    )
    assert result == "missed"
    assert turns.messages == []
