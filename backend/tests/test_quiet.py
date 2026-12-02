from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from companion.quiet import Held, QuietState, QuietStore, describe_held, quiet_message

TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def local(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=TZ)


def clock():
    return local(2026, 12, 2, 14, 0).astimezone(UTC)


def store(tmp_path: Path) -> QuietStore:
    return QuietStore(tmp_path / "quiet.json", TZ, clock)


def test_missing_file_is_off(tmp_path: Path) -> None:
    assert store(tmp_path).state() == QuietState(False, None, ())


def test_turn_on_until_and_read_back(tmp_path: Path) -> None:
    until = local(2026, 12, 2, 15, 0)
    store(tmp_path).turn_on(until)
    state = store(tmp_path).state()
    assert state.on is True
    assert state.until == until


def test_turn_on_without_end(tmp_path: Path) -> None:
    quiet = store(tmp_path)
    quiet.turn_on(None)
    assert quiet.state() == QuietState(True, None, ())


def test_hold_only_while_on(tmp_path: Path) -> None:
    quiet = store(tmp_path)
    quiet.hold("reminder", "call mom")
    assert quiet.state().held == ()
    quiet.turn_on(None)
    quiet.hold("reminder", "call mom")
    assert quiet.state().held == (Held("reminder", "call mom"),)


def test_turn_off_keeps_held_and_take_clears(tmp_path: Path) -> None:
    quiet = store(tmp_path)
    quiet.turn_on(None)
    quiet.hold("ring", "pasta")
    assert quiet.turn_off().held == (Held("ring", "pasta"),)
    assert quiet.state().on is False
    assert quiet.take_held() == (Held("ring", "pasta"),)
    assert quiet.state().held == ()


def test_clear_held(tmp_path: Path) -> None:
    quiet = store(tmp_path)
    quiet.turn_on(None)
    quiet.hold("reminder", "call mom")
    quiet.clear_held()
    assert quiet.state() == QuietState(True, None, ())


def test_bad_file_reads_off(tmp_path: Path) -> None:
    (tmp_path / "quiet.json").write_text("{")
    quiet = store(tmp_path)
    assert quiet.state() == QuietState(False, None, ())
    quiet.turn_on(None)
    assert quiet.state().on is True


def test_bad_content_reads_off(tmp_path: Path) -> None:
    (tmp_path / "quiet.json").write_text('{"on": "yes", "until": 5}')
    assert store(tmp_path).state() == QuietState(False, None, ())


def test_listener_called_on_write(tmp_path: Path) -> None:
    quiet = store(tmp_path)
    calls: list[int] = []
    unsubscribe = quiet.add_listener(lambda: calls.append(1))
    quiet.turn_on(None)
    quiet.turn_off()
    unsubscribe()
    quiet.turn_on(None)
    assert calls == [1, 1]


def test_quiet_message(tmp_path: Path) -> None:
    on = QuietState(True, local(2026, 12, 2, 15, 0), ())
    assert quiet_message(on, TZ) == {
        "type": "quiet",
        "on": True,
        "until": "2026-12-02T15:00:00+07:00",
    }
    assert quiet_message(QuietState(False, None, ()), TZ) == {
        "type": "quiet",
        "on": False,
        "until": None,
    }


def test_describe_held() -> None:
    held = (Held("reminder", "call mom"), Held("ring", 'say "hi"'))
    assert describe_held(held) == (
        '- reminder: "call mom"\n- timer or alarm that rang out: "say \\"hi\\""'
    )


def test_far_future_until_reads_off(tmp_path: Path) -> None:
    (tmp_path / "quiet.json").write_text('{"on": true, "until": "9999-12-31T23:00:00-05:00"}')
    assert store(tmp_path).state() == QuietState(False, None, ())


def test_drop_held_removes_only_the_given_start(tmp_path: Path) -> None:
    quiet = store(tmp_path)
    quiet.turn_on(None)
    quiet.hold("reminder", "a")
    quiet.hold("reminder", "b")
    quiet.drop_held((Held("reminder", "a"),))
    assert quiet.state().held == (Held("reminder", "b"),)
    quiet.drop_held((Held("reminder", "x"),))
    assert quiet.state().held == (Held("reminder", "b"),)
