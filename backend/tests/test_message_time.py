from datetime import datetime
from zoneinfo import ZoneInfo

from companion.message_time import is_stamped, stamp, strip_stamp
from companion.scheduler import is_reminder_note
from companion.session_manager import only_reminder_notes

EVENING = datetime(2026, 12, 2, 19, 15, tzinfo=ZoneInfo("America/New_York"))


def test_stamp_format() -> None:
    assert stamp("hi", EVENING) == "Sent Wed 2026-12-02 19:15\nhi"


def test_strip_stamp_round_trip() -> None:
    assert is_stamped(stamp("hi", EVENING))
    assert strip_stamp(stamp("hi", EVENING)) == "hi"
    assert strip_stamp("hi") == "hi"


def test_owner_text_starting_with_sent_is_not_a_stamp() -> None:
    assert is_stamped("Sent it yesterday") is False
    assert strip_stamp("Sent it yesterday") == "Sent it yesterday"


def test_stamped_reminder_note_is_a_note() -> None:
    assert is_reminder_note(stamp('[Reminder due, id r1] "tea"', EVENING)) is True
    assert is_reminder_note(stamp("hello", EVENING)) is False


def test_only_reminder_notes_with_stamps() -> None:
    note = stamp('[Timer done, id t1] "stove"', EVENING)
    assert only_reminder_notes([{"role": "user", "content": note}]) is True
