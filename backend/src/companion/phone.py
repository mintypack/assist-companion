import logging
from typing import Any, Literal, Protocol

from companion.ha_client import HaClient, HaError

log = logging.getLogger(__name__)

PhoneKind = Literal["important", "timer", "reminder"]


class PhoneError(Exception):
    pass


class PhoneSender(Protocol):
    async def send(self, title: str, text: str, high: bool) -> None: ...


def notify_data(title: str, text: str, high: bool) -> dict[str, Any]:
    """Build the notify service payload, with ring-through fields when high."""
    payload: dict[str, Any] = {"title": title, "message": text}
    if high:
        payload["data"] = {
            "ttl": 0,
            "priority": "high",
            "channel": "alarm_stream",
            "push": {"sound": {"name": "default", "critical": 1, "volume": 1.0}},
        }
    return payload


class HaPhone:
    def __init__(self, client: HaClient, service: str) -> None:
        self._client = client
        self._name = service.removeprefix("notify.")

    async def send(self, title: str, text: str, high: bool) -> None:
        try:
            await self._client.call_service(
                "notify", self._name, None, notify_data(title, text, high)
            )
        except HaError as exc:
            raise PhoneError(str(exc)) from exc


class PhonePolicy:
    def __init__(self, sender: PhoneSender | None, high: frozenset[PhoneKind]) -> None:
        self._sender = sender
        self._high = high

    async def notify(self, kind: PhoneKind, title: str, text: str) -> bool:
        """Send a phone notification; return False when it was not sent."""
        if self._sender is None:
            return False
        try:
            await self._sender.send(title, text, kind in self._high)
        except PhoneError as exc:
            log.warning("phone notification failed (%s): %s", kind, exc)
            return False
        except Exception:
            log.exception("unexpected phone notification error (%s)", kind)
            return False
        return True
