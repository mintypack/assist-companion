import json
import math
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from companion.reminder_tools import reminder_tools
from companion.reminders import ReminderStore

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
NOW = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)


def now() -> datetime:
    return NOW


@pytest.fixture
def store(tmp_path):
    return ReminderStore(tmp_path / "reminders.json", TZ, now)


@pytest.fixture
def tools(store):
    return {spec.name: spec for spec in reminder_tools(store, TZ, now)}


async def call(tools, name, **arguments):
    return await tools[name].handler(arguments)


def test_tools_are_builtin(tools):
    assert set(tools) == {
        "reminder_create",
        "reminder_list",
        "reminder_done",
        "reminder_cancel",
        "reminder_snooze",
        "reminder_add_time",
    }
    assert {spec.source for spec in tools.values()} == {"builtin"}


@pytest.mark.anyio
async def test_create_with_in_minutes_returns_description(tools, store):
    result = await call(tools, "reminder_create", text="stove", in_minutes=5, kind="timer")
    assert result.startswith("Created r1: timer")
    assert "stove" in result
    assert store.get("r1") is not None


@pytest.mark.anyio
async def test_create_with_local_at(tools, store):
    result = await call(tools, "reminder_create", text="call mom", at="2026-12-02 09:30")
    assert result.startswith("Created r1: reminder")
    due = store.get("r1").due
    assert (due.hour, due.minute, due.day) == (9, 30, 2)


@pytest.mark.anyio
async def test_create_repeating_with_days(tools, store):
    result = await call(
        tools,
        "reminder_create",
        text="pills",
        repeat={"times": ["08:00", "20:00"], "days": ["mon", "fri"]},
        important=True,
    )
    assert "repeats 08:00, 20:00 on mon, fri" in result
    assert store.get("r1").important


@pytest.mark.anyio
async def test_create_error_is_prefixed(tools):
    result = await call(tools, "reminder_create", text="old", at="2020-01-01 09:00")
    assert result.startswith("Error:")


@pytest.mark.anyio
async def test_create_rejects_bad_arguments(tools):
    assert (await call(tools, "reminder_create")).startswith("Error:")
    assert (await call(tools, "reminder_create", text="x", in_minutes=True)).startswith("Error:")
    assert (await call(tools, "reminder_create", text="x", in_minutes="5")).startswith("Error:")
    assert (await call(tools, "reminder_create", text="x", at=5)).startswith("Error:")
    assert (await call(tools, "reminder_create", text="x", in_minutes=5, kind="x")).startswith(
        "Error:"
    )
    assert (
        await call(tools, "reminder_create", text="x", in_minutes=5, important="yes")
    ).startswith("Error:")


@pytest.mark.anyio
async def test_list_empty_and_filled(tools):
    assert await call(tools, "reminder_list") == "No reminders or timers."
    await call(tools, "reminder_create", text="a", in_minutes=5)
    await call(tools, "reminder_create", text="b", in_minutes=10)
    lines = (await call(tools, "reminder_list")).splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("r1:")


@pytest.mark.anyio
async def test_done_cancel_snooze_round_trip(tools, store):
    await call(tools, "reminder_create", text="a", in_minutes=5)
    await call(tools, "reminder_create", text="b", in_minutes=5)
    await call(tools, "reminder_create", text="c", repeat={"times": ["08:00"]})
    snoozed = await call(tools, "reminder_snooze", id="r1")
    assert "snoozed" in snoozed
    assert store.get("r1").status == "snoozed"
    assert "snoozed" in await call(tools, "reminder_snooze", id="r1", minutes=30)
    assert (await call(tools, "reminder_done", id="r1")).startswith("Done")
    assert store.get("r1") is None
    assert (await call(tools, "reminder_cancel", id="r2")).startswith("Cancelled")
    assert store.get("r2") is None
    repeating = await call(tools, "reminder_done", id="r3")
    assert "r3:" in repeating
    assert store.get("r3") is not None


@pytest.mark.anyio
async def test_add_time_moves_a_timer_later(tools, store):
    await call(tools, "reminder_create", text="tea", in_minutes=5, kind="timer")
    before = store.get("r1").due
    result = await call(tools, "reminder_add_time", id="r1", minutes=5)
    assert result.startswith("Added 5 min.")
    assert store.get("r1").due == before + timedelta(minutes=5)
    assert (await call(tools, "reminder_add_time", id="r1", minutes=0)).startswith("Error:")
    assert (await call(tools, "reminder_add_time", id="r1")).startswith("Error:")
    unknown = await call(tools, "reminder_add_time", id="r9", minutes=5)
    assert unknown.startswith("Error: No reminder r9.")
    assert "create a new reminder" in unknown


@pytest.mark.anyio
async def test_snooze_unknown_id_tells_model_to_create_new(tools):
    result = await call(tools, "reminder_snooze", id="r9")
    assert result.startswith("Error: No reminder r9.")
    assert "create a new reminder" in result
    assert "create a new reminder" in await call(tools, "reminder_done", id="r9")
    assert "create a new reminder" not in await call(tools, "reminder_cancel", id="r9")


@pytest.mark.anyio
async def test_snooze_rejects_bad_minutes(tools):
    await call(tools, "reminder_create", text="a", in_minutes=5)
    assert (await call(tools, "reminder_snooze", id="r1", minutes=True)).startswith("Error:")
    assert (await call(tools, "reminder_snooze", id="r1", minutes=0)).startswith("Error:")
    # Checked after rounding to whole minutes
    assert (await call(tools, "reminder_snooze", id="r1", minutes=0.4)).startswith("Error:")
    assert (await call(tools, "reminder_snooze", id="r1", minutes=math.nan)).startswith("Error:")
    assert (await call(tools, "reminder_snooze", id="r1", minutes=math.inf)).startswith("Error:")
    assert json.dumps(await call(tools, "reminder_snooze", id="r1", minutes=5))
    assert "snoozed" in await call(tools, "reminder_snooze", id="r1", minutes=0.6)
