"""Decides when reminders and timers fire, and has them spoken on a stage."""

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol

from companion.builtin_tools import utc_now
from companion.delivery import Attempt, ReminderDelivery
from companion.message_time import strip_stamp
from companion.phone import PhonePolicy
from companion.quiet import (
    Held,
    HeldKind,
    QuietError,
    QuietState,
    QuietStore,
    describe_held,
    quiet_message,
)
from companion.reminders import Reminder, ReminderError, ReminderStore, reminder_json

if TYPE_CHECKING:
    from companion.runtime import ProactiveOutcome

Action = Literal["done", "snooze", "cancel", "add_time", "seen"]
logger = logging.getLogger(__name__)

SNOOZE_MINUTES = 10
RING_TIMEOUT = timedelta(minutes=10)
# Missed tries per due time before the reminder goes to the phone
MAX_TRIES = 4
TRY_INTERVAL = timedelta(minutes=5)

WAITING = ("pending", "snoozed")
# The user messages the reminder system adds to a session start with one of these
NOTE_PREFIXES = ("[Reminder due", "[Reminders due", "[Timer done", "[Quiet mode ended")
QUIET_END_NOTE = "[Quiet mode ended] While quiet mode was on, these went to the owner's phone:"


class ProactiveTurns(Protocol):
    async def announce(self, line: str, note: str) -> "ProactiveOutcome | None": ...

    async def run_proactive(self, text: str, grace_s: float) -> "ProactiveOutcome | None": ...

    async def broadcast(self, message: dict[str, Any]) -> None: ...


def is_reminder_note(content: object) -> bool:
    """Whether a user message's content is a reminder or timer note, not the owner's words."""
    return isinstance(content, str) and strip_stamp(content).startswith(NOTE_PREFIXES)


def _is_due(item: Reminder, now: datetime) -> bool:
    return item.status in WAITING and item.due <= now


def _quoted(text: str) -> str:
    """The reminder text in double quotes, escaped so it stays one quoted piece of data."""
    return json.dumps(text, ensure_ascii=False)


def _note(batch: list[Reminder]) -> str:
    """The user message a reminder turn answers."""
    if len(batch) == 1:
        return f"[Reminder due, id {batch[0].id}] {_quoted(batch[0].text)}"
    lines = (f"- {item.id}: {_quoted(item.text)}" for item in batch)
    return "\n".join(["[Reminders due]", *lines])


def _timer_note(timer: Reminder) -> str:
    """The user message a timer line answers."""
    return f"[Timer done, id {timer.id}] {_quoted(timer.text)}"


def _fallback_line(batch: list[Reminder]) -> str:
    if len(batch) == 1:
        return f"Reminder: {batch[0].text}"
    return "Reminders: " + "; ".join(item.text for item in batch)


def _timer_line(text: str) -> str:
    return f"{text[:1].upper()}{text[1:]} timer is done."


class ReminderScheduler:
    """Fires due timers and reminders from the store, one wake-up at a time.

    Timers and important reminders ring when due: a timer gets a fixed line, an
    important reminder a turn in which Nova tells it. Other due reminders are
    delivered together in tries until the owner confirms them, and go to the phone
    after MAX_TRIES missed tries. A ringing item stops by itself after RING_TIMEOUT
    and goes to the phone. A hand edit of the file is noticed on the next wake-up.

    While quiet mode is on, tries are silent and ringing items are not spoken; what
    goes to the phone meanwhile is summed up in one turn after quiet mode ends.
    """

    def __init__(
        self,
        store: ReminderStore,
        turns: ProactiveTurns,
        delivery: ReminderDelivery,
        phone: PhonePolicy,
        now: Callable[[], datetime] = utc_now,
        *,
        quiet: QuietStore | None = None,
        retry_s: float = 5,
        try_interval_s: float = TRY_INTERVAL.total_seconds(),
        grace_s: float = 20,
        max_sleep_s: float = 60,
    ) -> None:
        self._store = store
        self._turns = turns
        self._delivery = delivery
        self._phone = phone
        self._quiet_store = quiet
        self._now = now
        self._retry_s = retry_s
        self._try_interval_s = try_interval_s
        self._grace_s = grace_s
        self._max_sleep_s = max_sleep_s
        self._wake = asyncio.Event()
        # Set on store changes and confirmations, to end the delivery's waits early
        self._nudge = asyncio.Event()
        # Whether the clients need the list again since the last wake-up
        self._dirty = False
        # Whether the unreadable file was already logged since the last change
        self._warned = False
        # The file's modification time at the last read (None when missing), to notice hand
        # edits, which the store does not report
        self._mtime: int | None = None
        self._read_before = False
        # The items of the last successful read, sent while the file cannot be read
        self._last_items: list[Reminder] = []
        self._delivery_task: asyncio.Task[None] | None = None
        self._announcers: dict[str, asyncio.Task[None]] = {}
        self._phone_tasks: set[asyncio.Task[None]] = set()
        # Missed tries per (id, due time); a restart starts them over
        self._tries: dict[tuple[str, datetime], int] = {}
        # (id, due) of reminders whose phone notification failed and was logged
        self._phone_warned: set[tuple[str, datetime]] = set()
        # Reminders told to the owner whose store update failed, by (id, due); they are never
        # told again, only written again until the store accepts it
        self._delivered: set[tuple[str, datetime]] = set()
        # (id, due) of the reminders the running delivery is telling, shown as a card
        self._delivering: set[tuple[str, datetime]] = set()
        # Set when the owner confirms the running delivery
        self._confirmed: asyncio.Event | None = None
        # The quiet mode (on, until) last broadcast, None before the first
        self._quiet_sent: tuple[bool, datetime | None] | None = None
        self._summary_task: asyncio.Task[None] | None = None

    def changed(self) -> None:
        self._dirty = True
        self._warned = False
        self._wake.set()
        self._nudge.set()

    async def run(self) -> None:
        try:
            while True:
                self._wake.clear()
                try:
                    delay = await self._tick()
                except Exception:
                    logger.exception("Reminder scheduler failed")
                    delay = self._retry_s
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), delay)
        finally:
            tasks = [*self._announcers.values(), *self._phone_tasks]
            for task in (self._delivery_task, self._summary_task):
                if task is not None:
                    tasks.append(task)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks)

    async def action(self, reminder_id: str, action: Action, minutes: int = 0) -> None:
        """A stage button: done or snooze on a ringing item, cancel or add time on a running one,
        seen or snooze on one being delivered.

        seen confirms the whole delivery. An action on an item in another status is a stale
        press (for example one sent after a reconnect) and is ignored.
        """
        try:
            item = self._store.get(reminder_id)
            key = None if item is None else (item.id, item.due)
            if key in self._delivering and action == "seen":
                self._confirm()
                return
            if key in self._delivering and action == "snooze":
                self._store.snooze(reminder_id, SNOOZE_MINUTES)
                self._leave_delivery(key)
                return
            if action in ("done", "snooze"):
                wanted = ("ringing",)
            elif action in ("cancel", "add_time"):
                wanted = ("pending", "snoozed")
            else:
                wanted = ()
            if item is None or item.status not in wanted:
                status = "gone" if item is None else item.status
                logger.info("Reminder action %s on %s ignored: %s", action, reminder_id, status)
                return
            if action == "done":
                self._store.done(reminder_id)
            elif action == "snooze":
                self._store.snooze(reminder_id, SNOOZE_MINUTES)
            elif action == "cancel":
                self._store.cancel(reminder_id)
            else:
                self._store.add_time(reminder_id, minutes)
        except ReminderError as exc:
            logger.info("Reminder action %s on %s ignored: %s", action, reminder_id, exc)

    def quiet_message(self) -> dict[str, Any] | None:
        """The quiet mode message for clients; None without quiet mode."""
        if self._quiet_store is None:
            return None
        return quiet_message(self._quiet_store.state(), self._quiet_store.tz)

    def set_quiet(self, on: bool, minutes: int | None = None) -> None:
        """A stage switch: quiet mode on for minutes (None: until turned off), or off."""
        if self._quiet_store is None:
            return
        try:
            if not on:
                self._quiet_store.turn_off()
            elif minutes is None:
                self._quiet_store.turn_on(None)
            else:
                self._quiet_store.turn_on(self._now() + timedelta(minutes=minutes))
        except QuietError as exc:
            logger.warning("Cannot change quiet mode: %s", exc)

    def _quiet_state(self) -> QuietState | None:
        return self._quiet_store.state() if self._quiet_store is not None else None

    def _is_quiet(self) -> bool:
        state = self._quiet_state()
        return state is not None and state.on

    def _hold(self, kind: HeldKind, text: str) -> None:
        """Record a phone send for the summary after quiet mode."""
        if self._quiet_store is None:
            return
        try:
            self._quiet_store.hold(kind, text)
        except QuietError as exc:
            logger.warning("Cannot record a phone send for quiet mode: %s", exc)

    async def _follow_quiet(self, now: datetime) -> float | None:
        """End quiet mode at its time, tell the clients about changes, start the summary.

        Returns how long until quiet mode ends by itself, or None.
        """
        store = self._quiet_store
        if store is None:
            return None
        state = store.state()
        if state.on and state.until is not None and state.until <= now:
            try:
                state = store.turn_off()
            except QuietError as exc:
                logger.warning("Cannot end quiet mode: %s", exc)
                return self._retry_s
        sent = (state.on, state.until)
        if sent != self._quiet_sent:
            self._quiet_sent = sent
            await self._turns.broadcast(quiet_message(state, store.tz))
        running = self._summary_task is not None and not self._summary_task.done()
        if not state.on and state.held and not running:
            self._summary_task = asyncio.create_task(
                self._summarise(state.held), name="quiet-summary"
            )
            self._summary_task.add_done_callback(_log_failure)
        if state.on and state.until is not None:
            return (state.until - now).total_seconds()
        return None

    async def _summarise(self, held: tuple[Held, ...]) -> None:
        """Have Nova sum up what went to the phone, once a turn can start; then forget it.

        It waits while quiet mode is on again, and gives up when the items were taken
        meanwhile (Nova's quiet_off tool hands them to her itself).
        """
        store = self._quiet_store
        if store is None:
            return
        note = f"{QUIET_END_NOTE}\n{describe_held(held)}"
        while True:
            state = store.state()
            if state.held[: len(held)] != held:
                return
            if state.on:
                await asyncio.sleep(self._retry_s)
                continue
            try:
                outcome = await self._turns.run_proactive(note, self._grace_s)
            except Exception:
                logger.exception("Quiet mode summary failed")
                outcome = None
            if outcome is not None:
                break
            await asyncio.sleep(self._retry_s)
        try:
            store.drop_held(held)
        except QuietError as exc:
            logger.warning("Cannot clear the quiet mode summary: %s", exc)

    def _confirm(self) -> None:
        if self._confirmed is not None:
            self._confirmed.set()
        self._nudge.set()

    def _leave_delivery(self, key: tuple[str, datetime]) -> None:
        """Drop a snoozed reminder from the delivery; the delivery ends when none is left."""
        self._mark_delivering(self._delivering - {key})
        if not self._delivering:
            # Nothing left to settle, so the delivery ends as if confirmed
            self._confirm()

    def _mark_delivering(self, keys: set[tuple[str, datetime]]) -> None:
        if keys != self._delivering:
            self._delivering = keys
            self._dirty = True
            self._wake.set()

    def list_message(self) -> dict[str, Any]:
        """The reminders list for clients; the last good list while the file cannot be read."""
        return self._list_message(self._read())

    def _list_message(self, items: list[Reminder] | None) -> dict[str, Any]:
        shown = self._last_items if items is None else items
        return {
            "type": "reminders",
            "now": self._now().isoformat(),
            "items": [
                {**reminder_json(item), "delivering": (item.id, item.due) in self._delivering}
                for item in shown
            ],
        }

    def _read(self) -> list[Reminder] | None:
        """All reminders, or None when the file cannot be read.

        A file changed since the last read (a hand edit, for example) has the list sent again.
        """
        mtime = self._modified()
        if self._read_before and mtime != self._mtime:
            self._dirty = True
            self._wake.set()
        self._mtime = mtime
        self._read_before = True
        try:
            items = self._store.all()
        except ReminderError as exc:
            if not self._warned:
                self._warned = True
                logger.warning("Reminders not available: %s", exc)
            return None
        self._warned = False
        self._last_items = items
        return items

    def _modified(self) -> int | None:
        try:
            return self._store.path.stat().st_mtime_ns
        except OSError:
            return None

    async def _tick(self) -> float:
        """Handle what is due now; return how long to sleep."""
        items = self._read()
        if self._dirty:
            self._dirty = False
            await self._turns.broadcast(self._list_message(items))
        now = self._now()
        quiet_ends = await self._follow_quiet(now)
        if items is None:
            return self._max_sleep_s
        live = {(item.id, item.due) for item in items}
        self._tries = {key: count for key, count in self._tries.items() if key in live}
        self._phone_warned &= live
        self._delivered &= live
        delays = [self._max_sleep_s]
        if quiet_ends is not None:
            delays.append(quiet_ends)
        for item in items:
            if (item.id, item.due) in self._delivered:
                await self._settle_again(item)
                delays.append(self._retry_s)
            elif (item.kind == "timer" or item.important) and _is_due(item, now):
                await self._ring(item)
            elif item.status == "ringing" and item.rang_at is not None:
                ends = item.rang_at + RING_TIMEOUT
                if ends <= now:
                    if self._advance(item.id):
                        self._start_phone_task(self._ring_timed_out(item))
                else:
                    delays.append((ends - now).total_seconds())
            elif item.status in WAITING and item.due > now:
                delays.append((item.due - now).total_seconds())
        if any(self._waiting_reminder(item, now) for item in items):
            if self._delivery_task is None or self._delivery_task.done():
                self._delivery_task = asyncio.create_task(self._deliver(), name="reminder-delivery")
                self._delivery_task.add_done_callback(_log_failure)
                self._delivery_task.add_done_callback(lambda _: self._wake.set())
            delays.append(self._retry_s)
        return max(min(delays), 0)

    def _waiting_reminder(self, item: Reminder, now: datetime) -> bool:
        """A due reminder that still has to be told; important ones ring instead."""
        told = (item.id, item.due) in self._delivered
        return item.kind == "reminder" and not item.important and _is_due(item, now) and not told

    async def _ring(self, item: Reminder) -> None:
        """Ring a due timer or important reminder and have it spoken."""
        try:
            self._store.ring(item.id)
        except ReminderError as exc:
            logger.warning("Cannot ring %s %s: %s", item.kind, item.id, exc)
            return
        # The line starts before the broadcast, so a failing broadcast cannot silence it
        previous = self._announcers.get(item.id)
        if previous is not None:
            previous.cancel()
        if item.kind == "timer":
            task = asyncio.create_task(self._announce_timer(item), name="timer-line")
        else:
            task = asyncio.create_task(self._announce_reminder(item), name="reminder-line")
        self._announcers[item.id] = task
        task.add_done_callback(_log_failure)
        task.add_done_callback(lambda done: self._forget_announcer(item.id, done))
        await self._turns.broadcast({"type": "alarm", "id": item.id})

    def _forget_announcer(self, id: str, task: asyncio.Task[None]) -> None:
        if self._announcers.get(id) is task:
            del self._announcers[id]

    async def _announce_timer(self, timer: Reminder) -> None:
        """Speak the timer line once, retrying while the timer is still ringing."""
        line = _timer_line(timer.text)
        note = _timer_note(timer)
        while self._still_ringing(timer):
            try:
                outcome = await self._turns.announce(line, note)
                if outcome is not None and outcome.heard:
                    return
            except Exception:
                logger.exception("Timer line failed")
            await asyncio.sleep(self._retry_s)

    def _still_ringing(self, item: Reminder) -> bool:
        """Whether the item still rings and may be spoken (quiet mode is off)."""
        try:
            current = self._store.get(item.id)
        except ReminderError:
            current = item
        return current is not None and current.status == "ringing" and not self._is_quiet()

    async def _announce_reminder(self, item: Reminder) -> None:
        """Have Nova tell a ringing important reminder once, retrying while it still rings.

        A failed turn falls back to the fixed line.
        """
        note = _note([item])
        while self._still_ringing(item):
            try:
                outcome = await self._turns.run_proactive(note, self._grace_s)
                if outcome is not None and outcome.failed:
                    outcome = await self._turns.announce(_fallback_line([item]), note)
                if outcome is not None and outcome.heard:
                    return
            except Exception:
                logger.exception("Reminder line failed")
            await asyncio.sleep(self._retry_s)

    def _advance(self, id: str) -> bool:
        try:
            self._store.advance(id)
        except ReminderError as exc:
            logger.warning("Cannot advance reminder %s: %s", id, exc)
            return False
        return True

    def _start_phone_task(self, call: Coroutine[Any, Any, None]) -> None:
        """Run a phone call in the background, so a slow one does not hold up the loop."""
        task = asyncio.create_task(call, name="phone-notify")
        self._phone_tasks.add(task)
        task.add_done_callback(_log_failure)
        task.add_done_callback(self._phone_tasks.discard)

    async def _ring_timed_out(self, item: Reminder) -> None:
        """Send a ring nobody stopped to the phone, once."""
        timer = item.kind == "timer"
        title = "Timer" if timer else "Reminder"
        if not await self._phone.notify("timer" if timer else "important", title, item.text):
            logger.warning("Ring of %s timed out and could not go to the phone", item.id)
            return
        self._hold("ring", item.text)

    def _due_reminders(self) -> list[Reminder]:
        items = self._read() or []
        now = self._now()
        return [item for item in items if self._waiting_reminder(item, now)]

    async def _deliver(self) -> None:
        """Tell the due reminders in tries until confirmed or sent to the phone.

        Due reminders join the batch and changed ones leave it before each try.
        A busy moment is not a try.
        """
        confirmed = asyncio.Event()
        self._confirmed = confirmed
        next_try: datetime | None = None
        try:
            while True:
                self._nudge.clear()
                batch = self._due_reminders()
                if confirmed.is_set():
                    # A confirmation covers only the reminders the card showed
                    batch = [item for item in batch if (item.id, item.due) in self._delivering]
                self._mark_delivering({(item.id, item.due) for item in batch})
                if not batch:
                    return
                if next_try is not None and not confirmed.is_set():
                    left = (next_try - self._now()).total_seconds()
                    if left > 0:
                        await self._pause(min(left, self._max_sleep_s))
                        continue
                started = self._now()
                result = await self._try(batch, confirmed)
                if result == "told":
                    await self._finish(batch)
                    return
                if result == "busy":
                    await self._pause(self._retry_s)
                    continue
                await self._missed(batch)
                next_try = started + timedelta(seconds=self._try_interval_s)
        except Exception:
            logger.exception("Reminder delivery failed")
            # The loop starts a new delivery when this one ends, so wait before that
            await asyncio.sleep(self._retry_s)
        finally:
            self._confirmed = None
            self._mark_delivering(set())

    async def _try(self, batch: list[Reminder], confirmed: asyncio.Event) -> Attempt:
        """One delivery try; a failing one counts as missed."""
        try:
            return await self._delivery.attempt(
                _note(batch),
                _fallback_line(batch),
                self._grace_s,
                confirmed,
                silent=self._is_quiet(),
            )
        except Exception:
            logger.exception("Reminder try failed")
            return "missed"

    async def _pause(self, seconds: float) -> None:
        """Sleep, waking early on a store change or a confirmation."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._nudge.wait(), seconds)

    async def _missed(self, batch: list[Reminder]) -> None:
        """Count a missed try; send the reminders that reached MAX_TRIES to the phone."""
        for item in self._unchanged(batch):
            if self._count_try(item) >= MAX_TRIES:
                await self._send_to_phone(item)

    async def _send_to_phone(self, item: Reminder) -> None:
        """Send a reminder to the phone; once accepted it counts as told.

        A failure is logged once per due time; the next missed try sends it again.
        """
        key = (item.id, item.due)
        if not await self._phone.notify("reminder", "Reminder", item.text):
            if key not in self._phone_warned:
                self._phone_warned.add(key)
                logger.warning("Reminder %s could not go to the phone, trying again", item.id)
            return
        self._tries.pop(key, None)
        self._phone_warned.discard(key)
        self._hold("reminder", item.text)
        for current in self._unchanged([item]):
            try:
                self._store.advance(current.id)
            except ReminderError as exc:
                logger.warning("Cannot update reminder %s sent to the phone: %s", item.id, exc)
                self._delivered.add(key)

    def _count_try(self, item: Reminder) -> int:
        key = (item.id, item.due)
        self._tries[key] = self._tries.get(key, 0) + 1
        return self._tries[key]

    def _unchanged(self, batch: list[Reminder]) -> list[Reminder]:
        """The batch items still in the store with the same due time and status."""
        items = {item.id: item for item in self._read() or []}
        kept = []
        for item in batch:
            current = items.get(item.id)
            if current is not None and (current.due, current.status) == (item.due, item.status):
                kept.append(item)
        return kept

    async def _finish(self, batch: list[Reminder]) -> None:
        """Move the told reminders on, unless they changed meanwhile."""
        for item in self._unchanged(batch):
            self._tries.pop((item.id, item.due), None)
            try:
                self._store.advance(item.id)
            except ReminderError as exc:
                logger.warning("Cannot update told reminder %s, retrying: %s", item.id, exc)
                self._delivered.add((item.id, item.due))

    async def _settle_again(self, item: Reminder) -> None:
        """Retry the store update of a told reminder; it was logged when it first failed."""
        try:
            self._store.advance(item.id)
        except ReminderError as exc:
            logger.debug("Told reminder %s still not updated: %s", item.id, exc)
            return
        self._delivered.discard((item.id, item.due))


def _log_failure(task: asyncio.Task[Any]) -> None:
    """Log the exception a background task ended with."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Task %s failed", task.get_name(), exc_info=exc)
