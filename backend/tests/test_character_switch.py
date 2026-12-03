import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import VALID, wait_for, write_paths
from fakes import FakeClient, FakeLLM, Pause

from companion.character import load_character
from companion.character_switch import (
    SWITCH_TOOL,
    CharacterSwitch,
    is_takeover_note,
    takeover_note,
)
from companion.config import load_config, parse_config, write_config_character
from companion.llm import Completion, TextDelta, ToolCall
from companion.message_time import strip_stamp
from companion.paths import Paths
from companion.runtime import Runtime, RuntimeHolder
from companion.session_manager import only_reminder_notes

TOOL_DONE = {"type": "tool", "name": SWITCH_TOOL, "status": "done"}
IDLE = {"type": "state", "state": "idle"}


def add_pack(
    characters: Path, pack_id: str, name: str, wake_phrases: list[str] | None = None
) -> None:
    pack = characters / pack_id
    pack.mkdir(parents=True)
    spec: dict[str, Any] = {"name": name}
    if wake_phrases is None:
        wake_phrases = [f"hey {pack_id}"]
    if wake_phrases:
        spec["wake_phrases"] = wake_phrases
    (pack / "character.yaml").write_text(yaml.safe_dump(spec))
    (pack / "persona.md").write_text(f"You are {name}.")


def two_pack_paths(tmp_path: Path) -> Paths:
    paths = write_paths(tmp_path)
    add_pack(paths.characters, "hiyori", "Hiyori")
    return paths


def switch_for(paths: Paths) -> CharacterSwitch:
    config = load_config(paths.config)
    return CharacterSwitch(paths.characters, config, load_character(paths.characters, "default"))


def switch_call(character: str) -> list[Any]:
    arguments = json.dumps({"character": character})
    return [Completion("", [ToolCall("s1", SWITCH_TOOL, arguments)])]


def reply(text: str) -> list[Any]:
    return [TextDelta(text), Completion(text, [])]


def test_request_same_character(tmp_path):
    switch = switch_for(two_pack_paths(tmp_path))
    assert switch.request("default") == "Already Nova."
    assert switch.pending is None


def test_request_unknown_lists_installed(tmp_path):
    paths = two_pack_paths(tmp_path)
    switch = switch_for(paths)
    assert switch.request("aria") == (
        "Unknown character aria. Installed: default (Nova), hiyori (Hiyori)."
    )
    assert switch.request("../default") == (
        "Unknown character ../default. Installed: default (Nova), hiyori (Hiyori)."
    )
    assert switch.pending is None


def test_request_no_wake_phrases(tmp_path):
    paths = two_pack_paths(tmp_path)
    add_pack(paths.characters, "mute", "Mute", wake_phrases=[])
    switch = switch_for(paths)
    assert switch.request("mute") == "Set wake phrases for Mute in settings first."
    assert switch.pending is None


def test_request_uses_override_wake_phrases(tmp_path):
    paths = two_pack_paths(tmp_path)
    add_pack(paths.characters, "mute", "Mute", wake_phrases=[])
    config = parse_config(VALID + "characters:\n  mute:\n    wake_phrases: [hey mute]\n")
    switch = CharacterSwitch(paths.characters, config, load_character(paths.characters, "default"))
    assert switch.request("mute") == "Switching to Mute after this reply."


def test_request_broken_pack_errors(tmp_path):
    paths = two_pack_paths(tmp_path)
    (paths.characters / "hiyori" / "persona.md").unlink()
    switch = switch_for(paths)
    result = switch.request("hiyori")
    assert result.startswith("Error: ") and "persona.md" in result
    assert switch.pending is None


def test_request_sets_pending(tmp_path):
    switch = switch_for(two_pack_paths(tmp_path))
    assert switch.request("hiyori") == "Switching to Hiyori after this reply."
    assert switch.pending == "hiyori"
    switch.clear()
    assert switch.pending is None


def test_two_requests_last_wins(tmp_path):
    paths = two_pack_paths(tmp_path)
    add_pack(paths.characters, "aria", "Aria")
    switch = switch_for(paths)
    switch.request("hiyori")
    switch.request("aria")
    assert switch.pending == "aria"
    assert switch.request("default") == "Already Nova."
    assert switch.pending is None


def tool_names(rt: Runtime) -> set[str]:
    assert rt.sessions is not None
    return {spec.name for spec in rt.sessions.current().registry.loaded_specs()}


@pytest.mark.anyio
async def test_tool_not_registered_with_one_pack(tmp_path):
    holder = RuntimeHolder(write_paths(tmp_path), llm_factory=lambda c, s: FakeLLM([]))
    await holder.start()
    assert SWITCH_TOOL not in tool_names(holder.current)
    await holder.current.stop()


@pytest.mark.anyio
async def test_tool_registered_with_two_packs(tmp_path):
    holder = RuntimeHolder(two_pack_paths(tmp_path), llm_factory=lambda c, s: FakeLLM([]))
    await holder.start()
    assert SWITCH_TOOL in tool_names(holder.current)
    await holder.current.stop()


@pytest.mark.anyio
async def test_broken_second_pack_does_not_count(tmp_path):
    paths = two_pack_paths(tmp_path)
    (paths.characters / "hiyori" / "persona.md").unlink()
    holder = RuntimeHolder(paths, llm_factory=lambda c, s: FakeLLM([]))
    await holder.start()
    assert SWITCH_TOOL not in tool_names(holder.current)
    await holder.current.stop()


async def started_holder(paths: Paths, llm: FakeLLM) -> tuple[RuntimeHolder, list[Any]]:
    holder = RuntimeHolder(paths, llm_factory=lambda c, s: llm)
    await holder.start()
    client = FakeClient(stage=False)
    assert holder.current.turns is not None
    holder.current.turns.subscribe(client)
    return holder, client.messages


@pytest.mark.anyio
async def test_switch_applied_after_turn(tmp_path):
    paths = two_pack_paths(tmp_path)
    paths.config.write_text(VALID + "timezone: Europe/Berlin\n")
    llm = FakeLLM([switch_call("hiyori"), reply("Hiyori will take it from here.")])
    holder, msgs = await started_holder(paths, llm)
    first = holder.current
    assert first.sessions is not None
    session_id = first.sessions.current().id
    assert first.turns is not None
    await first.turns.submit("switch to hiyori")
    await wait_for(lambda: holder.current is not first)
    # The reply finished before the reload
    assert {"type": "reply_text", "delta": "Hiyori will take it from here."} in msgs
    assert msgs[-1] == IDLE
    config = load_config(paths.config)
    assert (config.character, config.timezone) == ("hiyori", "Europe/Berlin")
    rt = holder.current
    assert rt.error is None and rt.sessions is not None
    assert rt.sessions.character.id == "hiyori"
    session = rt.sessions.current()
    assert session.id == session_id
    last = session.history[-1]
    assert last["role"] == "user"
    assert strip_stamp(last["content"]) == takeover_note("Hiyori", "Nova")
    assert strip_stamp(rt.sessions.store.read(session_id)[-1]["content"]) == takeover_note(
        "Hiyori", "Nova"
    )
    await rt.stop()


@pytest.mark.anyio
async def test_cancelled_turn_drops_switch(tmp_path):
    paths = two_pack_paths(tmp_path)
    gate = asyncio.Event()
    llm = FakeLLM([switch_call("hiyori"), [Pause(gate)], reply("Still Nova.")])
    holder, msgs = await started_holder(paths, llm)
    first = holder.current
    assert first.turns is not None
    await first.turns.submit("switch to hiyori")
    await wait_for(lambda: TOOL_DONE in msgs)
    await first.turns.cancel()
    # A later turn does not apply the dropped switch either
    await first.turns.submit("never mind")
    await wait_for(lambda: {"type": "reply_text", "delta": "Still Nova."} in msgs)
    await wait_for(lambda: msgs[-1] == IDLE)
    await asyncio.sleep(0.05)
    assert holder.current is first
    assert load_config(paths.config).character == "default"
    await first.stop()


@pytest.mark.anyio
async def test_failed_switch_rolls_back(tmp_path):
    paths = two_pack_paths(tmp_path)
    gate = asyncio.Event()
    llm = FakeLLM([switch_call("hiyori"), [Pause(gate), *reply("Switching.")]])
    holder, msgs = await started_holder(paths, llm)
    first = holder.current
    assert first.turns is not None and first.sessions is not None
    session_id = first.sessions.current().id
    await first.turns.submit("switch to hiyori")
    await wait_for(lambda: TOOL_DONE in msgs)
    shutil.rmtree(paths.characters / "hiyori")
    gate.set()
    await wait_for(lambda: holder.current is not first)
    assert load_config(paths.config).character == "default"
    rt = holder.current
    assert rt.error is None and rt.sessions is not None
    assert rt.sessions.character.id == "default"
    session = rt.sessions.current()
    assert session.id == session_id
    assert not any(is_takeover_note(m.get("content")) for m in session.history)
    await rt.stop()


@pytest.mark.anyio
async def test_settings_save_during_switch_start_skips_note(tmp_path, monkeypatch):
    paths = two_pack_paths(tmp_path)
    llm = FakeLLM([switch_call("hiyori"), reply("Switching.")])
    holder, _ = await started_holder(paths, llm)
    first = holder.current
    assert first.turns is not None and first.sessions is not None
    session_id = first.sessions.current().id
    start_runtime = holder._start_runtime

    async def start_after_save(carry: Any = None) -> Runtime:
        # A settings save lands between the switch's config write and the new runtime start
        write_config_character(paths.config, "default")
        return await start_runtime(carry)

    monkeypatch.setattr(holder, "_start_runtime", start_after_save)
    await first.turns.submit("switch to hiyori")
    await wait_for(lambda: holder.current is not first)
    rt = holder.current
    assert rt.error is None and rt.sessions is not None
    assert rt.sessions.character.id == "default"
    session = rt.sessions.current()
    assert session.id == session_id
    assert not any(is_takeover_note(m.get("content")) for m in session.history)
    await rt.stop()


@pytest.mark.anyio
async def test_settings_save_during_playback_wait_drops_switch(tmp_path, monkeypatch):
    paths = two_pack_paths(tmp_path)
    llm = FakeLLM([switch_call("hiyori"), reply("Switching.")])
    holder, msgs = await started_holder(paths, llm)
    first = holder.current
    assert first.turns is not None
    # The announcing reply is still playing when the turn ends
    monkeypatch.setattr(first.turns, "playback_left", lambda: 0.2)
    await first.turns.submit("switch to hiyori")
    await wait_for(lambda: TOOL_DONE in msgs and msgs[-1] == IDLE)
    await holder.reload()
    saved = holder.current
    await asyncio.sleep(0.3)
    assert holder.current is saved
    assert load_config(paths.config).character == "default"
    await saved.stop()


@pytest.mark.anyio
async def test_takeover_note_is_not_an_owner_turn(tmp_path):
    holder = RuntimeHolder(two_pack_paths(tmp_path), llm_factory=lambda c, s: FakeLLM([]))
    await holder.start()
    assert holder.current.sessions is not None
    session = holder.current.sessions.current()
    note = takeover_note("Hiyori", "Nova")
    assert note == (
        "[Hiyori took over this conversation from Nova. "
        "Earlier assistant replies above this line were theirs.]"
    )
    session.add({"role": "user", "content": note})
    assert not session.has_user_turns()
    assert session.has_reminder_notes()
    assert only_reminder_notes(session.history)
    assert not is_takeover_note("[Hiyori took over the cooking.]")
    await holder.current.stop()
