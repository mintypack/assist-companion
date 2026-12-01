import math
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

from companion.builtin_tools import read_arguments, utc_now
from companion.registry import ToolSpec
from companion.reminders import (
    KINDS,
    MAX_MINUTES,
    Kind,
    ReminderError,
    ReminderStore,
    describe,
    parse_local_time,
    parse_repeat,
)

DEFAULT_SNOOZE_MINUTES = 10
UNKNOWN_ID_HINT = (
    " It may have been delivered already; create a new reminder if the owner wants it again."
)

ID_PROPERTY = {"type": "string", "description": "Reminder id, like r1."}


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def reminder_tools(
    store: ReminderStore, tz: ZoneInfo, now: Callable[[], datetime] = utc_now
) -> list[ToolSpec]:
    def line(item: Any) -> str:
        return describe(item, tz, now())

    def failure(exc: ReminderError, unknown_id_hint: bool = False) -> str:
        message = f"Error: {exc}"
        if unknown_id_hint and str(exc).startswith("No reminder "):
            message += UNKNOWN_ID_HINT
        return message

    async def create(arguments: dict[str, Any]) -> str:
        values = read_arguments(arguments, ["text"])
        if isinstance(values, str):
            return values
        at_text = arguments.get("at")
        in_minutes = arguments.get("in_minutes")
        repeat_value = arguments.get("repeat")
        important = arguments.get("important", False)
        kind = arguments.get("kind", "reminder")
        if at_text is not None and not isinstance(at_text, str):
            return "Error: at must be a string"
        if in_minutes is not None and not _is_number(in_minutes):
            return "Error: in_minutes must be a number"
        if not isinstance(important, bool):
            return "Error: important must be true or false"
        if kind not in KINDS:
            return f"Error: kind must be one of {', '.join(KINDS)}"
        try:
            at = parse_local_time(at_text, tz) if at_text is not None else None
            repeat = parse_repeat(repeat_value) if repeat_value is not None else None
            created = store.create(
                values["text"],
                at=at,
                in_minutes=in_minutes,
                repeat=repeat,
                important=important,
                kind=cast(Kind, kind),
            )
        except ReminderError as exc:
            return failure(exc)
        return f"Created {line(created)}"

    async def list_all(arguments: dict[str, Any]) -> str:
        items = store.all()
        if not items:
            return "No reminders or timers."
        return "\n".join(line(item) for item in items)

    def by_id(
        verb: str, action: Callable[[str], Any], hint: bool
    ) -> Callable[[dict[str, Any]], Awaitable[str]]:
        async def handler(arguments: dict[str, Any]) -> str:
            values = read_arguments(arguments, ["id"])
            if isinstance(values, str):
                return values
            try:
                remaining = action(values["id"])
            except ReminderError as exc:
                return failure(exc, hint)
            if remaining is None:
                return f"{verb} {values['id']}."
            return f"{verb}. {line(remaining)}"

        return handler

    async def snooze(arguments: dict[str, Any]) -> str:
        values = read_arguments(arguments, ["id"])
        if isinstance(values, str):
            return values
        minutes = arguments.get("minutes", DEFAULT_SNOOZE_MINUTES)
        # The store takes whole minutes, so the range is checked after rounding
        whole = round(minutes) if _is_number(minutes) and math.isfinite(minutes) else 0
        if not 1 <= whole <= MAX_MINUTES:
            return f"Error: minutes must be a number from 1 to {MAX_MINUTES}"
        try:
            snoozed = store.snooze(values["id"], whole)
        except ReminderError as exc:
            return failure(exc, True)
        return f"Snoozed. {line(snoozed)}"

    async def add_time(arguments: dict[str, Any]) -> str:
        values = read_arguments(arguments, ["id"])
        if isinstance(values, str):
            return values
        minutes = arguments.get("minutes", 0)
        whole = round(minutes) if _is_number(minutes) and math.isfinite(minutes) else 0
        if not 1 <= whole <= MAX_MINUTES:
            return f"Error: minutes must be a number from 1 to {MAX_MINUTES}"
        try:
            longer = store.add_time(values["id"], whole)
        except ReminderError as exc:
            return failure(exc, True)
        return f"Added {whole} min. {line(longer)}"

    def spec(name: str, description: str, properties: dict[str, Any], required: list[str], handler):
        return ToolSpec(
            name=name,
            description=description,
            parameters={"type": "object", "properties": properties, "required": required},
            handler=handler,
            source="builtin",
        )

    return [
        spec(
            "reminder_create",
            (
                "Create a reminder or a timer. Give at (a local date and time) or in_minutes, "
                "or repeat for a daily or weekly schedule. Timers use in_minutes."
            ),
            {
                "text": {"type": "string", "description": "What to remind the owner about."},
                "at": {
                    "type": "string",
                    "description": "Local date and time, YYYY-MM-DD HH:MM.",
                },
                "in_minutes": {"type": "number", "description": "Minutes from now."},
                "repeat": {
                    "type": "object",
                    "description": (
                        "Repeating schedule: times are local HH:MM; days are mon to sun, "
                        "empty means every day."
                    ),
                    "properties": {
                        "times": {"type": "array", "items": {"type": "string"}},
                        "days": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                            },
                        },
                    },
                    "required": ["times"],
                },
                "important": {
                    "type": "boolean",
                    "description": "Ring an alarm until the owner answers.",
                },
                "kind": {"type": "string", "enum": list(KINDS)},
            },
            ["text"],
            create,
        ),
        spec(
            "reminder_list",
            "List all pending reminders and timers with their ids.",
            {},
            [],
            list_all,
        ),
        spec(
            "reminder_done",
            (
                "Mark a reminder done. A one-off is removed; a repeating one skips the rest "
                "of today."
            ),
            {"id": ID_PROPERTY},
            ["id"],
            by_id("Done", store.done, True),
        ),
        spec(
            "reminder_cancel",
            "Delete a reminder or timer completely, including all its repeats.",
            {"id": ID_PROPERTY},
            ["id"],
            by_id("Cancelled", store.cancel, False),
        ),
        spec(
            "reminder_snooze",
            "Postpone a reminder or timer; it comes back after the given minutes.",
            {
                "id": ID_PROPERTY,
                "minutes": {"type": "number", "description": "Default 10."},
            },
            ["id"],
            snooze,
        ),
        spec(
            "reminder_add_time",
            "Add minutes to a running timer or a reminder, moving its due time later.",
            {
                "id": ID_PROPERTY,
                "minutes": {"type": "number", "description": "Minutes to add."},
            },
            ["id", "minutes"],
            add_time,
        ),
    ]
