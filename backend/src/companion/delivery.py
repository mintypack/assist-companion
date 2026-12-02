"""One try at telling due reminders, counted as told only when the owner confirms."""

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any, Literal, Protocol

from companion.voice import Client

if TYPE_CHECKING:
    from companion.runtime import ProactiveOutcome

Attempt = Literal["busy", "told", "missed"]

# How long after a reminder turn ends the owner can still confirm it
CONFIRM_S = 120.0


class DeliveryTurns(Protocol):
    async def run_proactive(
        self,
        text: str,
        grace_s: float,
        confirm: asyncio.Event | None = None,
    ) -> "ProactiveOutcome | None": ...

    async def announce(
        self, line: str, note: str, confirm: asyncio.Event | None = None
    ) -> "ProactiveOutcome | None": ...

    def end_confirmation(self, device: Client) -> None: ...

    def has_stage(self) -> bool: ...

    async def broadcast(self, message: dict[str, Any]) -> None: ...


class ReminderDelivery:
    def __init__(self, turns: DeliveryTurns, confirm_s: float = CONFIRM_S) -> None:
        self._turns = turns
        self._confirm_s = confirm_s

    async def attempt(
        self,
        note: str,
        line: str,
        grace_s: float,
        confirmed: asyncio.Event,
        silent: bool = False,
    ) -> Attempt:
        """Speak the reminders once and wait for a confirmation.

        busy: not a good moment, nothing was spoken. told: confirmed (also before
        or during the turn). missed: no stage, or no confirmation in the window.
        A failed turn falls back to the fixed line. A silent try (quiet mode) speaks
        nothing: it brings the stages up for the card and waits, so it is never busy.
        """
        if confirmed.is_set():
            return "told"
        if not self._turns.has_stage():
            return "missed"
        if silent:
            await self._turns.broadcast({"type": "show_stage"})
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(confirmed.wait(), self._confirm_s)
            return "told" if confirmed.is_set() else "missed"
        # The stage confirms through an event of this try only, so a registration left
        # behind by a failing turn cannot confirm the reminders later
        woke = asyncio.Event()
        outcome = await self._turns.run_proactive(note, grace_s, confirm=woke)
        if outcome is None:
            return "busy"
        devices = [outcome.device]
        try:
            if outcome.failed:
                spoken = await self._turns.announce(line, note, confirm=woke)
                if spoken is None:
                    return _result(woke, confirmed)
                devices.append(spoken.device)
            await _wait_any(woke, confirmed, self._confirm_s)
            return _result(woke, confirmed)
        finally:
            for device in dict.fromkeys(devices):
                self._turns.end_confirmation(device)


def _result(woke: asyncio.Event, confirmed: asyncio.Event) -> Attempt:
    return "told" if woke.is_set() or confirmed.is_set() else "missed"


async def _wait_any(first: asyncio.Event, second: asyncio.Event, seconds: float) -> None:
    """Wait until either event is set, at most the given seconds."""
    waits = [asyncio.create_task(event.wait()) for event in (first, second)]
    try:
        await asyncio.wait(waits, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()
