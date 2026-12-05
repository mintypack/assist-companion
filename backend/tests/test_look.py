import asyncio
from typing import Any

import pytest
from fakes import FakeClient

from companion.look import (
    CAMERA_DESCRIPTION,
    PHOTO_PLACEHOLDER,
    LookBroker,
    is_look_note,
    is_photo_message,
    look_tool,
)

NO_CAMERA = "There is no camera on this device."
NO_ANSWER = "The camera did not answer."


def make_broker(**kwargs: Any) -> tuple[LookBroker, FakeClient]:
    broker = LookBroker(new_id=lambda: "abc", **kwargs)
    client = FakeClient(app=True, camera=True)
    broker.device = client
    return broker, client


async def wait_for_sent(client: FakeClient) -> None:
    for _ in range(10):
        if client.messages:
            return
        await asyncio.sleep(0)
    raise AssertionError("look was not sent")


def photo(camera: str, jpeg: str) -> dict[str, str]:
    return {"camera": camera, "jpeg": jpeg}


@pytest.mark.anyio
async def test_take_sends_look_and_returns_photo() -> None:
    broker, client = make_broker()
    task = asyncio.create_task(broker.take("back"))
    await wait_for_sent(client)
    assert client.messages == [
        {"type": "look", "id": "abc", "countdown_s": 5, "camera": "back", "timeout_s": 30}
    ]
    broker.resolve(client, {"id": "abc", "photos": [photo("back", "BBB")]})
    assert await task == "Took a photo with the back camera; it follows."
    assert broker.take_photo_message() == {
        "role": "user",
        "content": [
            {"type": "text", "text": "[Photos from the look tool: back]"},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,BBB"}},
        ],
    }
    assert broker.take_photo_message() is None


@pytest.mark.anyio
async def test_result_names_the_camera_used() -> None:
    broker, client = make_broker()
    task = asyncio.create_task(broker.take("back"))
    await wait_for_sent(client)
    broker.resolve(client, {"id": "abc", "photos": [photo("front", "AAA")]})
    assert await task == (
        "The owner switched from the back camera to the front camera. "
        "Took a photo with the front camera; it follows."
    )


@pytest.mark.anyio
async def test_owner_cancelled() -> None:
    broker, client = make_broker()
    task = asyncio.create_task(broker.take())
    await wait_for_sent(client)
    errors = [{"camera": "front", "message": "cancelled by the owner"}]
    broker.resolve(client, {"id": "abc", "photos": [], "errors": errors})
    assert await task == "The owner cancelled the look."
    assert broker.take_photo_message() is None


def test_is_photo_message() -> None:
    assert not is_photo_message({"role": "user", "content": "hi"})
    assert not is_photo_message({"role": "assistant", "content": [{"type": "image_url"}]})
    assert not is_photo_message({"role": "user", "content": [{"type": "text", "text": "x"}]})
    assert "Photos" in PHOTO_PLACEHOLDER


def test_is_look_note() -> None:
    assert is_look_note({"role": "user", "content": PHOTO_PLACEHOLDER})
    refused = "[The photos could not be sent: 400 from the model provider]"
    assert is_look_note({"role": "user", "content": refused})
    assert not is_look_note({"role": "assistant", "content": PHOTO_PLACEHOLDER})
    assert not is_look_note({"role": "user", "content": "look at this"})
    assert not is_look_note({"role": "user", "content": [{"type": "text", "text": "x"}]})


@pytest.mark.anyio
async def test_no_camera_device() -> None:
    broker = LookBroker()
    assert await broker.take() == NO_CAMERA
    for client in (FakeClient(app=False, camera=True), FakeClient(app=True, camera=False)):
        broker.device = client
        assert await broker.take() == NO_CAMERA
        assert client.messages == []


@pytest.mark.anyio
async def test_timeout() -> None:
    broker, client = make_broker(timeout_s=0.05)
    assert await broker.take() == NO_ANSWER
    broker.resolve(client, {"id": "abc", "photos": [photo("front", "AAA")]})
    assert broker.take_photo_message() is None
    task = asyncio.create_task(broker.take())
    await asyncio.sleep(0.01)
    broker.resolve(client, {"id": "abc", "photos": [photo("front", "AAA")]})
    assert await task == "Took a photo with the front camera; it follows."


@pytest.mark.anyio
async def test_timeout_sends_look_cancel() -> None:
    broker, client = make_broker(timeout_s=0.05)
    assert await broker.take() == NO_ANSWER
    assert client.messages[-1] == {"type": "look_cancel", "id": "abc"}


@pytest.mark.anyio
async def test_timeout_ignores_failed_look_cancel() -> None:
    broker, client = make_broker(timeout_s=0.05)
    task = asyncio.create_task(broker.take())
    await wait_for_sent(client)
    client.fail = True
    assert await task == NO_ANSWER


class TimeoutClient(FakeClient):
    async def send(self, message: dict[str, Any]) -> None:
        if self.fail:
            raise TimeoutError("send timed out")
        await super().send(message)


@pytest.mark.anyio
async def test_cancel_survives_send_timeout() -> None:
    broker = LookBroker(new_id=lambda: "abc")
    client = TimeoutClient(app=True, camera=True)
    broker.device = client
    task = asyncio.create_task(broker.take())
    await wait_for_sent(client)
    client.fail = True
    await broker.cancel()
    assert await task == NO_ANSWER


@pytest.mark.anyio
async def test_take_timeout_survives_cancel_send_timeout() -> None:
    broker = LookBroker(timeout_s=0.05, new_id=lambda: "abc")
    client = TimeoutClient(app=True, camera=True)
    broker.device = client
    task = asyncio.create_task(broker.take())
    await wait_for_sent(client)
    client.fail = True
    assert await task == NO_ANSWER


@pytest.mark.anyio
async def test_foreign_or_unknown_result_ignored() -> None:
    broker, client = make_broker(timeout_s=0.1)
    task = asyncio.create_task(broker.take())
    await wait_for_sent(client)
    broker.resolve(FakeClient(app=True, camera=True), {"id": "abc", "photos": []})
    broker.resolve(client, {"id": "other", "photos": []})
    assert await task == NO_ANSWER


@pytest.mark.anyio
async def test_all_cameras_failed() -> None:
    broker, client = make_broker()
    task = asyncio.create_task(broker.take())
    await wait_for_sent(client)
    errors = [{"camera": "front", "message": "busy"}]
    broker.resolve(client, {"id": "abc", "photos": [], "errors": errors})
    assert await task == "The camera failed: front: busy"
    assert broker.take_photo_message() is None


@pytest.mark.anyio
async def test_already_looking() -> None:
    broker, client = make_broker()
    task = asyncio.create_task(broker.take())
    await wait_for_sent(client)
    assert await broker.take() == "Already looking."
    await broker.cancel()
    await task


@pytest.mark.anyio
async def test_cancel_sends_look_cancel() -> None:
    broker, client = make_broker()
    task = asyncio.create_task(broker.take())
    await wait_for_sent(client)
    await broker.cancel()
    assert client.messages[-1] == {"type": "look_cancel", "id": "abc"}
    assert await task == NO_ANSWER


@pytest.mark.anyio
async def test_cancel_when_idle_sends_nothing() -> None:
    broker, client = make_broker()
    await broker.cancel()
    assert client.messages == []


@pytest.mark.anyio
async def test_look_tool_runs_take() -> None:
    broker = LookBroker()
    tool = look_tool(broker)
    assert tool.name == "look"
    assert await tool.handler({}) == NO_CAMERA


def test_look_tool_description_names_countdown_and_switching() -> None:
    description = look_tool(LookBroker(countdown_s=7)).description
    assert "7 second countdown" in description
    assert "switch" in description
    assert "camera the owner chose" in description


def test_look_tool_schema() -> None:
    tool = look_tool(LookBroker())
    assert tool.parameters == {
        "type": "object",
        "properties": {
            "camera": {
                "type": "string",
                "enum": ["front", "back"],
                "description": CAMERA_DESCRIPTION,
            }
        },
    }


@pytest.mark.anyio
async def test_bad_camera_defaults_to_front() -> None:
    for arguments in ({"camera": "side"}, {}, {"camera": 3}):
        broker, client = make_broker()
        tool = look_tool(broker)
        task = asyncio.ensure_future(tool.handler(arguments))
        await wait_for_sent(client)
        assert client.messages[0]["camera"] == "front"
        await broker.cancel()
        await task
