import asyncio
import secrets
from collections.abc import Callable
from typing import Any

from companion.registry import ToolSpec
from companion.voice import Client

LOOK_TOOL = "look"
PHOTO_PLACEHOLDER = "[Photos from the look tool were here; removed after the turn]"
# The start of the note that replaces photos the model provider refused
PHOTOS_NOT_SENT = "[The photos could not be sent"
NO_CAMERA = "There is no camera on this device."
NO_ANSWER = "The camera did not answer."
ALREADY_LOOKING = "Already looking."
LOOK_DESCRIPTION = (
    "Take a photo with the tablet's front and back cameras after a 3 second countdown, "
    "to see something the owner shows you. Use it only when the owner asks you to look at "
    "something."
)


def photo_message_text(cameras: list[str]) -> str:
    return f"[Photos from the look tool: {', '.join(cameras)}]"


def is_photo_message(message: dict[str, Any]) -> bool:
    content = message.get("content")
    if message.get("role") != "user" or not isinstance(content, list):
        return False
    return any(isinstance(part, dict) and part.get("type") == "image_url" for part in content)


def is_look_note(message: dict[str, Any]) -> bool:
    """Whether message is the text note that took the place of a photo message."""
    content = message.get("content")
    if message.get("role") != "user" or not isinstance(content, str):
        return False
    return content == PHOTO_PLACEHOLDER or content.startswith(PHOTOS_NOT_SENT)


def new_look_id() -> str:
    return secrets.token_hex(4)


class LookBroker:
    """Asks the device for photos and hands the result to the tool and the agent loop."""

    def __init__(
        self,
        timeout_s: float = 15,
        countdown_s: int = 3,
        new_id: Callable[[], str] = new_look_id,
    ) -> None:
        self.timeout_s = timeout_s
        self.countdown_s = countdown_s
        self.new_id = new_id
        self.device: Client | None = None
        self.pending_id: str | None = None
        self.pending_client: Client | None = None
        self.future: asyncio.Future[dict[str, Any] | None] | None = None
        self.photos: dict[str, Any] | None = None

    async def take(self) -> str:
        device = self.device
        if device is None or not device.app or not device.camera:
            return NO_CAMERA
        if self.future is not None:
            return ALREADY_LOOKING
        look_id = self.new_id()
        future: asyncio.Future[dict[str, Any] | None] = asyncio.get_running_loop().create_future()
        self.pending_id = look_id
        self.pending_client = device
        self.future = future
        message: dict[str, Any] | None = None
        timed_out = False
        try:
            await device.send({"type": "look", "id": look_id, "countdown_s": self.countdown_s})
            async with asyncio.timeout(self.timeout_s):
                message = await future
        except TimeoutError:
            timed_out = True
        except ConnectionError:
            return NO_ANSWER
        finally:
            self.pending_id = None
            self.pending_client = None
            self.future = None
        if timed_out:
            # The device stops its countdown and turns the camera off
            try:
                await device.send({"type": "look_cancel", "id": look_id})
            except ConnectionError:
                pass
            return NO_ANSWER
        if message is None:
            return NO_ANSWER
        return self.describe(message)

    def describe(self, message: dict[str, Any]) -> str:
        photos: dict[str, str] = {}
        for entry in message["photos"]:
            photos.setdefault(entry["camera"], entry["jpeg"])
        if not photos:
            errors = "; ".join(f"{e['camera']}: {e['message']}" for e in message.get("errors", []))
            return f"The camera failed: {errors}"
        cameras = list(photos)
        parts: list[dict[str, Any]] = [{"type": "text", "text": photo_message_text(cameras)}]
        for jpeg in photos.values():
            url = f"data:image/jpeg;base64,{jpeg}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        self.photos = {"role": "user", "content": parts}
        count = len(cameras)
        noun, pronoun = ("photo", "it") if count == 1 else ("photos", "they")
        verb = "follows" if count == 1 else "follow"
        return f"Took {count} {noun}: {' and '.join(cameras)}; {pronoun} {verb}."

    def resolve(self, client: Client, message: dict[str, Any]) -> None:
        future = self.future
        if future is None or future.done():
            return
        if client is not self.pending_client or message.get("id") != self.pending_id:
            return
        future.set_result(message)

    async def cancel(self) -> None:
        future = self.future
        client = self.pending_client
        if future is None or future.done() or client is None:
            return
        look_id = self.pending_id
        future.set_result(None)
        try:
            await client.send({"type": "look_cancel", "id": look_id})
        except ConnectionError:
            pass

    def take_photo_message(self) -> dict[str, Any] | None:
        message = self.photos
        self.photos = None
        return message


def look_tool(broker: LookBroker) -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> str:
        return await broker.take()

    return ToolSpec(
        name=LOOK_TOOL,
        description=LOOK_DESCRIPTION,
        parameters={"type": "object", "properties": {}},
        handler=handler,
        source="builtin",
    )
