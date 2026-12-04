from companion.memory import MemoryStore


def test_add_and_snapshot(tmp_path):
    m = MemoryStore(tmp_path, 1500, 2500)
    assert m.add("user", "Owner's  sister\nis Mai") == "Saved."
    assert m.snapshot().user == "- Owner's sister is Mai\n"


def test_snapshot_missing_files_are_empty(tmp_path):
    snapshot = MemoryStore(tmp_path, 1500, 2500).snapshot()
    assert snapshot.user == ""
    assert snapshot.memory == ""


def test_creates_directory_on_first_write(tmp_path):
    m = MemoryStore(tmp_path / "nested" / "memory", 1500, 2500)
    assert m.add("memory", "note") == "Saved."
    assert (tmp_path / "nested" / "memory" / "MEMORY.md").read_text() == "- note\n"


def test_add_empty_text_is_error(tmp_path):
    m = MemoryStore(tmp_path, 1500, 2500)
    assert m.add("user", " \n ") == "Error: text is empty"
    assert m.snapshot().user == ""


def test_replace_requires_unique_match(tmp_path):
    m = MemoryStore(tmp_path, 1500, 2500)
    m.add("memory", "likes green tea")
    m.add("memory", "likes black tea")
    assert "matches 2 entries" in m.replace("memory", "tea", "x")
    assert m.replace("memory", "green", "likes oolong tea") == "Replaced."
    assert "oolong" in m.snapshot().memory


def test_replace_no_match_and_case_sensitive(tmp_path):
    m = MemoryStore(tmp_path, 1500, 2500)
    m.add("memory", "likes Tea")
    assert m.replace("memory", "tea", "x") == "Error: no entry contains 'tea'"


def test_replace_collapses_whitespace_and_rejects_empty(tmp_path):
    m = MemoryStore(tmp_path, 1500, 2500)
    m.add("memory", "likes tea")
    assert m.replace("memory", "tea", "likes\n  coffee") == "Replaced."
    assert m.snapshot().memory == "- likes coffee\n"
    assert m.replace("memory", "coffee", "  ") == "Error: text is empty"
    assert m.snapshot().memory == "- likes coffee\n"


def test_replace_keeps_order(tmp_path):
    m = MemoryStore(tmp_path, 1500, 2500)
    for text in ("one", "two", "three"):
        m.add("memory", text)
    m.replace("memory", "two", "2")
    assert m.snapshot().memory == "- one\n- 2\n- three\n"


def test_remove_requires_unique_match(tmp_path):
    m = MemoryStore(tmp_path, 1500, 2500)
    m.add("memory", "a1")
    m.add("memory", "a2")
    assert m.remove("memory", "a") == "Error: 'a' matches 2 entries, be more specific"
    assert m.remove("memory", "a1") == "Removed."
    assert m.snapshot().memory == "- a2\n"


def test_cap_blocks_and_leaves_file(tmp_path):
    m = MemoryStore(tmp_path, user_max_chars=30, memory_max_chars=2500)
    m.add("user", "a" * 20)
    before = m.snapshot().user
    result = m.add("user", "b" * 20)
    assert result == "Error: user would be 46 chars, cap is 30. Merge or remove entries first."
    assert m.snapshot().user == before


def test_hand_written_lines_preserved(tmp_path):
    (tmp_path / "USER.md").write_text("# About me\n- likes cats\n")
    m = MemoryStore(tmp_path, 1500, 2500)
    m.remove("user", "cats")
    assert m.snapshot().user == "# About me\n"


def test_add_after_file_without_trailing_newline(tmp_path):
    (tmp_path / "USER.md").write_text("# About me\n- likes cats")
    m = MemoryStore(tmp_path, 1500, 2500)
    m.add("user", "likes dogs")
    assert m.snapshot().user == "# About me\n- likes cats\n- likes dogs\n"


def test_non_entry_lines_never_match(tmp_path):
    (tmp_path / "USER.md").write_text("note about cats\n- likes dogs\n")
    m = MemoryStore(tmp_path, 1500, 2500)
    assert m.remove("user", "cats") == "Error: no entry contains 'cats'"


def over_cap_store(tmp_path):
    roomy = MemoryStore(tmp_path, user_max_chars=100, memory_max_chars=100)
    for letter in "abc":
        assert roomy.add("user", letter * 30).startswith("Saved.")
    assert len(roomy.snapshot().user) == 99
    return MemoryStore(tmp_path, user_max_chars=60, memory_max_chars=60)


def test_remove_works_when_file_is_over_a_lowered_cap(tmp_path):
    m = over_cap_store(tmp_path)
    assert m.remove("user", "b") == "Removed."
    assert m.snapshot().user == f"- {'a' * 30}\n- {'c' * 30}\n"


def test_shrinking_replace_works_when_file_is_over_a_lowered_cap(tmp_path):
    m = over_cap_store(tmp_path)
    assert m.replace("user", "b", "short").startswith(
        "Replaced. USER.md is now 123% full (74 of 60 characters)."
    )
    assert m.snapshot().user == f"- {'a' * 30}\n- short\n- {'c' * 30}\n"


def test_growth_past_a_lowered_cap_is_rejected(tmp_path):
    m = over_cap_store(tmp_path)
    before = m.snapshot().user
    result = m.replace("user", "b", "b" * 31)
    assert result.startswith("Error: user would be 100 chars, cap is 60.")
    assert m.add("user", "x").startswith("Error: user would be 103 chars, cap is 60.")
    assert m.snapshot().user == before


def test_add_reports_fullness_at_ninety_percent(tmp_path):
    m = MemoryStore(tmp_path, 100, 100)
    assert m.add("user", "a" * 88) == (
        "Saved. USER.md is now 91% full (91 of 100 characters). "
        "Merge or drop entries before adding more."
    )


def test_add_below_ninety_percent_is_plain(tmp_path):
    m = MemoryStore(tmp_path, 100, 100)
    assert m.add("user", "a" * 86) == "Saved."


def test_replace_reports_fullness(tmp_path):
    m = MemoryStore(tmp_path, 100, 100)
    m.add("memory", "short")
    assert m.replace("memory", "short", "b" * 88) == (
        "Replaced. MEMORY.md is now 91% full (91 of 100 characters). "
        "Merge or drop entries before adding more."
    )


def test_remove_never_reports_fullness(tmp_path):
    m = MemoryStore(tmp_path, 100, 100)
    m.add("user", "a" * 60)
    m.add("user", "b" * 30)
    assert m.remove("user", "b") == "Removed."


def test_fullness_and_is_full(tmp_path):
    m = MemoryStore(tmp_path, 100, 100)
    assert m.fullness("memory") == (0, 100)
    assert m.is_full("memory") is False
    m.add("memory", "a" * 87)
    assert m.fullness("memory") == (90, 100)
    assert m.is_full("memory") is True
