"""Run the real integration and Emporia library against a recording."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qsl

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pyemvue import PyEmVue
from pyemvue.auth import Auth
from pyemvue.stream import DeviceStatusDelta
from pytest_homeassistant_custom_component.common import MockConfigEntry
import requests

import custom_components.emporia_vue as emporia
from custom_components.emporia_vue.const import (
    DOMAIN,
    ENABLE_1D,
    ENABLE_1M,
    ENABLE_1MON,
)

from .recording import Answers, NoRecordedAnswer, request_key

COORDINATORS = (
    "coordinator_1min",
    "coordinator_1mon",
    "coordinator_day_sensor",
    "coordinator_device_status",
)


@dataclass
class Poll:
    """One minute of a replay: what was asked and answered, and the result."""

    at: datetime
    served: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    states: dict[str, str] = field(default_factory=dict)
    restarted: bool = False


class _ReplayAuth(Auth):
    """The library's own request handling, with a recording in place of the network."""

    def __init__(self, player: "Player", api: str) -> None:  # no login
        self._api = api
        self.as_bearer = api == "v1"
        self._player = player
        self.tokens = {"access_token": "replay", "id_token": "replay"}
        self.max_retry_attempts = 5
        self.initial_retry_delay = 0
        self.max_retry_delay = 0
        self.cognito = None
        self.token_updater = None

    def _decode_token(self, token: str, verify_exp: bool = False) -> dict[str, Any]:
        return {"exp": 4102444800}

    def refresh_tokens(self) -> dict[str, str]:
        return self.tokens

    def _do_request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        return self._player.answer(self._api, method, path, kwargs)


class _ReplayStream:
    """Gives the integration recorded stream messages through its own handler."""

    current: "_ReplayStream | None" = None

    def __init__(self, on_connect=None, on_disconnect=None, **_kwargs: Any) -> None:
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self._queue: asyncio.Queue = asyncio.Queue()
        _ReplayStream.current = self

    async def listen(self) -> AsyncIterator[DeviceStatusDelta]:
        while (event := await self._queue.get()) is not None:
            yield DeviceStatusDelta.from_json_dictionary(
                event.get("type") or "DEVICE_STATUS", event.get("answer") or {}
            )

    async def close(self) -> None:
        self._queue.put_nowait(None)

    def deliver(self, event: dict[str, Any]) -> None:
        if event["kind"] == "message":
            self._queue.put_nowait(event)
        elif event["kind"] == "connect" and self.on_connect:
            self.on_connect()
        elif event["kind"] in ("disconnect", "failed") and self.on_disconnect:
            self.on_disconnect()


class Player:
    """Plays events minute by minute and keeps every sensor's state."""

    def __init__(self, hass: HomeAssistant, freezer: Any, events: list[dict]) -> None:
        self.hass = hass
        self.freezer = freezer
        self.events = events
        self.answers = Answers(events)
        self.polls: list[Poll] = []
        self._poll = Poll(datetime.now(UTC))
        self.entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                "email": "user@example.com",
                "password": "pw",
                ENABLE_1M: True,
                ENABLE_1D: True,
                ENABLE_1MON: True,
            },
        )

    def answer(
        self, api: str, method: str, path: str, kwargs: dict[str, Any]
    ) -> requests.Response:
        base, _, text = path.partition("?")
        query = dict(parse_qsl(text.replace("+", "%2C"))) | dict(kwargs.get("params") or {})
        key = request_key(api, method, base, query, kwargs.get("json"))
        try:
            event = self.answers.find(key, datetime.now(UTC).timestamp())
        except NoRecordedAnswer as err:
            # Fails like a network would, and the run is reported as incomplete.
            raise requests.ConnectionError("no recorded answer") from err
        self._poll.served.append((key, event))
        if "error" in event:
            kind = getattr(requests, event["error"], requests.ConnectionError)
            raise kind("recorded failure")
        response = requests.Response()
        response.status_code = event["status"]
        response.url = base
        body = event.get("answer")
        if body is None:
            response._content = b"<not json>"
        else:
            response._content = b"" if body == "" else json.dumps(body).encode()
        return response

    async def run(self, step: int = 60, after_poll: Any = None) -> list[Poll]:
        """Play from the first recorded answer to the last."""

        async def _login(_loop, vue, _data) -> bool:
            vue.auth = _ReplayAuth(self, "legacy")
            vue.auth_v1 = _ReplayAuth(self, "v1")
            return True

        restarts = [e["at"] for e in self.events if e["e"] == "setup"]
        stream = [e for e in self.events if e["e"] == "stream"]
        times = [e["at"] for e in self.events if e["e"] == "request"]
        now, end = times[0], times[-1]
        # Keep step with the recording's own minute polls.
        minutes = [
            e["at"]
            for e in self.events
            if e["e"] == "request"
            and e["query"].get("scale") == "MINUTE"
            and e["query"].get("energy_unit") == "KILOWATT_HOURS"
        ]
        polls = []
        for at in minutes:
            if not polls or at - polls[-1] >= step / 2:
                polls.append(at)
        now = polls[0]

        with ExitStack() as stack:
            stack.enter_context(patch.object(emporia, "async_login_vue", _login))
            stack.enter_context(patch.object(emporia, "PyEmVue", PyEmVue))
            stack.enter_context(
                patch.object(emporia, "EmporiaStreamClient", _ReplayStream)
            )
            stack.enter_context(patch("time.sleep"))
            self.freezer.move_to(datetime.fromtimestamp(now, UTC))
            self.entry.add_to_hass(self.hass)
            self._poll = Poll(datetime.now(UTC), restarted=True)
            assert await self.hass.config_entries.async_setup(self.entry.entry_id)
            await self.hass.async_block_till_done()
            self._finish_poll()
            for at in polls[1:]:
                if at > end:
                    break
                due_stream = [e for e in stream if now < e["at"] <= at]
                for event in due_stream:
                    self.freezer.move_to(datetime.fromtimestamp(event["at"], UTC))
                    _ReplayStream.current.deliver(event)
                    await self.hass.async_block_till_done()
                restart = any(now < moment <= at for moment in restarts)
                now = at
                self.freezer.move_to(datetime.fromtimestamp(now, UTC))
                self._poll = Poll(datetime.now(UTC), restarted=restart)
                if restart:
                    await self._restart()
                else:
                    await self._refresh()
                self._finish_poll()
                if after_poll is not None:
                    await after_poll(self)
            await self.hass.config_entries.async_unload(self.entry.entry_id)
            await self.hass.async_block_till_done()
        return self.polls

    async def _refresh(self) -> None:
        data = self.hass.data[DOMAIN][self.entry.entry_id]
        for name in COORDINATORS:
            if data.get(name) is not None:
                await data[name].async_refresh()
        await self.hass.async_block_till_done()

    async def _restart(self) -> None:
        assert await self.hass.config_entries.async_unload(self.entry.entry_id)
        await self.hass.async_block_till_done()
        emporia.LAST_MINUTE_DATA = {}
        emporia.LAST_DAY_DATA = {}
        emporia.LAST_MONTH_DATA = {}
        emporia.LAST_DAY_UPDATE = None
        emporia.LAST_MONTH_UPDATE = None
        await self.hass.config_entries.async_setup(self.entry.entry_id)
        await self.hass.async_block_till_done()

    def _finish_poll(self) -> None:
        registry = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(registry, self.entry.entry_id):
            state = self.hass.states.get(entity.entity_id)
            if state is not None:
                self._poll.states[entity.unique_id] = state.state
        self.polls.append(self._poll)
