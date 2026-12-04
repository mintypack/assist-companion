"""Reminders and timers: a JSON file in the data directory, plus the schedule math for repeats."""

import json
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from companion.atomic import write_atomic
from companion.builtin_tools import utc_now

logger = logging.getLogger(__name__)

Kind = Literal["reminder", "timer"]
Status = Literal["pending", "ringing", "snoozed"]

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
KINDS = ("reminder", "timer")
STATUSES = ("pending", "ringing", "snoozed")
TEXT_LIMIT = 200
MAX_TIMES = 12
MAX_MINUTES = 7 * 24 * 60
# Days ahead (inclusive) that are shown by weekday alone, without the date
WEEKDAY_ONLY_DAYS = 6


class ReminderError(ValueError):
    """A reminder request or file that cannot be used; the message is shown as is."""


@dataclass(frozen=True)
class Repeat:
    times: tuple[str, ...]  # sorted unique "HH:MM" local times
    days: tuple[str, ...]  # allowed weekdays; empty means every day


@dataclass(frozen=True)
class CalendarSource:
    """The calendar event a reminder was made for by the calendar scan."""

    calendar: str  # calendar entity id
    uid: str
    recurrence_id: str  # empty for a one-off event
    start: datetime  # the event start the reminder was timed from


@dataclass(frozen=True)
class Reminder:
    id: str
    kind: Kind
    text: str
    due: datetime
    repeat: Repeat | None
    important: bool
    status: Status
    created: datetime
    done_on: date | None
    rang_at: datetime | None
    source: CalendarSource | None = None


def parse_repeat(value: object) -> Repeat:
    """Build a Repeat from a mapping with "times" and optional "days", or raise ReminderError."""
    if not isinstance(value, dict):
        raise ReminderError('repeat must be an object like {"times": ["08:00"], "days": ["mon"]}.')
    raw_times: object = value.get("times")
    if not isinstance(raw_times, list) or not raw_times:
        raise ReminderError("repeat.times must be a list of HH:MM times.")
    times: set[str] = set()
    for item in raw_times:
        if not isinstance(item, str):
            raise ReminderError(f"Bad repeat time {item!r}, use HH:MM.")
        try:
            times.add(datetime.strptime(item.strip(), "%H:%M").strftime("%H:%M"))
        except ValueError:
            raise ReminderError(f"Bad repeat time {item!r}, use HH:MM.") from None
    if len(times) > MAX_TIMES:
        raise ReminderError(f"repeat.times can hold at most {MAX_TIMES} times.")
    raw_days: object = value.get("days", [])
    if not isinstance(raw_days, list):
        raise ReminderError('repeat.days must be a list such as ["mon", "fri"].')
    days: set[str] = set()
    for item in raw_days:
        name = item.strip().lower() if isinstance(item, str) else item
        if name not in DAYS:
            raise ReminderError(f"Bad repeat day {item!r}, use {', '.join(DAYS)}.")
        days.add(name)
    return Repeat(
        times=tuple(sorted(times)),
        days=tuple(day for day in DAYS if day in days),
    )


def _normalize(moment: datetime, tz: ZoneInfo) -> datetime:
    """Express an instant in tz; a local time that falls in a DST gap moves forward."""
    return moment.astimezone(UTC).astimezone(tz)


def parse_local_time(text: str, tz: ZoneInfo) -> datetime:
    """Parse "YYYY-MM-DD HH:MM" (local to tz) or ISO 8601 with an offset, or raise ReminderError."""
    cleaned = text.strip()
    try:
        naive = datetime.strptime(cleaned, "%Y-%m-%d %H:%M")
        return _normalize(naive.replace(tzinfo=tz), tz)
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        raise ReminderError(
            f"Cannot read the time {text!r}. Use YYYY-MM-DD HH:MM or ISO 8601 with an offset."
        ) from None
    if parsed.tzinfo is None:
        raise ReminderError(
            f"The time {text!r} has no offset. Use YYYY-MM-DD HH:MM or add an offset."
        )
    return parsed.astimezone(tz)


def next_occurrence(repeat: Repeat, after: datetime, tz: ZoneInfo) -> datetime:
    """The first repeat time strictly after `after`, on an allowed day, in tz."""
    start = after.astimezone(tz).date()
    # Eight days cover every weekday at least once after today
    for offset in range(9):
        day = start + timedelta(days=offset)
        if repeat.days and DAYS[day.weekday()] not in repeat.days:
            continue
        for text in repeat.times:
            hour, minute = int(text[:2]), int(text[3:])
            candidate = _normalize(datetime.combine(day, time(hour, minute), tzinfo=tz), tz)
            if candidate > after:
                return candidate
    raise ReminderError("The repeat schedule has no upcoming time.")


def _end_of_day(day: date, tz: ZoneInfo) -> datetime:
    """The last instant of a local day."""
    midnight = datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=tz)
    return _normalize(midnight, tz) - timedelta(microseconds=1)


def _to_json(item: Reminder) -> dict[str, Any]:
    return {
        "id": item.id,
        "kind": item.kind,
        "text": item.text,
        "due": item.due.isoformat(),
        "repeat": _repeat_json(item.repeat),
        "important": item.important,
        "status": item.status,
        "created": item.created.isoformat(),
        "done_on": item.done_on.isoformat() if item.done_on else None,
        "rang_at": item.rang_at.isoformat() if item.rang_at else None,
        "source": _source_json(item.source),
    }


def _source_json(source: CalendarSource | None) -> dict[str, Any] | None:
    if source is None:
        return None
    return {
        "calendar": source.calendar,
        "uid": source.uid,
        "recurrence_id": source.recurrence_id,
        "start": source.start.isoformat(),
    }


def _read_source(value: object, tz: ZoneInfo) -> CalendarSource | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TypeError("source is not an object")
    calendar, uid, recurrence_id = value["calendar"], value["uid"], value["recurrence_id"]
    if not all(isinstance(part, str) for part in (calendar, uid, recurrence_id)):
        raise TypeError("source fields are not strings")
    return CalendarSource(
        calendar=calendar,
        uid=uid,
        recurrence_id=recurrence_id,
        start=_read_time(value["start"], tz),
    )


def _repeat_json(repeat: Repeat | None) -> dict[str, Any] | None:
    if repeat is None:
        return None
    return {"times": list(repeat.times), "days": list(repeat.days)}


def reminder_json(reminder: Reminder) -> dict[str, Any]:
    """The reminder as shown to the settings page and the stage."""
    return {
        "id": reminder.id,
        "kind": reminder.kind,
        "text": reminder.text,
        "due": reminder.due.isoformat(),
        "repeat": _repeat_json(reminder.repeat),
        "important": reminder.important,
        "status": reminder.status,
        "created": reminder.created.isoformat(),
    }


def _read_time(value: object, tz: ZoneInfo) -> datetime:
    """Read a stored ISO time; one without an offset is local to tz."""
    if not isinstance(value, str):
        raise TypeError("time is not a string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return _normalize(parsed.replace(tzinfo=tz), tz)
    return parsed.astimezone(tz)


def _from_json(entry: object, tz: ZoneInfo) -> Reminder:
    """Read one stored entry; raises KeyError, TypeError or ValueError when it is malformed."""
    if not isinstance(entry, dict):
        raise TypeError("entry is not an object")
    kind = entry["kind"]
    status = entry["status"]
    if kind not in KINDS or status not in STATUSES:
        raise ValueError("unknown kind or status")
    raw_id = entry["id"]
    if not isinstance(raw_id, str) or not raw_id.startswith("r") or not raw_id[1:].isdigit():
        raise ValueError("bad id")
    text = entry["text"]
    if not isinstance(text, str):
        raise TypeError("text is not a string")
    raw_repeat = entry["repeat"]
    raw_done = entry.get("done_on")
    raw_rang = entry.get("rang_at")
    return Reminder(
        id=raw_id,
        kind=kind,
        text=text,
        due=_read_time(entry["due"], tz),
        repeat=None if raw_repeat is None else parse_repeat(raw_repeat),
        important=bool(entry["important"]),
        status=status,
        created=_read_time(entry["created"], tz),
        done_on=None if raw_done is None else date.fromisoformat(raw_done),
        rang_at=None if raw_rang is None else _read_time(raw_rang, tz),
        source=_read_source(entry.get("source"), tz),
    )


class ReminderStore:
    def __init__(self, path: Path, tz: ZoneInfo, now: Callable[[], datetime] = utc_now) -> None:
        self._path = path
        self._tz = tz
        self._now = now
        self._listeners: list[Callable[[], None]] = []

    def _load(self) -> tuple[int, list[Reminder]]:
        """Read the file afresh. A missing file is empty; an unreadable one raises."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return 1, []
        except (OSError, ValueError) as exc:
            raise ReminderError(f"Cannot read {self._path.name}: {exc}") from exc
        try:
            if not isinstance(raw, dict) or not isinstance(raw["reminders"], list):
                raise TypeError("expected an object with a reminders list")
            items = [_from_json(entry, self._tz) for entry in raw["reminders"]]
            next_id = int(raw["next_id"])
            ids = [item.id for item in items]
            if len(set(ids)) != len(ids):
                raise ValueError("duplicate reminder ids")
        except (KeyError, TypeError, ValueError) as exc:
            raise ReminderError(f"Cannot read {self._path.name}: bad content ({exc!r}).") from exc
        # Hand edits may add entries; never hand out an id that is already in the file
        highest = max((int(item.id[1:]) for item in items), default=0)
        return max(next_id, highest + 1), items

    def _save(self, next_id: int, items: list[Reminder]) -> None:
        content = {"next_id": next_id, "reminders": [_to_json(item) for item in items]}
        try:
            write_atomic(self._path, json.dumps(content, indent=2))
        except OSError as exc:
            raise ReminderError(f"Cannot write {self._path.name}: {exc}") from exc
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                logger.exception("Reminder listener failed")

    @property
    def path(self) -> Path:
        return self._path

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call `callback` after every successful write; the result removes it again."""
        self._listeners.append(callback)

        def unsubscribe() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return unsubscribe

    def all(self) -> list[Reminder]:
        _, items = self._load()
        return sorted(items, key=lambda item: item.due)

    def get(self, id: str) -> Reminder | None:
        return next((item for item in self.all() if item.id == id), None)

    def create(
        self,
        text: str,
        *,
        at: datetime | None = None,
        in_minutes: float | None = None,
        repeat: Repeat | None = None,
        important: bool = False,
        kind: Kind = "reminder",
        source: CalendarSource | None = None,
    ) -> Reminder:
        text = text.strip()
        if not 1 <= len(text) <= TEXT_LIMIT:
            raise ReminderError(f"The text must be 1 to {TEXT_LIMIT} characters.")
        if at is not None and in_minutes is not None:
            raise ReminderError("Give either at or in_minutes, not both.")
        if kind == "timer":
            if repeat is not None:
                raise ReminderError("A timer cannot repeat.")
            if at is None and in_minutes is None:
                raise ReminderError("A timer needs in_minutes or at.")
            important = True
        if repeat is None and at is None and in_minutes is None:
            raise ReminderError("Give at or in_minutes.")
        if in_minutes is not None and not 0 < in_minutes <= MAX_MINUTES:
            raise ReminderError("in_minutes must be above 0 and at most 10080 (7 days).")
        now = self._now().astimezone(self._tz)
        if at is not None and at < now:
            raise ReminderError("That time is in the past.")
        start = at
        if in_minutes is not None:
            start = now + timedelta(minutes=in_minutes)
        if repeat is not None:
            # An explicit start is the earliest allowed due time, so it may itself match
            earliest = now if start is None else start - timedelta(minutes=1)
            due = next_occurrence(repeat, earliest, self._tz)
        else:
            assert start is not None
            due = start.astimezone(self._tz)
        next_id, items = self._load()
        reminder = Reminder(
            id=f"r{next_id}",
            kind=kind,
            text=text,
            due=due,
            repeat=repeat,
            important=important,
            status="pending",
            created=now,
            done_on=None,
            rang_at=None,
            source=source,
        )
        self._save(next_id + 1, [*items, reminder])
        return reminder

    def _find(self, id: str) -> tuple[int, list[Reminder], Reminder]:
        next_id, items = self._load()
        for item in items:
            if item.id == id:
                return next_id, items, item
        raise ReminderError(f"No reminder {id}.")

    def _replace(self, next_id: int, items: list[Reminder], new: Reminder) -> Reminder:
        self._save(next_id, [new if item.id == new.id else item for item in items])
        return new

    def _remove(self, next_id: int, items: list[Reminder], id: str) -> None:
        self._save(next_id, [item for item in items if item.id != id])

    def advance(self, id: str) -> Reminder | None:
        """Delivered or ring timed out: drop a one-off, move a repeating one to its next time."""
        next_id, items, item = self._find(id)
        if item.repeat is None:
            self._remove(next_id, items, id)
            return None
        due = next_occurrence(item.repeat, self._now().astimezone(self._tz), self._tz)
        return self._replace(next_id, items, replace(item, due=due, status="pending", rang_at=None))

    def done(self, id: str) -> Reminder | None:
        """Explicitly done: drop a one-off, skip the rest of today for a repeating one."""
        next_id, items, item = self._find(id)
        if item.repeat is None:
            self._remove(next_id, items, id)
            return None
        today = self._now().astimezone(self._tz).date()
        due = next_occurrence(item.repeat, _end_of_day(today, self._tz), self._tz)
        return self._replace(
            next_id,
            items,
            replace(item, due=due, status="pending", rang_at=None, done_on=today),
        )

    def cancel(self, id: str) -> None:
        next_id, items, _ = self._find(id)
        self._remove(next_id, items, id)

    def snooze(self, id: str, minutes: int) -> Reminder:
        next_id, items, item = self._find(id)
        due = self._now().astimezone(self._tz) + timedelta(minutes=minutes)
        return self._replace(next_id, items, replace(item, due=due, status="snoozed", rang_at=None))

    def add_time(self, id: str, minutes: int) -> Reminder:
        """Move the due time later, keeping the status."""
        next_id, items, item = self._find(id)
        return self._replace(
            next_id, items, replace(item, due=item.due + timedelta(minutes=minutes))
        )

    def shift(self, id: str, delta: timedelta, start: datetime) -> Reminder:
        """Move a calendar reminder with its event: due moves by delta, the source gets start."""
        next_id, items, item = self._find(id)
        if item.source is None:
            raise ReminderError(f"Reminder {id} is not from the calendar.")
        source = replace(item.source, start=start.astimezone(self._tz))
        return self._replace(next_id, items, replace(item, due=item.due + delta, source=source))

    def calendar_pending(self) -> list[Reminder]:
        """Calendar reminders that have not gone off: pending and due in the future."""
        now = self._now()
        return [
            item
            for item in self.all()
            if item.source is not None and item.status == "pending" and item.due > now
        ]

    def ring(self, id: str) -> Reminder:
        next_id, items, item = self._find(id)
        now = self._now().astimezone(self._tz)
        return self._replace(next_id, items, replace(item, status="ringing", rang_at=now))


def _when(due: datetime, now: datetime) -> str:
    """The due time as text: HH:MM today, weekday this week, weekday and date otherwise."""
    clock = due.strftime("%H:%M")
    days_ahead = (due.date() - now.date()).days
    if days_ahead == 0:
        text = clock
        minutes = math.ceil((due - now).total_seconds() / 60)
        if 0 <= minutes < 60:
            text += f" (in {max(minutes, 1)} min)"
        return text
    weekday = DAYS[due.weekday()].capitalize()
    if 0 < days_ahead <= WEEKDAY_ONLY_DAYS:
        return f"{weekday} {clock}"
    return f"{weekday} {due.day} {MONTHS[due.month - 1]} {clock}"


def describe(reminder: Reminder, tz: ZoneInfo, now: datetime) -> str:
    """One line for the model and the settings page."""
    when = _when(reminder.due.astimezone(tz), now.astimezone(tz))
    if reminder.kind == "timer":
        parts = [f'{reminder.id}: timer "{reminder.text}"', f"rings {when}"]
    else:
        lead = "due" if reminder.repeat is None else "next"
        parts = [f'{reminder.id}: reminder "{reminder.text}"', f"{lead} {when}"]
    if reminder.repeat is not None:
        days = "every day" if not reminder.repeat.days else "on " + ", ".join(reminder.repeat.days)
        parts.append(f"repeats {', '.join(reminder.repeat.times)} {days}")
    if reminder.important and reminder.kind != "timer":
        parts.append("important")
    if reminder.status == "ringing":
        parts.append("ringing now")
    elif reminder.status == "snoozed":
        parts.append("snoozed")
    return ", ".join(parts)
