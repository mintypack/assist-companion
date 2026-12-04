import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import ValidationError

from companion.calendars import CalendarClient, CalendarError
from companion.config import HomeAssistantConfig

pytestmark = pytest.mark.anyio

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
START = datetime(2026, 12, 3, 0, 0, tzinfo=TZ)
END = datetime(2026, 12, 4, 0, 0, tzinfo=TZ)

TIMED = {
    "summary": "Standup",
    "start": {"dateTime": "2026-12-03T14:00:00+07:00"},
    "end": {"dateTime": "2026-12-03T14:15:00+07:00"},
    "location": "Room 2",
    "description": "Daily sync",
    "uid": "abc",
    "recurrence_id": "20261203T070000Z",
    "rrule": "FREQ=DAILY",
}
ALL_DAY = {
    "summary": "Holiday",
    "start": {"date": "2026-12-03"},
    "end": {"date": "2026-12-04"},
    "location": None,
    "description": None,
    "uid": "hol",
    "recurrence_id": None,
    "rrule": None,
}


def client_for(handler) -> CalendarClient:
    return CalendarClient("http://ha.local:8123/", "tok", transport=httpx.MockTransport(handler))


def events_handler(events, seen=None):
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=events)

    return handle


async def test_lists_calendars():
    def handle(request):
        assert request.url.path == "/api/calendars"
        assert request.headers["Authorization"] == "Bearer tok"
        return httpx.Response(200, json=[{"entity_id": "calendar.work", "name": "Work"}])

    assert await client_for(handle).calendars() == [("calendar.work", "Work")]


async def test_timed_event_parsed():
    seen: list[httpx.Request] = []
    [event] = await client_for(events_handler([TIMED], seen)).events("calendar.work", START, END)
    assert seen[0].url.path == "/api/calendars/calendar.work"
    assert datetime.fromisoformat(seen[0].url.params["start"]) == START
    assert event.calendar == "calendar.work"
    assert event.uid == "abc" and event.recurrence_id == "20261203T070000Z"
    assert event.title == "Standup"
    assert event.start == datetime(2026, 12, 3, 14, 0, tzinfo=TZ)
    assert event.end == datetime(2026, 12, 3, 14, 15, tzinfo=TZ)
    assert event.location == "Room 2" and event.description == "Daily sync"


async def test_all_day_event_has_no_start():
    [event] = await client_for(events_handler([ALL_DAY])).events("calendar.work", START, END)
    assert event.start is None and event.end is None


async def test_null_recurrence_id_is_empty():
    [event] = await client_for(events_handler([ALL_DAY])).events("calendar.work", START, END)
    assert event.recurrence_id == ""
    assert event.location == "" and event.description == ""


async def test_http_error_raises():
    client = client_for(lambda request: httpx.Response(401, text="Unauthorized"))
    with pytest.raises(CalendarError, match="401"):
        await client.events("calendar.work", START, END)


async def test_unreadable_answer_raises():
    client = client_for(lambda request: httpx.Response(200, content=json.dumps({"x": 1})))
    with pytest.raises(CalendarError):
        await client.events("calendar.work", START, END)


async def test_unreachable_raises():
    def handle(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(CalendarError):
        await client_for(handle).calendars()


def test_scan_time_validated():
    assert HomeAssistantConfig(url="http://ha:8123").calendar_scan_time == "01:00"
    assert (
        HomeAssistantConfig(url="http://ha:8123", calendar_scan_time="7:05").calendar_scan_time
        == "07:05"
    )
    with pytest.raises(ValidationError):
        HomeAssistantConfig(url="http://ha:8123", calendar_scan_time="25:00")


def test_calendar_ids_validated():
    config = HomeAssistantConfig(url="http://ha:8123", calendars=["calendar.work", "calendar.work"])
    assert config.calendars == ["calendar.work"]
    with pytest.raises(ValidationError):
        HomeAssistantConfig(url="http://ha:8123", calendars=["light.kitchen"])
