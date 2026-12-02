import math
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from companion.builtin_tools import utc_now
from companion.quiet import QuietError, QuietStore, describe_held
from companion.registry import ToolSpec
from companion.reminders import ReminderError, parse_local_time

MAX_QUIET_MINUTES = 24 * 60
CLOCK_TIME = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def quiet_tools(
    store: QuietStore, tz: ZoneInfo, now: Callable[[], datetime] = utc_now
) -> list[ToolSpec]:
    def when(until: datetime | None) -> str:
        if until is None:
            return "until the owner turns it off"
        local = until.astimezone(tz)
        today = now().astimezone(tz).date()
        if local.date() == today:
            return f"until {local:%H:%M}"
        if local.date() == today + timedelta(days=1):
            return f"until {local:%H:%M} tomorrow"
        return f"until {local:%Y-%m-%d %H:%M}"

    def end_time(minutes: object, until: object) -> datetime | str | None:
        """The end time from the arguments, None for no end, or an error message."""
        if minutes is not None and until is not None:
            return "Error: give minutes or until, not both"
        if minutes is not None:
            whole = 0
            if isinstance(minutes, int | float) and not isinstance(minutes, bool):
                whole = round(minutes) if math.isfinite(minutes) else 0
            if not 1 <= whole <= MAX_QUIET_MINUTES:
                return f"Error: minutes must be a number from 1 to {MAX_QUIET_MINUTES}"
            return now() + timedelta(minutes=whole)
        if until is None:
            return None
        if not isinstance(until, str):
            return "Error: until must be a string"
        local_now = now().astimezone(tz)
        clock = CLOCK_TIME.match(until)
        if clock is not None:
            hour, minute = int(clock.group(1)), int(clock.group(2))
            if hour > 23 or minute > 59:
                return f"Error: {until!r} is not a time of day"
            # A bare time that has passed today means tomorrow
            text = f"{local_now:%Y-%m-%d} {hour:02d}:{minute:02d}"
            moment = parse_local_time(text, tz)
            if moment <= local_now:
                moment = parse_local_time(
                    f"{local_now + timedelta(days=1):%Y-%m-%d} {hour:02d}:{minute:02d}", tz
                )
            return moment
        try:
            moment = parse_local_time(until, tz)
        except ReminderError as exc:
            return f"Error: {exc}"
        if moment <= local_now:
            return "Error: until is in the past"
        return moment

    async def turn_on(arguments: dict[str, Any]) -> str:
        end = end_time(arguments.get("minutes"), arguments.get("until"))
        if isinstance(end, str):
            return end
        try:
            state = store.turn_on(end)
        except QuietError as exc:
            return f"Error: {exc}"
        return f"Quiet mode on {when(state.until)}."

    async def turn_off(arguments: dict[str, Any]) -> str:
        if not store.state().on:
            return "Quiet mode was not on."
        try:
            store.turn_off()
            held = store.take_held()
        except QuietError as exc:
            return f"Error: {exc}"
        if not held:
            return "Quiet mode off."
        return (
            "Quiet mode off. These went to the owner's phone while it was on; "
            f"mention them briefly:\n{describe_held(held)}"
        )

    async def status(arguments: dict[str, Any]) -> str:
        state = store.state()
        if not state.on:
            return "Quiet mode is off."
        return f"Quiet mode is on {when(state.until)}."

    def spec(name: str, description: str, properties: dict[str, Any], handler) -> ToolSpec:
        return ToolSpec(
            name=name,
            description=description,
            parameters={"type": "object", "properties": properties, "required": []},
            handler=handler,
            source="builtin",
        )

    return [
        spec(
            "quiet_on",
            (
                "Turn on quiet mode: you do not speak up on your own (reminders only show on "
                "screen, alarms chime once). Give minutes or until; neither means until the "
                "owner turns it off."
            ),
            {
                "minutes": {"type": "number", "description": "Minutes from now, up to 1440."},
                "until": {
                    "type": "string",
                    "description": "Local end time, HH:MM or YYYY-MM-DD HH:MM.",
                },
            },
            turn_on,
        ),
        spec(
            "quiet_off",
            "Turn off quiet mode. The result lists what went to the owner's phone meanwhile.",
            {},
            turn_off,
        ),
        spec("quiet_status", "Tell whether quiet mode is on and until when.", {}, status),
    ]
