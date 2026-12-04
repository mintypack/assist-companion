"""Reads Home Assistant calendars through its REST API (the calendar service has no event uid)."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

import httpx

TIMEOUT = 15.0


class CalendarError(Exception):
    """A calendar that cannot be read; the message is shown as is."""


@dataclass(frozen=True)
class CalendarEvent:
    calendar: str
    uid: str
    recurrence_id: str  # empty for a one-off event
    title: str
    start: datetime | None  # None for an all-day event
    end: datetime | None
    location: str
    description: str


def _moment(value: object) -> datetime | None:
    """A timed start or end, or None for a date-only (all-day) one."""
    if not isinstance(value, dict):
        raise ValueError("start or end is not an object")
    if "dateTime" in value:
        parsed = datetime.fromisoformat(str(value["dateTime"]))
        if parsed.tzinfo is None:
            raise ValueError("event time has no offset")
        return parsed
    date.fromisoformat(str(value["date"]))
    return None


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _event(calendar: str, raw: Any) -> CalendarEvent:
    if not isinstance(raw, dict):
        raise ValueError("event is not an object")
    return CalendarEvent(
        calendar=calendar,
        uid=_text(raw.get("uid")),
        recurrence_id=_text(raw.get("recurrence_id")),
        title=_text(raw.get("summary")),
        start=_moment(raw["start"]),
        end=_moment(raw["end"]),
        location=_text(raw.get("location")),
        description=_text(raw.get("description")),
    )


class CalendarClient:
    def __init__(
        self, url: str, token: str, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._base = url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}
        self._transport = transport

    async def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, transport=self._transport) as http:
                response = await http.get(self._base + path, params=params, headers=self._headers)
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as exc:
            raise CalendarError(
                f"Home Assistant answered {exc.response.status_code} for {path}."
            ) from exc
        except httpx.HTTPError as exc:
            raise CalendarError(f"Cannot reach Home Assistant: {exc}") from exc
        except ValueError as exc:
            raise CalendarError(f"Home Assistant sent an unreadable answer for {path}.") from exc

    async def calendars(self) -> list[tuple[str, str]]:
        """The calendars Home Assistant has, as (entity id, name)."""
        raw = await self._get("/api/calendars")
        try:
            return [
                (str(item["entity_id"]), str(item.get("name") or item["entity_id"])) for item in raw
            ]
        except (KeyError, TypeError) as exc:
            raise CalendarError("Home Assistant sent an unreadable calendar list.") from exc

    async def events(self, calendar: str, start: datetime, end: datetime) -> list[CalendarEvent]:
        """Events of one calendar overlapping start to end."""
        params = {"start": start.isoformat(), "end": end.isoformat()}
        raw = await self._get(f"/api/calendars/{quote(calendar)}", params)
        if not isinstance(raw, list):
            raise CalendarError(f"Home Assistant sent an unreadable event list for {calendar}.")
        try:
            return [_event(calendar, item) for item in raw]
        except (KeyError, TypeError, ValueError) as exc:
            raise CalendarError(f"Home Assistant sent an unreadable event for {calendar}.") from exc
