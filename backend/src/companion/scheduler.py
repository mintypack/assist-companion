"""Decides when reminders and timers fire, and has them spoken on a stage."""

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol

from companion.builtin_tools import utc_now
from companion.reminders import Reminder, ReminderError, ReminderStore, reminder_json

if TYPE_CHECKING:
    from companion.runtime import ProactiveOutcome

Action = Literal["done", "snooze", "cancel", "add_time"]
logger = logging.getLogger(__name__)

SNOOZE_MINUTES = 10
RING_TIMEOUT = timedelta(minutes=10)
# Unheard proactive turns per due time before the fixed line is spoken instead
MAX_TRIES = 3

WAITING = ("pending", "snoozed")
# The user messages the reminder system adds to a session start with one of these
NOTE_PREFIXES = ("[Reminder due", "[Reminders due", "[Timer done")


class ProactiveTurns(Protocol):
    async def run_proactive(
        self, text: str, notify: dict[str, Any], grace_s: float
    ) -> "ProactiveOutcome | None": ...

    async def announce(self, line: str, note: str) -> "ProactiveOutcome | None": ...

    async def broadcast(self, message: dict[str, Any]) -> None: ...


def is_reminder_note(content: object) -> bool:
    """Whether a user message's content is a reminder or timer note, not the owner's words."""
    return isinstance(content, str) and content.startswith(NOTE_PREFIXES)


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

    Timers ring and get a fixed line. Due reminders go to one proactive turn
    together; an important one rings afterwards. A ringing item stops by itself
    after RING_TIMEOUT. A hand edit of the file is noticed on the next wake-up.
    """

    def __init__(
        self,
        store: ReminderStore,
        turns: ProactiveTurns,
        now: Callable[[], datetime] = utc_now,
        *,
        retry_s: float = 5,
        grace_s: float = 20,
        max_sleep_s: float = 60,
    ) -> None:
        self._store = store
        self._turns = turns
        self._now = now
        self._retry_s = retry_s
        self._grace_s = grace_s
        self._max_sleep_s = max_sleep_s
        self._wake = asyncio.Event()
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
        self._delivery: asyncio.Task[None] | None = None
        self._announcers: dict[str, asyncio.Task[None]] = {}
        # Unheard proactive turns per (id, due time); a restart starts them over
        self._tries: dict[tuple[str, datetime], int] = {}
        # Reminders told to the owner whose store update failed, by (id, due); they are
        # never told again, only written again until the store accepts it
        self._delivered: set[tuple[str, datetime]] = set()

    def changed(self) -> None:
        self._dirty = True
        self._warned = False
        self._wake.set()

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
            tasks = [*self._announcers.values()]
            if self._delivery is not None:
                tasks.append(self._delivery)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks)

    async def action(self, reminder_id: str, action: Action, minutes: int = 0) -> None:
        """A stage button: done or snooze on a ringing item, cancel or add time on a running one.

        An action on an item in another status is a stale press (for example one sent after a
        reconnect) and is ignored.
        """
        try:
            item = self._store.get(reminder_id)
            wanted = ("ringing",) if action in ("done", "snooze") else ("pending", "snoozed")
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

    def list_message(self) -> dict[str, Any]:
        """The reminders list for clients; the last good list while the file cannot be read."""
        return self._list_message(self._read())

    def _list_message(self, items: list[Reminder] | None) -> dict[str, Any]:
        shown = self._last_items if items is None else items
        return {
            "type": "reminders",
            "now": self._now().isoformat(),
            "items": [reminder_json(item) for item in shown],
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
        if items is None:
            return self._max_sleep_s
        now = self._now()
        live = {(item.id, item.due) for item in items}
        self._tries = {key: count for key, count in self._tries.items() if key in live}
        self._delivered &= live
        delays = [self._max_sleep_s]
        for item in items:
            if (item.id, item.due) in self._delivered:
                await self._settle_again(item)
                delays.append(self._retry_s)
            elif item.kind == "timer" and _is_due(item, now):
                await self._ring_timer(item)
            elif item.status == "ringing" and item.rang_at is not None:
                ends = item.rang_at + RING_TIMEOUT
                if ends <= now:
                    self._advance(item.id)
                else:
                    delays.append((ends - now).total_seconds())
            elif item.status in WAITING and item.due > now:
                delays.append((item.due - now).total_seconds())
        if any(self._waiting_reminder(item, now) for item in items):
            if self._delivery is None or self._delivery.done():
                self._delivery = asyncio.create_task(self._deliver(), name="reminder-delivery")
                self._delivery.add_done_callback(_log_failure)
                self._delivery.add_done_callback(lambda _: self._wake.set())
            delays.append(self._retry_s)
        return max(min(delays), 0)

    def _waiting_reminder(self, item: Reminder, now: datetime) -> bool:
        """A due reminder that still has to be told."""
        told = (item.id, item.due) in self._delivered
        return item.kind == "reminder" and _is_due(item, now) and not told

    async def _ring_timer(self, item: Reminder) -> None:
        try:
            self._store.ring(item.id)
        except ReminderError as exc:
            logger.warning("Cannot ring timer %s: %s", item.id, exc)
            return
        # The line starts before the broadcasts, so a failing broadcast cannot silence it
        previous = self._announcers.get(item.id)
        if previous is not None:
            previous.cancel()
        task = asyncio.create_task(self._announce_timer(item), name="timer-line")
        self._announcers[item.id] = task
        task.add_done_callback(_log_failure)
        task.add_done_callback(lambda done: self._forget_announcer(item.id, done))
        await self._turns.broadcast(
            {"type": "notify", "kind": "timer", "ids": [item.id], "texts": [item.text]}
        )
        await self._turns.broadcast({"type": "alarm", "id": item.id})

    def _forget_announcer(self, id: str, task: asyncio.Task[None]) -> None:
        if self._announcers.get(id) is task:
            del self._announcers[id]

    async def _announce_timer(self, timer: Reminder) -> None:
        """Speak the timer line once, retrying while the timer is still ringing."""
        line = _timer_line(timer.text)
        note = _timer_note(timer)
        while True:
            try:
                current = self._store.get(timer.id)
            except ReminderError:
                current = timer
            if current is None or current.status != "ringing":
                return
            try:
                outcome = await self._turns.announce(line, note)
                if outcome is not None and outcome.heard:
                    return
            except Exception:
                logger.exception("Timer line failed")
            await asyncio.sleep(self._retry_s)

    def _advance(self, id: str) -> None:
        try:
            self._store.advance(id)
        except ReminderError as exc:
            logger.warning("Cannot advance reminder %s: %s", id, exc)

    def _due_reminders(self) -> list[Reminder]:
        items = self._read() or []
        now = self._now()
        return [item for item in items if self._waiting_reminder(item, now)]

    async def _deliver(self) -> None:
        """Tell every due reminder in one proactive turn, retrying until it is heard."""
        try:
            while True:
                batch = self._due_reminders()
                if not batch:
                    return
                outcome = await self._turns.run_proactive(
                    _note(batch), self._notify(batch), self._grace_s
                )
                if outcome is None:
                    await asyncio.sleep(self._retry_s)
                    continue
                if not outcome.heard:
                    tries = [self._count_try(item) for item in batch]
                    if not outcome.failed and max(tries) < MAX_TRIES:
                        await asyncio.sleep(self._retry_s)
                        continue
                    await self._fallback(batch)
                await self._finish(batch)
                return
        except Exception:
            logger.exception("Reminder delivery failed")
            # The loop starts a new delivery when this one ends, so wait before that
            await asyncio.sleep(self._retry_s)

    def _notify(self, batch: list[Reminder]) -> dict[str, Any]:
        return {
            "type": "notify",
            "kind": "reminder",
            "ids": [item.id for item in batch],
            "texts": [item.text for item in batch],
        }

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

    async def _fallback(self, batch: list[Reminder]) -> None:
        """Speak the fixed reminder line, retrying while any of the batch is unchanged."""
        line = _fallback_line(batch)
        note = _note(batch)
        while self._unchanged(batch):
            try:
                if await self._turns.announce(line, note) is not None:
                    return
            except Exception:
                logger.exception("Reminder line failed")
            await asyncio.sleep(self._retry_s)

    async def _finish(self, batch: list[Reminder]) -> None:
        """Ring the important reminders and move the others on, unless they changed meanwhile."""
        for item in self._unchanged(batch):
            self._tries.pop((item.id, item.due), None)
            try:
                await self._settle(item)
            except ReminderError as exc:
                logger.warning("Cannot update told reminder %s, retrying: %s", item.id, exc)
                self._delivered.add((item.id, item.due))

    async def _settle(self, item: Reminder) -> None:
        """A told reminder: ring an important one, move the others on; raises ReminderError."""
        if not item.important:
            self._store.advance(item.id)
            return
        self._store.ring(item.id)
        await self._turns.broadcast({"type": "alarm", "id": item.id})

    async def _settle_again(self, item: Reminder) -> None:
        """Retry the store update of a told reminder; it was logged when it first failed."""
        try:
            await self._settle(item)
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
