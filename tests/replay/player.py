"""Run the real integration and Emporia library against a recording."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from time import sleep
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qsl

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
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


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _older_devices(devices: Any) -> Iterator[dict[str, Any]]:
    for device in devices or []:
        yield device
        yield from _older_devices(device.get("devices"))


@dataclass
class Poll:
    """One minute of a replay: what was asked and answered, and the result."""

    at: datetime
    served: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    states: dict[str, str] = field(default_factory=dict)
    restarted: bool = False
    # The older service's own number for a circuit -> its name in the new service.
    older_names: dict[str, str] = field(default_factory=dict)
    # What Emporia reported about plugs and chargers, in order; None is a failed request.
    # (kind, answer, when it was served, when it was recorded)
    reports: list[tuple[str, Any, datetime, float]] = field(default_factory=list)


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
        self._waiting = 0
        self._listening = False
        _ReplayStream.current = self

    async def listen(self) -> AsyncIterator[DeviceStatusDelta]:
        self._listening = True
        while (event := await self._queue.get()) is not None:
            yield DeviceStatusDelta.from_json_dictionary(
                event.get("type") or "DEVICE_STATUS", event.get("answer") or {}
            )
            self._waiting -= 1  # asked for the next one, so this one is handled

    async def handled(self) -> None:
        """Wait until the integration has dealt with every message so far."""
        # The test's clock stands still, so count short real pauses (10 s in all).
        for _ in range(2000):
            if not self._listening or self._waiting <= 0:
                return
            await asyncio.get_running_loop().run_in_executor(None, sleep, 0.005)
        raise AssertionError("a live message was never handled")

    async def close(self) -> None:
        self._listening = False
        self._queue.put_nowait(None)

    def deliver(self, event: dict[str, Any]) -> None:
        if event["kind"] == "message":
            self._waiting += 1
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
        self.failed_commands: list[str] = []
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
        usable = event.get("status") == 200 and isinstance(event.get("answer"), dict)
        if base.endswith("devices/status"):
            self._report("status", event["answer"] if usable else None, event)
        elif base == "devices/outlet" and usable:
            self._report("command", event["answer"], event)
        elif base.endswith("evse/control") and method.upper() == "GET" and usable:
            status = _dict(event["answer"].get("status")).get("charger_status")
            gid = self._gids.get(query.get("device_id"))
            self._report("details", {"gid": gid, "status": status}, event)
        if "slow" in event:
            self.freezer.tick(event["slow"])
        if "error" in event:
            kind = getattr(requests, event["error"], requests.ConnectionError)
            raise kind("recorded failure")
        response = requests.Response()
        response.status_code = event["status"]
        response.url = base
        body = event.get("answer")
        if "raw" in event:
            response._content = event["raw"].encode()
        elif body is None:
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
        between = [
            e
            for e in self.events
            if e["e"] == "stream" or (e["e"] == "request" and e["method"] != "GET")
        ]
        older_names = {
            f"{channel['deviceGid']}-{channel['channelNum']}": channel["channelId"]
            for event in self.events
            if event["e"] == "request" and event["api"] == "legacy"
            for device in _older_devices(_dict(event.get("answer")).get("devices"))
            for channel in device.get("channels") or []
            if channel.get("channelId")
        }
        self._gids = {
            device.get("device_id"): device.get("device_gid")
            for event in self.events
            if event["e"] == "request" and event["path"] == "customers/devices"
            for device in _dict(event.get("answer")).get("devices") or []
        }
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
            # A second try soon after a failed one belongs to the same poll.
            if not polls or at - polls[-1] >= step * 0.75:
                polls.append(at)
        now = polls[0]

        with ExitStack() as stack:
            stack.enter_context(patch.object(emporia, "async_login_vue", _login))
            stack.enter_context(patch.object(emporia, "PyEmVue", PyEmVue))
            # The player decides when to poll; Home Assistant's timers would add more.
            stack.enter_context(
                patch.object(DataUpdateCoordinator, "_schedule_refresh", lambda _self: None)
            )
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
                self._poll = Poll(datetime.fromtimestamp(at, UTC))
                for event in [e for e in between if now < e["at"] <= at]:
                    self.freezer.move_to(datetime.fromtimestamp(event["at"], UTC))
                    if event["e"] == "request":
                        await self._press(event)
                    elif _ReplayStream.current is not None:
                        if event["kind"] == "message":
                            self._report("stream", event.get("answer"), event)
                            self.answers.live_at = event["at"]
                        _ReplayStream.current.deliver(event)
                        await _ReplayStream.current.handled()
                    await self.hass.async_block_till_done()
                restart = any(now < moment <= at for moment in restarts)
                # A start that failed is tried again, as Home Assistant does.
                restart = restart or self.entry.state is not ConfigEntryState.LOADED
                now = at
                self.freezer.move_to(datetime.fromtimestamp(now, UTC))
                self._poll.restarted = restart
                self._poll.older_names = older_names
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

    def _report(self, kind: str, data: Any, event: dict[str, Any]) -> None:
        self._poll.reports.append((kind, data, datetime.now(UTC), event.get("at", 0)))

    async def _press(self, event: dict[str, Any]) -> None:
        """Use the control in Home Assistant that sent this recorded command."""
        body = event.get("body") or {}
        gid = body.get("deviceGid") or self._gids.get(body.get("device_id"))
        domain, data = "switch", {}
        if event["path"] == "devices/outlet":
            name, turn_on = f"switch.emporia_vue.{gid}", body["outletOn"]
        elif event["path"] == "customers/evse/control":
            name, turn_on = f"charger.emporia_vue.{gid}", body["command"] == "TURN_ON"
        elif event["path"] == "devices/evses/settings":
            setting = body["settings"][0]
            gid = self._gids.get(setting["device_id"])
            domain, name = "number", f"emporia_vue.charger_current_{gid}"
            data, turn_on = {"value": setting["charge_rate_amps"]}, None
        elif event["path"] == "customers/energy-monitor/excess-generation":
            load = body["loads"][-1]  # the integration puts the changed one last
            name, turn_on = f"emporia_vue.excess_solar_{gid}_{load['load_gid']}", load["enabled"]
        else:
            return
        entity = er.async_get(self.hass).async_get_entity_id(domain, DOMAIN, name)
        assert entity is not None, f"no {domain} for a recorded command: {name}"
        service = {None: "set_value", True: "turn_on", False: "turn_off"}[turn_on]
        try:
            await self.hass.services.async_call(
                domain, service, {"entity_id": entity, **data}, blocking=True
            )
        except Exception as err:  # noqa: BLE001 - a failed command is a result, too
            self.failed_commands.append(f"{event['t'][:19]} {service} {name}: {err!r}")

    async def _refresh(self) -> None:
        data = self.hass.data[DOMAIN][self.entry.entry_id]
        for name in COORDINATORS:
            if data.get(name) is not None:
                await data[name].async_refresh()
        await self.hass.async_block_till_done()

    async def _restart(self) -> None:
        if self.entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_RETRY):
            assert await self.hass.config_entries.async_unload(self.entry.entry_id)
        await self.hass.async_block_till_done()
        emporia.LAST_MINUTE_DATA = {}
        emporia.LAST_DAY_DATA = {}
        emporia.LAST_MONTH_DATA = {}
        emporia.LAST_DAY_UPDATE = None
        emporia.LAST_MONTH_UPDATE = None
        await self.hass.config_entries.async_setup(self.entry.entry_id)
        # The player tries again at the next poll, not Home Assistant's timer.
        self.entry.async_cancel_retry_setup()
        await self.hass.async_block_till_done()

    def _finish_poll(self) -> None:
        registry = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(registry, self.entry.entry_id):
            state = self.hass.states.get(entity.entity_id)
            if state is not None:
                self._poll.states[entity.unique_id] = state.state
        self.polls.append(self._poll)
