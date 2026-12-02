from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from companion.quiet import Held, QuietStore
from companion.quiet_tools import quiet_tools

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
# 16:00 local
NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


def now() -> datetime:
    return NOW


@pytest.fixture
def store(tmp_path):
    return QuietStore(tmp_path / "quiet.json", TZ, now)


@pytest.fixture
def tools(store):
    return {spec.name: spec for spec in quiet_tools(store, TZ, now)}


async def call(tools, name, **arguments):
    return await tools[name].handler(arguments)


def test_tools_are_builtin(tools):
    assert set(tools) == {"quiet_on", "quiet_off", "quiet_status"}
    assert {spec.source for spec in tools.values()} == {"builtin"}


@pytest.mark.anyio
async def test_quiet_on_minutes(tools, store):
    assert await call(tools, "quiet_on", minutes=60) == "Quiet mode on until 17:00."
    assert store.state().until == datetime(2026, 12, 2, 17, 0, tzinfo=TZ)


@pytest.mark.anyio
async def test_quiet_on_without_end(tools, store):
    assert await call(tools, "quiet_on") == "Quiet mode on until the owner turns it off."
    state = store.state()
    assert state.on is True
    assert state.until is None


@pytest.mark.anyio
async def test_quiet_on_until_time_rolls_to_tomorrow(tools, store):
    assert await call(tools, "quiet_on", until="15:00") == "Quiet mode on until 15:00 tomorrow."
    assert store.state().until == datetime(2026, 12, 3, 15, 0, tzinfo=TZ)


@pytest.mark.anyio
async def test_quiet_on_until_time_today(tools, store):
    assert await call(tools, "quiet_on", until="17:30") == "Quiet mode on until 17:30."
    assert store.state().until == datetime(2026, 12, 2, 17, 30, tzinfo=TZ)


@pytest.mark.anyio
async def test_quiet_on_until_date_time(tools, store):
    await call(tools, "quiet_on", until="2026-12-04 09:00")
    assert store.state().until == datetime(2026, 12, 4, 9, 0, tzinfo=TZ)


@pytest.mark.anyio
async def test_quiet_on_until_in_the_past_is_error(tools, store):
    result = await call(tools, "quiet_on", until="2026-12-01 09:00")
    assert result.startswith("Error:")
    assert store.state().on is False


@pytest.mark.anyio
async def test_quiet_on_both_is_error(tools, store):
    result = await call(tools, "quiet_on", minutes=30, until="17:00")
    assert result.startswith("Error:")
    assert store.state().on is False


@pytest.mark.anyio
@pytest.mark.parametrize("minutes", [0, 1441, "ten", True])
async def test_quiet_on_minutes_out_of_range(tools, store, minutes):
    assert (await call(tools, "quiet_on", minutes=minutes)).startswith("Error:")
    assert store.state().on is False


@pytest.mark.anyio
async def test_quiet_on_bad_until_is_error(tools):
    assert (await call(tools, "quiet_on", until="soon")).startswith("Error:")


@pytest.mark.anyio
async def test_quiet_off_returns_held(tools, store):
    store.turn_on(None)
    store.hold("reminder", "call mom")
    result = await call(tools, "quiet_off")
    assert result.startswith("Quiet mode off. These went to the owner's phone")
    assert '- reminder: "call mom"' in result
    assert store.state().on is False
    assert store.state().held == ()


@pytest.mark.anyio
async def test_quiet_off_without_held(tools, store):
    store.turn_on(None)
    assert await call(tools, "quiet_off") == "Quiet mode off."


@pytest.mark.anyio
async def test_quiet_off_when_off(tools, store):
    assert await call(tools, "quiet_off") == "Quiet mode was not on."


@pytest.mark.anyio
async def test_quiet_status(tools, store):
    assert await call(tools, "quiet_status") == "Quiet mode is off."
    store.turn_on(None)
    assert await call(tools, "quiet_status") == "Quiet mode is on until the owner turns it off."
    store.turn_on(datetime(2026, 12, 2, 17, 0, tzinfo=TZ))
    assert await call(tools, "quiet_status") == "Quiet mode is on until 17:00."


def test_held_kept_by_quiet_on(store):
    store.turn_on(None)
    store.hold("ring", "pasta")
    store.turn_on(None)
    assert store.state().held == (Held("ring", "pasta"),)
