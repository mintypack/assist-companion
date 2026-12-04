"""Turns the day's calendar events into reminders: code keeps them in sync, the model picks
the lead time, text and importance of each new event."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from companion.atomic import write_atomic
from companion.calendars import CalendarError, CalendarEvent
from companion.registry import ToolSpec
from companion.reminders import CalendarSource, Reminder, ReminderError, ReminderStore

logger = logging.getLogger(__name__)

MAX_LEAD_MINUTES = 180
RETRY_SECONDS = 15 * 60
RETRIES = 4
DESCRIPTION_LIMIT = 300

PROMPT = """\
You turn calendar events into reminders for the owner. For each event below, decide:
- skip it if no reminder is useful (for example a block of free time or a routine the owner \
never forgets), or
- give minutes_before (0 to {max_lead}): how early the reminder should come, allowing time to \
get ready or travel when the title or location suggests it;
- text: a short reminder in the owner's language, at most one sentence;
- important: true only for events that clearly cannot be missed, such as exams, flights or \
interviews.

Answer with one JSON object only, mapping each event id to either {{"skip": true}} or \
{{"minutes_before": 10, "text": "...", "important": false}}.

Events, one JSON object per line:
"""


class Completer(Protocol):
    async def complete(self, messages: list[dict[str, Any]]) -> str: ...


class EventSource(Protocol):
    async def events(
        self, calendar: str, start: datetime, end: datetime
    ) -> list[CalendarEvent]: ...


@dataclass
class ScanResult:
    added: list[str] = field(default_factory=list)
    moved: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    failed_calendars: list[str] = field(default_factory=list)
    events: int = 0  # timed events still ahead in the window

    def summary(self) -> str:
        """A short report for Nova to say and the settings page to show."""
        parts: list[str] = []
        if self.added:
            noun = "reminder" if len(self.added) == 1 else "reminders"
            parts.append(f"Added {len(self.added)} {noun}: {', '.join(self.added)}.")
        if self.moved:
            parts.append(f"Moved {len(self.moved)}: {', '.join(self.moved)}.")
        if self.removed:
            parts.append(f"Removed {len(self.removed)}: {', '.join(self.removed)}.")
        if not parts:
            if self.events == 0:
                parts.append("No timed events left today.")
            else:
                parts.append("No changes: every event today already has its reminder.")
        if self.failed_calendars:
            parts.append(f"Could not read {', '.join(self.failed_calendars)}.")
        return " ".join(parts)


@dataclass(frozen=True)
class _Plan:
    minutes_before: int
    text: str
    important: bool


def _key(calendar: str, uid: str, recurrence_id: str) -> str:
    return f"{calendar}|{uid}|{recurrence_id}"


def _event_key(event: CalendarEvent) -> str:
    return _key(event.calendar, event.uid, event.recurrence_id)


def _source_key(source: CalendarSource) -> str:
    return _key(source.calendar, source.uid, source.recurrence_id)


def _record(event: CalendarEvent, begins: datetime, action: str) -> dict[str, str]:
    """What the state file keeps about a handled event."""
    return {"start": begins.isoformat(), "action": action, "title": event.title}


def _valid_record(entry: object) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("start"), str):
        return False
    try:
        return datetime.fromisoformat(entry["start"]).tzinfo is not None
    except ValueError:
        return False


def calendar_label(entity_id: str) -> str:
    """A readable calendar name from its entity id: calendar.work_shifts is "work shifts"."""
    return entity_id.removeprefix("calendar.").replace("_", " ")


def first_json_object(text: str) -> dict[str, Any] | None:
    """The first JSON object in a reply, which may be wrapped in prose or a code fence."""
    decoder = json.JSONDecoder()
    index = text.find("{")
    while index != -1:
        try:
            value, _ = decoder.raw_decode(text, index)
        except ValueError:
            index = text.find("{", index + 1)
            continue
        if isinstance(value, dict):
            return value
        index = text.find("{", index + 1)
    return None


def _plan(answer: object) -> _Plan | None:
    """A valid reminder answer, or None for skip and for anything unusable."""
    if not isinstance(answer, dict):
        return None
    minutes = answer.get("minutes_before")
    text = answer.get("text")
    important = answer.get("important", False)
    if isinstance(minutes, bool) or not isinstance(minutes, int | float):
        return None
    if minutes != int(minutes) or not 0 <= minutes <= MAX_LEAD_MINUTES:
        return None
    if not isinstance(text, str) or not text.strip() or not isinstance(important, bool):
        return None
    return _Plan(int(minutes), text.strip(), important)


class CalendarScanner:
    def __init__(
        self,
        client: EventSource,
        calendars: list[str],
        store: ReminderStore,
        llm: Completer,
        state_path: Path,
        tz: ZoneInfo,
        clock: Callable[[], datetime],
    ) -> None:
        self._client = client
        self._calendars = calendars
        self._store = store
        self._llm = llm
        self._state_path = state_path
        self._tz = tz
        self._clock = clock
        self._lock = asyncio.Lock()

    def _label(self, title: str, start: datetime) -> str:
        return f"{title} at {start.astimezone(self._tz).strftime('%H:%M')}"

    async def _fetch(
        self, start: datetime, end: datetime, result: ScanResult
    ) -> tuple[list[CalendarEvent], set[str], set[str]]:
        """Events of every ticked calendar, the keys returned, and the calendars read."""
        events: list[CalendarEvent] = []
        returned: set[str] = set()
        read: set[str] = set()
        for calendar in self._calendars:
            try:
                found = await self._client.events(calendar, start, end)
            except CalendarError as exc:
                logger.warning("Calendar scan cannot read %s: %s", calendar, exc)
                result.failed_calendars.append(calendar)
                continue
            read.add(calendar)
            events.extend(found)
            returned.update(_event_key(event) for event in found)
        if self._calendars and not read:
            raise CalendarError("No ticked calendar could be read.")
        return events, returned, read

    def _upcoming(
        self, events: list[CalendarEvent], start: datetime, end: datetime, now: datetime
    ) -> list[tuple[CalendarEvent, datetime]]:
        """Timed events starting inside the window and after now, one per title and start."""
        upcoming: dict[tuple[str, datetime], tuple[CalendarEvent, datetime]] = {}
        for event in events:
            if event.start is None:
                continue
            begins = event.start.astimezone(self._tz)
            if begins <= now or not start <= begins < end:
                continue
            upcoming.setdefault((event.title.strip().lower(), begins), (event, begins))
        return sorted(upcoming.values(), key=lambda pair: pair[1])

    def _load_state(self, day: str) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
        """The whole state file and today's events; events of another day are dropped."""
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError) as exc:
            logger.warning("Calendar scan state unreadable, starting fresh: %s", exc)
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        events = raw.get("events")
        if raw.get("date") != day or not isinstance(events, dict):
            events = {}
        return raw, {key: entry for key, entry in events.items() if _valid_record(entry)}

    def _save_state(self, raw: dict[str, Any], day: str, events: dict[str, Any]) -> None:
        raw["date"] = day
        raw["events"] = events
        try:
            write_atomic(self._state_path, json.dumps(raw, indent=2))
        except OSError as exc:
            raise CalendarError(f"Cannot write {self._state_path.name}: {exc}") from exc

    async def _ask(self, items: list[tuple[str, CalendarEvent, datetime]]) -> dict[str, Any]:
        lines = []
        for id, event, begins in items:
            end = event.end.astimezone(self._tz) if event.end is not None else None
            lines.append(
                json.dumps(
                    {
                        "id": id,
                        "title": event.title,
                        "start": begins.strftime("%Y-%m-%d %H:%M"),
                        "end": end.strftime("%Y-%m-%d %H:%M") if end is not None else "",
                        "calendar": calendar_label(event.calendar),
                        "location": event.location,
                        "description": event.description[:DESCRIPTION_LIMIT],
                    },
                    ensure_ascii=False,
                )
            )
        prompt = PROMPT.format(max_lead=MAX_LEAD_MINUTES) + "\n".join(lines)
        try:
            reply = await self._llm.complete([{"role": "user", "content": prompt}])
        except Exception as exc:
            raise CalendarError(f"The model call failed: {exc}") from exc
        answers = first_json_object(reply)
        if answers is None:
            raise CalendarError("The model did not answer with a JSON object.")
        return answers

    def _pending_by_key(self) -> dict[str, Reminder]:
        pending: dict[str, Reminder] = {}
        for reminder in self._store.calendar_pending():
            assert reminder.source is not None
            pending[_source_key(reminder.source)] = reminder
        return pending

    async def scan(self, start: datetime, end: datetime) -> ScanResult:
        """Bring the window's calendar reminders in line with the calendars."""
        # Two scans at once would both ask the model and add the same reminders
        async with self._lock:
            return await self._scan(start, end)

    async def _scan(self, start: datetime, end: datetime) -> ScanResult:
        now = self._clock().astimezone(self._tz)
        day = start.astimezone(self._tz).date().isoformat()
        result = ScanResult()
        events, returned, read = await self._fetch(start, end, result)
        upcoming = self._upcoming(events, start, end, now)
        result.events = len(upcoming)
        raw, state = self._load_state(day)
        pending = self._pending_by_key()

        to_ask: list[tuple[str, CalendarEvent, datetime]] = []
        for event, begins in upcoming:
            key = _event_key(event)
            seen = state.get(key)
            if seen is not None and datetime.fromisoformat(seen["start"]) == begins:
                continue
            reminder = pending.get(key)
            if seen is not None and reminder is not None and reminder.source is not None:
                self._store.shift(reminder.id, begins - reminder.source.start, begins)
                state[key] = {**seen, "start": begins.isoformat()}
                result.moved.append(self._label(event.title, begins))
                continue
            to_ask.append((f"e{len(to_ask) + 1}", event, begins))

        if to_ask:
            answers = await self._ask(to_ask)
            for id, event, begins in to_ask:
                answer = answers.get(id)
                if isinstance(answer, dict) and answer.get("skip") is True:
                    state[_event_key(event)] = _record(event, begins, "skipped")
                    continue
                plan = _plan(answer)
                if plan is None:
                    logger.warning(
                        "Calendar scan ignored the answer for %s: %r", event.title, answer
                    )
                    continue
                key = _event_key(event)
                due = begins - timedelta(minutes=plan.minutes_before)
                if due <= now:
                    state[key] = _record(event, begins, "skipped")
                    continue
                source = CalendarSource(event.calendar, event.uid, event.recurrence_id, begins)
                try:
                    self._store.create(plan.text, at=due, important=plan.important, source=source)
                except ReminderError as exc:
                    logger.warning("Calendar scan cannot add %s: %s", event.title, exc)
                    continue
                state[key] = _record(event, begins, "reminder")
                result.added.append(self._label(event.title, begins))

        # Pending reminders whose event is gone from a calendar that was read, or whose
        # calendar is no longer ticked, are removed when their event lay in this window.
        for key, reminder in pending.items():
            source = reminder.source
            assert source is not None
            if not start <= source.start < end or source.start <= now:
                continue
            ticked_and_read = source.calendar in read
            if source.calendar in self._calendars and not ticked_and_read:
                continue
            if ticked_and_read and key in returned:
                continue
            self._store.cancel(reminder.id)
            title = state.pop(key, {}).get("title") or reminder.text
            result.removed.append(self._label(title, source.start))

        for key in list(state):
            if key.split("|", 1)[0] in read and key not in returned:
                state.pop(key)
        self._save_state(raw, day, state)
        return result


class Scanner(Protocol):
    async def scan(self, start: datetime, end: datetime) -> ScanResult: ...


def _local(day: date, at: time, tz: ZoneInfo) -> datetime:
    """A local wall time; one in a DST gap moves forward."""
    return datetime.combine(day, at, tzinfo=tz).astimezone(UTC).astimezone(tz)


class CalendarNightly:
    """Runs the scan once a night, catches up after downtime, and keeps the last status."""

    def __init__(
        self,
        scanner: Scanner,
        scan_time: time,
        tz: ZoneInfo,
        clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]],
        state_path: Path,
    ) -> None:
        self._scanner = scanner
        self._scan_time = scan_time
        self._tz = tz
        self._clock = clock
        self._sleep = sleep
        self._state_path = state_path

    def _now(self) -> datetime:
        return self._clock().astimezone(self._tz)

    def _read(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _update(self, **changes: Any) -> None:
        raw = self._read()
        raw.update(changes)
        try:
            write_atomic(self._state_path, json.dumps(raw, indent=2))
        except OSError as exc:
            logger.warning("Cannot write %s: %s", self._state_path.name, exc)

    def _ran_on(self, day: date) -> bool:
        return self._read().get("nightly_date") == day.isoformat()

    def status(self) -> dict[str, Any]:
        """The last scan for the settings page: when, whether it worked, and what it did."""
        status = self._read().get("status")
        if not isinstance(status, dict):
            return {"last_run": None, "ok": False, "message": "Not scanned yet."}
        return {
            "last_run": status.get("last_run"),
            "ok": status.get("ok") is True,
            "message": str(status.get("message", "")),
        }

    async def _scan(self, start: datetime, end: datetime) -> ScanResult | str:
        """One scan; the result, or the error message. The status is recorded either way."""
        when = self._clock().astimezone(UTC).isoformat()
        try:
            result = await self._scanner.scan(start, end)
        except Exception as exc:
            if not isinstance(exc, CalendarError):
                logger.exception("Calendar scan failed")
            message = str(exc) or type(exc).__name__
            self._update(status={"last_run": when, "ok": False, "message": message})
            return message
        self._update(status={"last_run": when, "ok": True, "message": result.summary()})
        return result

    async def scan_now(self) -> ScanResult | str:
        """A requested scan from now to the end of today."""
        now = self._now()
        end = _local(now.date() + timedelta(days=1), time(0, 0), self._tz)
        return await self._scan(now, end)

    async def _nightly(self, day: date, start: datetime) -> None:
        """The night's scan with its retries; the day counts as done only after a success."""
        end = _local(day + timedelta(days=1), time(0, 0), self._tz)
        for attempt in range(RETRIES + 1):
            if attempt:
                await self._sleep(RETRY_SECONDS)
            outcome = await self._scan(start, end)
            if isinstance(outcome, ScanResult):
                self._update(nightly_date=day.isoformat())
                return
            logger.warning("Nightly calendar scan failed (try %d): %s", attempt + 1, outcome)

    async def run(self) -> None:
        now = self._now()
        today = now.date()
        if now >= _local(today, self._scan_time, self._tz) and not self._ran_on(today):
            await self._nightly(today, now)
        while True:
            now = self._now()
            day = now.date()
            target = _local(day, self._scan_time, self._tz)
            if target <= now or self._ran_on(day):
                day += timedelta(days=1)
                target = _local(day, self._scan_time, self._tz)
            await self._sleep(max(0.0, (target - now).total_seconds()))
            await self._nightly(day, _local(day, time(0, 0), self._tz))


def scan_calendar_tool(nightly: CalendarNightly) -> ToolSpec:
    async def handler(args: dict[str, Any]) -> str:
        outcome = await nightly.scan_now()
        if isinstance(outcome, str):
            return f"Calendar scan failed: {outcome}"
        return outcome.summary()

    return ToolSpec(
        name="scan_calendar",
        description=(
            "Scan the owner's calendars for the rest of today and add, move or remove the "
            "reminders for their events. Use it when the owner asks you to check or scan "
            "their calendar, for example after adding an event. Returns what changed."
        ),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=handler,
        source="builtin",
    )
