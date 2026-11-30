"""Library for Miele API."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable, Coroutine
from enum import StrEnum
import json
from json.decoder import JSONDecodeError
import logging
import random
from typing import Any

from aiohttp import (
    ClientConnectionError,
    ClientPayloadError,
    ClientResponse,
    ClientResponseError,
    ClientSession,
    ClientTimeout,
)
from aiohttp.http_exceptions import TransferEncodingError

from .const import AIO_TIMEOUT, VERSION

CONTENT_TYPE = "application/json"
USER_AGENT_BASE = f"Pymiele/{VERSION}"

INITIAL_BACKOFF = 5  # Initial backoff time in seconds
MAX_BACKOFF = 300  # Maximum backoff time in seconds


_LOGGER = logging.getLogger(__name__)


class Logged(StrEnum):
    """Enum class for logging states."""

    PING = "ping"
    CLIENT_RESPONSE = "client_response"
    JSON_DECODE = "json_decode"
    STREAM_INTERRUPTED = "stream_interrupted"
    UNEXPECTED_EXCEPTION = "unexpected_exception"


class MieleAPI:
    """Class to communicate with the Miele API."""

    def __init__(self, auth: AbstractAuth) -> None:
        """Initialize the API and store the auth so we can make requests."""
        self.auth = auth

    async def get_devices(self, serial: str | None = None) -> dict:
        """Get one or all device(s)."""
        serial_str = "" if serial is None else f"/{serial}"
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "GET", f"/devices{serial_str}", headers={"Accept": "application/json"}
            )
            res.raise_for_status()
        return await res.json()

    async def get_actions(self, serial: str) -> dict:
        """Get actions for a device."""
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "GET",
                f"/devices/{serial}/actions",
                headers={"Accept": "application/json"},
            )
            res.raise_for_status()
        return await res.json()

    async def get_programs(self, serial: str) -> dict:
        """Get programs for a device."""
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "GET",
                f"/devices/{serial}/programs",
                headers={"Accept": "application/json"},
            )
            res.raise_for_status()
        return await res.json()

    async def get_rooms(self, serial: str) -> dict:
        """Get rooms for a device."""
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "GET",
                f"/devices/{serial}/rooms",
                headers={"Accept": "application/json"},
            )
            res.raise_for_status()
        return await res.json()

    async def get_filling_levels(self, serial: str | None = None) -> dict:
        """Get consumables filling levels for all devices or for a specific device."""
        serial_str = "" if serial is None else f"/{serial}"
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "GET",
                f"/devices{serial_str}/fillingLevels",
                headers={"Accept": "application/json"},
            )
            res.raise_for_status()
        return await res.json()

    async def get_failure_details(self, serial: str) -> dict:
        """Get failure details for a device."""
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "GET",
                f"/devices/{serial}/failureDetails",
                headers={"Accept": "application/json"},
            )
            res.raise_for_status()
        return await res.json()

    async def get_camera(self, serial: str) -> dict:
        """Get camera image for a device."""
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "GET",
                f"/devices/{serial}/camera",
                headers={"Accept": "application/json"},
            )
            res.raise_for_status()
        return await res.json()

    async def set_target_temperature(
        self, serial: str, temperature: float, zone: int = 1
    ) -> ClientResponse:
        """Set target temperature."""
        data = {"targetTemperature": [{"zone": zone, "value": round(temperature)}]}
        _LOGGER.debug("set_target_temperature serial: %s, data: %s", serial, data)
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "PUT",
                f"/devices/{serial}/actions",
                data=json.dumps(data),
                headers={
                    "Content-Type": CONTENT_TYPE,
                    "Accept": "application/json",
                },
            )
            _LOGGER.debug("set_target_temperature res: %s", res.status)
            res.raise_for_status()
        return res

    async def send_action(
        self, serial: str, data: dict[str, str | int | bool]
    ) -> ClientResponse:
        """Send action command."""

        _LOGGER.debug("send_action serial: %s, data: %s", serial, data)
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "PUT",
                f"/devices/{serial}/actions",
                data=json.dumps(data),
                headers={
                    "Content-Type": CONTENT_TYPE,
                    "Accept": "application/json",
                },
            )
            _LOGGER.debug("send_action res: %s", res.status)
            res.raise_for_status()
        return res

    async def set_program(
        self, serial: str, data: dict[str, int | list[int]]
    ) -> ClientResponse:
        """Send start program command."""

        _LOGGER.debug("set_program serial: %s, data: %s", serial, data)
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "PUT",
                f"/devices/{serial}/programs",
                data=json.dumps(data),
                headers={
                    "Content-Type": CONTENT_TYPE,
                    "Accept": "application/json",
                },
            )
            _LOGGER.debug("set_program res: %s", res.status)
            res.raise_for_status()
        return res

    async def set_room(
        self, serial: str, data: dict[str, int | list[int]]
    ) -> ClientResponse:
        """Send start in room command."""

        _LOGGER.debug("set_room serial: %s, data: %s", serial, data)
        async with asyncio.timeout(AIO_TIMEOUT):
            res = await self.auth.request(
                "PUT",
                f"/devices/{serial}/rooms",
                data=json.dumps(data),
                headers={
                    "Content-Type": CONTENT_TYPE,
                    "Accept": "application/json",
                },
            )
            _LOGGER.debug("set_room res: %s", res.status)
            res.raise_for_status()
        return res

    async def listen_events(
        self,
        data_callback: Callable[[dict[str, Any]], Any] | None = None,
        actions_callback: Callable[[dict[str, Any]], Any] | None = None,
    ) -> Callable[[], Coroutine[Any, Any, None]]:
        """Listen to events, apply changes to object and call callback with event."""

        backoff = INITIAL_BACKOFF
        logged: list[Logged] = []
        while True:
            try:
                access_token = await self.auth.async_get_access_token()
                async with self.auth.websession.get(
                    f"{self.auth.host}/devices/all/events",
                    timeout=ClientTimeout(total=None, sock_connect=5, sock_read=None),
                    headers={
                        "Accept": "text/event-stream; char-set=utf-8",
                        "Authorization": f"Bearer {access_token}",
                    },
                ) as resp:
                    resp.raise_for_status()
                    while True:
                        # add 120s timeout for reading event data, ping is every 20s
                        # if ping is not received, then connection must be closed and re-initialized
                        try:
                            id_line = await asyncio.wait_for(
                                resp.content.readline(), timeout=120
                            )
                        except asyncio.exceptions.TimeoutError:
                            resp.close()
                            if Logged.PING not in logged:
                                _LOGGER.warning(
                                    "Ping timeout, closing connection and restarting"
                                )
                                logged.append(Logged.PING)
                            break
                        data_line = await resp.content.readline()
                        await resp.content.readline()  # Empty line
                        if resp.closed:
                            _LOGGER.warning("Connection was closed, restarting")
                            break
                        event_type = bytearray(id_line).decode().strip()
                        if event_type == "event: devices":
                            data = json.loads(data_line[6:])
                            if data_callback is not None:
                                asyncio.create_task(data_callback(data))  # noqa: RUF006
                        elif event_type == "event: actions":
                            data = json.loads(data_line[6:])
                            if actions_callback is not None:
                                asyncio.create_task(actions_callback(data))  # noqa: RUF006
                        elif event_type == "event: ping":
                            # _LOGGER.debug("Ping SSE")
                            pass
                        else:
                            _LOGGER.error("Unknown event type: %s", event_type)
                        backoff = INITIAL_BACKOFF
                        logged = []

            except ClientResponseError as ex:
                if Logged.CLIENT_RESPONSE not in logged:
                    _LOGGER.warning("SSE: %s - %s", ex.status, ex.message)
                    logged.append(Logged.CLIENT_RESPONSE)
            except JSONDecodeError as ex:
                if Logged.JSON_DECODE not in logged:
                    _LOGGER.error(
                        "JSON decode error: %s, Pos: %s, Doc: %s",
                        ex.msg,
                        ex.pos,
                        ex.doc,
                    )
                    logged.append(Logged.JSON_DECODE)
            except (
                TransferEncodingError,
                ClientConnectionError,
                ClientPayloadError,
            ) as ex:
                if Logged.STREAM_INTERRUPTED not in logged:
                    _LOGGER.debug("SSE stream interrupted: %s", ex)
                    logged.append(Logged.STREAM_INTERRUPTED)
            except Exception as ex:  # pylint: disable=broad-except
                if Logged.UNEXPECTED_EXCEPTION not in logged:
                    logged.append(Logged.UNEXPECTED_EXCEPTION)
                    _LOGGER.error("Listen event: %s", ex)

            delay = backoff + random.uniform(0, 2)
            _LOGGER.debug("Reconnecting SSE in %.0f s", delay)
            await asyncio.sleep(delay)
            backoff = min(backoff * 2, MAX_BACKOFF)


class MieleException(Exception):
    """Generic miele exception."""


class MieleAuthException(MieleException):
    """Authentication failure."""


class AbstractAuth(ABC):
    """Abstract class to make authenticated requests."""

    def __init__(self, websession: ClientSession, host: str) -> None:
        """Initialize the auth."""
        self.websession = websession
        self.host = host

    @abstractmethod
    async def async_get_access_token(self) -> str:
        """Return a valid access token."""

    async def request(self, method: str, url: str, **kwargs: Any) -> ClientResponse:
        """Make a request."""
        if headers := kwargs.pop("headers", {}):
            headers = dict(headers)

        agent_suffix = kwargs.pop("agent_suffix", None)
        user_agent = (
            USER_AGENT_BASE
            if agent_suffix is None
            else f"{USER_AGENT_BASE}; {agent_suffix}"
        )

        access_token = await self.async_get_access_token()
        headers["Authorization"] = f"Bearer {access_token}"
        headers["User-Agent"] = user_agent

        # _LOGGER.debug("Request headers: %s", headers)

        return await self.websession.request(
            method,
            f"{self.host}{url}",
            **kwargs,
            headers=headers,
        )
