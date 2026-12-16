"""Optional recording of everything exchanged with Emporia, for replay in tests.

Off by default. A recording is written to this Home Assistant only and is scrubbed
before anything reaches the disk: fields that are not known to be safe are saved
without their value. See docs/recorder.md.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
import gzip
import json
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import parse_qsl

from homeassistant.components import persistent_notification
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER: logging.Logger = logging.getLogger(__name__)

RECORDERS = f"{DOMAIN}_recorders"
FORMAT_VERSION = 1
FOLDER = "emporia_recordings"
MAX_DURATION = timedelta(days=2)
MAX_BYTES = 50 * 1024 * 1024
FLUSH_INTERVAL = timedelta(seconds=60)
MAX_STREAM_MESSAGE = 1024 * 1024

# Fields naming a device, account or place. The value is replaced by a stand-in.
ID_FIELDS = frozenset(
    """
    device_gid deviceGid device_gids deviceGids device_id deviceId device_ids deviceIds
    manufacturerDeviceId manufacturer_id parent_device_id parentDeviceId
    parent_device_gid parentDeviceGid primary_vue_device_id primaryVueDeviceId
    primaryVueGid load_gid loadGid site_gid siteGid customerGid vehicleGid
    utility_rate_gid utilityRateGid power_smart_monitor_device_id unavailable_monitors unavailableMonitors
    """.split()
)
NAME_FIELDS = frozenset(
    "name display_name displayName device_name deviceName offlineDeviceName "
    "offline_device_name".split()
)
# Objects and lists that are opened and scrubbed inside.
CONTAINER_FIELDS = frozenset(
    """
    devices channels data device_usages channel_usages nested_devices nestedDevices
    deviceListUsages channelUsages devices_connected devicesConnected evses evChargers
    outlets monitors loads locationProperties deviceConnected outlet evCharger status
    next_event nextEvent button_info buttonInfo charge_rate_controller
    chargeRateController sites solar_window solarWindow settings
    """.split()
)
NUMBER_FIELDS = frozenset(
    """
    usage percentage raw_usage rawUsage multiplier channelMultiplier channel_type_gid
    channelTypeGid billing_cycle_start_day billingCycleStartDay usage_cent_per_kw_hour
    usageCentPerKwHour buyback_rate_cents_per_kwh charging_rate chargingRate
    max_charging_rate maxChargingRate charging_rate_kw chargingRateKw
    charging_rate_amps chargingRateAmps offered_amps offeredAmps energy_delivered
    energyDelivered active_charging_minutes activeChargingMinutes cost additional_amps
    additionalAmps guaranteed_amps guaranteedAmps epochSecond epoch_second value
    charge_rate_amps chargeRateAmps
    """.split()
)
# Short codes such as "VUE003", "CHARGING" or "Mains_A".
CODE_FIELDS = frozenset(
    """
    scale energy_unit energyUnit energyunit unit apiMethod apimethod device_type
    deviceType model firmware category channel_classification channelClassification
    type event_type eventType charger_status chargerStatus status subtext_type
    subtextType behavior fault_code faultCode controller_type controllerType
    charging_rate_controller chargingRateController charging_rate_controller_warning
    chargingRateControllerWarning local_pcs_status charge_rate_controller_status
    charge_rate_controller_type combined_vue combinedVue supported_energy_managements
    energy_managements_configured active_energy_managements
    overridden_energy_managements command action
    """.split()
)
CHANNEL_FIELDS = frozenset(
    """
    channel_id channelId channel channelNum channel_num parent_channel_id
    parentChannelId parentChannelNum parent_channel_num mergedChannelId
    """.split()
)
TIME_FIELDS = frozenset(
    """
    instant start end offline_since offlineSince event_time eventTime plug_in plugIn
    next_scheduled_event connected_changed_time connectedChangedTime
    """.split()
)
DAYLIGHT_FIELDS = frozenset({"sunrise", "sunset"})
TIME_ZONE_FIELDS = frozenset({"time_zone", "timeZone", "timezone"})
# Text Emporia writes for people. Only the sentences the integration looks for are kept.
TEXT_FIELDS = frozenset(
    "text message faultText fault_text subtext_parameters subtextParameters".split()
)
KNOWN_TEXT = frozenset(
    {
        "ready",
        "off",
        "offline",
        "standby",
        "charging",
        "disconnected",
        "not connected",
        "ev is not accepting charge",
        "charging halted",
        "connected to ev",
        "self test",
        "please wait",
    }
)

_CODE = re.compile(r"[A-Za-z0-9_.\-]{1,48}")
_CHANNEL = re.compile(r"[A-Za-z0-9_,+]{1,32}")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+(Z|[+-]\d\d:?\d\d)?")
_CLOCK = re.compile(r"\d\d:\d\d(:\d\d(\.\d+)?)?")
_ZONE = re.compile(r"[A-Za-z_]+(/[A-Za-z_\-+0-9]+){0,2}")
_FIELD_NAME = re.compile(r"[A-Za-z][A-Za-z_]{0,47}")
_PATH_WORD = re.compile(r"[A-Za-z][A-Za-z\-]{0,40}|v\d")
_LIST_SEPARATOR = re.compile(r"[+, ]")


class Scrubber:
    """Replace everything that identifies a home, keeping what a replay needs.

    Only listed fields are kept. The same original always gets the same stand-in.
    """

    def __init__(self, stand_ins: dict[str, int] | None = None) -> None:
        """Start, or continue with the stand-ins of a recording in progress."""
        self.stand_ins: dict[str, int] = stand_ins if stand_ins is not None else {}
        self._lock = threading.Lock()

    def _number(self, kind: str, value: Any) -> int:
        key = f"{kind}:{str(value).strip().lower()}"
        with self._lock:
            return self.stand_ins.setdefault(key, len(self.stand_ins) + 1)

    def identifier(self, value: Any) -> Any:
        """Return the stand-in for a device, account or site identifier."""
        if value is None or isinstance(value, bool) or value == "":
            return value
        number = self._number("id", value)
        if isinstance(value, int):
            return 900000 + number
        if isinstance(value, str):
            return str(900000 + number) if value.isdigit() else f"ID{number:06d}"
        return None

    def scrub(self, value: Any) -> tuple[Any, list[str]]:
        """Return a safe copy and the names of the fields whose value was left out."""
        unknown: set[str] = set()
        return self._any(value, unknown), sorted(unknown)

    def _any(self, value: Any, unknown: set[str]) -> Any:
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                name = key if isinstance(key, str) else ""
                if not _FIELD_NAME.fullmatch(name):
                    unknown.add("(unusual field name)")
                    continue
                result[name] = self._field(name, item, unknown)
            return result
        if isinstance(value, list):
            return [self._any(item, unknown) for item in value]
        # A bare value outside any field says nothing about what it is.
        if value is not None:
            unknown.add("(bare value)")
        return None

    def _field(self, name: str, value: Any, unknown: set[str]) -> Any:
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, dict):
            if name in CONTAINER_FIELDS:
                return self._any(value, unknown)
            unknown.add(name)
            return None
        if isinstance(value, list):
            if name in CONTAINER_FIELDS:
                return self._any(value, unknown)
            return [
                None
                if isinstance(item, (dict, list))
                else self._field(name, item, unknown)
                for item in value
            ]
        kept = self._value(name, value)
        if kept is None:
            unknown.add(name)
        return kept

    def _value(self, name: str, value: Any) -> Any:
        """Return the value to save for a single field, or None when it isn't safe."""
        if name in ID_FIELDS:
            if isinstance(value, str) and _LIST_SEPARATOR.search(value):
                return ",".join(
                    self.identifier(part) for part in _LIST_SEPARATOR.split(value)
                )
            return self.identifier(value)
        if name in NAME_FIELDS:
            return f"Name {self._number('name', value)}" if value else value
        if isinstance(value, (int, float)):
            numeric = NUMBER_FIELDS | TIME_FIELDS | CODE_FIELDS | CHANNEL_FIELDS
            return value if name in numeric else None
        if not isinstance(value, str):
            return None
        if name in TIME_FIELDS and _TIME.fullmatch(value):
            return value
        if name in CHANNEL_FIELDS and _CHANNEL.fullmatch(value):
            return value
        if name in CODE_FIELDS and (value == "" or _CODE.fullmatch(value)):
            return value
        if name in TIME_ZONE_FIELDS and _ZONE.fullmatch(value):
            return value
        if name in DAYLIGHT_FIELDS:
            # The real times would show where the home is.
            return _CLOCK.sub("06:00" if name == "sunrise" else "18:00", value, count=1)
        if name in TEXT_FIELDS:
            return value if value.strip().lower() in KNOWN_TEXT else "text"
        return None

    def address(self, path: str) -> tuple[str, dict[str, Any], list[str]]:
        """Return a scrubbed path and its query."""
        base, _, query = path.partition("?")
        parts = [
            part if _PATH_WORD.fullmatch(part) else str(self.identifier(part))
            for part in base.split("/")
            if part
        ]
        scrubbed, unknown = self.scrub(dict(parse_qsl(query.replace("+", "%2C"))))
        return "/".join(parts), scrubbed, unknown


class EmporiaRecorder:
    """Records one config entry's traffic while switched on."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialize a recorder that is off."""
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, f"{DOMAIN}.recorder.{entry_id}", private=True
        )
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._lines: list[str] = []
        self._scrubber = Scrubber()
        self._unsub: list[CALLBACK_TYPE] = []
        self._listeners: list[CALLBACK_TYPE] = []
        self._read_everything: Callable[[], None] | None = None
        self._failed: str | None = None
        self.active = False
        self.path: Path | None = None
        self.started: datetime | None = None
        self.ends: datetime | None = None
        self.size = 0

    # -- switching on and off ---------------------------------------------------

    async def async_resume(self) -> None:
        """Continue a recording that was running when Home Assistant stopped."""
        try:
            saved = await self._store.async_load()
            if not saved:
                return
            self.path = Path(saved["path"])
            self.started = datetime.fromisoformat(saved["started"])
            self.ends = datetime.fromisoformat(saved["ends"])
            self._scrubber = Scrubber(saved["stand_ins"])
            self.size = await self._hass.async_add_executor_job(self._file_size)
            self.active = True
            self._start_timers()
            self._add({"e": "start", "resumed": True})
            if datetime.now(UTC) >= self.ends:
                await self.async_stop("the time limit was reached")
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not resume the Emporia recording: %s", err)
            self.active = False

    async def async_start(self) -> None:
        """Start a new recording."""
        if self.active:
            return
        now = datetime.now(UTC)
        self._scrubber = Scrubber()
        self._lines = []
        self._failed = None
        self.started = now
        self.ends = now + MAX_DURATION
        self.size = 0
        folder = Path(self._hass.config.path(FOLDER))
        self.path = folder / f"emporia_{now:%Y%m%d_%H%M%S}.ndjson.gz"
        await self._hass.async_add_executor_job(self._prepare_folder, folder)
        await self._async_save()
        self.active = True
        self._add({"e": "start", "format": FORMAT_VERSION, "origin": "recorded"})
        self._start_timers()
        self._notify_listeners()
        if self._read_everything is not None:
            # A replay needs the device list and totals the integration read earlier.
            await self._hass.async_add_executor_job(self._read_everything)
        await self._async_flush()

    async def async_stop(self, reason: str | None = None) -> None:
        """Stop and say where the file is."""
        if not self.active:
            return
        self._add({"e": "stop", "reason": reason or "switched off"})
        self.active = False
        self._cancel_timers()
        with suppress(Exception):
            await self._hass.async_add_executor_job(self._write)
        # The stand-ins are needed only to continue after a restart.
        self._scrubber = Scrubber()
        with suppress(Exception):
            await self._store.async_remove()
        why = f" because {reason}" if reason else ""
        persistent_notification.async_create(
            self._hass,
            f"The recording stopped{why}. It is saved as `{self.path}` "
            f"({self.size / 1e6:.1f} MB).\n\nNames, serial numbers and location are "
            "replaced, but the readings still show when someone is home. Share the "
            "file only if you are comfortable with that.",
            title="Emporia recording",
            notification_id=f"{DOMAIN}_recording",
        )
        self._notify_listeners()

    # -- attaching to the Emporia library ---------------------------------------

    def attach(self, vue: Any) -> None:
        """Watch every request the library makes, below its own retries."""
        if self.active:
            self._add({"e": "setup"})
        seen: set[int] = set()
        for auth in (getattr(vue, "auth", None), getattr(vue, "auth_v1", None)):
            original = getattr(auth, "_do_request", None)
            if original is None or id(auth) in seen:
                continue
            seen.add(id(auth))
            # Both services use some of the same addresses.
            api = "v1" if getattr(auth, "as_bearer", False) is True else "legacy"
            auth._do_request = self._watched(original, api)  # noqa: SLF001

    def set_reader(self, read_everything: Callable[[], None]) -> None:
        """Set the function that reads what is otherwise read only at startup."""
        self._read_everything = read_everything

    def watch_session(self, session: Any) -> Any:
        """Return a session whose live stream is recorded as it is read."""
        return _WatchedSession(session, self)

    def _watched(self, original: Callable[..., Any], api: str) -> Callable[..., Any]:
        def _do_request(method: str, path: str, **kwargs: Any) -> Any:
            began = time.monotonic()
            sent = datetime.now(UTC)
            try:
                response = original(method, path, **kwargs)
            except Exception as err:
                self._record_request(sent, began, api, method, path, kwargs, error=err)
                raise
            self._record_request(sent, began, api, method, path, kwargs, response)
            return response

        return _do_request

    def _record_request(
        self,
        sent: datetime,
        began: float,
        api: str,
        method: str,
        path: str,
        kwargs: dict[str, Any],
        response: Any = None,
        error: Exception | None = None,
    ) -> None:
        if not self.active:
            return
        try:
            address, query, unknown = self._scrubber.address(path)
            more, left_out = self._scrubber.scrub(dict(kwargs.get("params") or {}))
            unknown += left_out
            event: dict[str, Any] = {
                "t": sent.isoformat(),
                "e": "request",
                "api": api,
                "method": method.upper(),
                "path": address,
                "query": {**query, **more},
                "seconds": round(time.monotonic() - began, 3),
            }
            if kwargs.get("json") is not None:
                event["body"], left_out = self._scrubber.scrub(kwargs["json"])
                unknown += left_out
            if error is not None:
                # Only the kind of error: its text can hold the address.
                event["error"] = type(error).__name__
            else:
                event["status"] = response.status_code
                event["answer"], left_out = self._answer(response)
                unknown += left_out
            if unknown:
                event["left_out"] = sorted(set(unknown))
            self._add(event)
        except Exception as err:  # noqa: BLE001
            self._fail(err)

    def _answer(self, response: Any) -> tuple[Any, list[str]]:
        if not response.content:
            return "", []
        try:
            parsed = response.json()
        except ValueError:
            return None, ["(answer is not JSON)"]
        return self._scrubber.scrub(parsed)

    def record_stream(self, kind: str, event_type: str = "", payload: str = "") -> None:
        """Record a stream connection change or message."""
        if not self.active:
            return
        try:
            event: dict[str, Any] = {"e": "stream", "kind": kind}
            if event_type:
                event["type"] = event_type if _CODE.fullmatch(event_type) else "?"
            if payload:
                try:
                    event["answer"], unknown = self._scrubber.scrub(json.loads(payload))
                except ValueError:
                    event["answer"], unknown = None, ["(message is not JSON)"]
                if unknown:
                    event["left_out"] = unknown
            self._add(event)
        except Exception as err:  # noqa: BLE001
            self._fail(err)

    # -- writing ----------------------------------------------------------------

    def _add(self, event: dict[str, Any]) -> None:
        event = {"t": datetime.now(UTC).isoformat(), **event}
        line = json.dumps(event, separators=(",", ":"))
        with self._lock:
            self._lines.append(line)

    def _fail(self, err: Exception) -> None:
        """Give up on recording; the integration carries on."""
        if self._failed is None:
            self._failed = type(err).__name__
            _LOGGER.warning("Emporia recording stopped by an error: %s", self._failed)
            self._hass.loop.call_soon_threadsafe(
                lambda: self._hass.async_create_task(self._async_tick())
            )

    def _prepare_folder(self, folder: Path) -> None:
        folder.mkdir(exist_ok=True)
        # Keeps recordings out of a configuration folder that is tracked with git.
        (folder / ".gitignore").write_text("*\n", encoding="utf-8")

    def _file_size(self) -> int:
        return self.path.stat().st_size if self.path and self.path.exists() else 0

    def _write(self) -> None:
        with self._write_lock:
            with self._lock:
                lines, self._lines = self._lines, []
            if lines and self.path is not None:
                with gzip.open(self.path, "at", encoding="utf-8") as file:
                    file.write("\n".join(lines) + "\n")
            self.size = self._file_size()

    async def _async_save(self) -> None:
        assert self.path and self.started and self.ends
        await self._store.async_save(
            {
                "path": str(self.path),
                "started": self.started.isoformat(),
                "ends": self.ends.isoformat(),
                "stand_ins": dict(self._scrubber.stand_ins),
            }
        )

    async def _async_flush(self) -> None:
        try:
            await self._hass.async_add_executor_job(self._write)
            await self._async_save()
        except Exception as err:  # noqa: BLE001
            self._failed = self._failed or type(err).__name__
            _LOGGER.warning("Could not write the Emporia recording: %s", err)

    async def _async_tick(self, _now: datetime | None = None) -> None:
        if not self.active or self.ends is None:
            return
        await self._async_flush()
        if self._failed is not None:
            await self.async_stop(f"of an error ({self._failed})")
        elif datetime.now(UTC) >= self.ends:
            await self.async_stop("the time limit was reached")
        elif self.size >= MAX_BYTES:
            await self.async_stop("the size limit was reached")
        else:
            self._notify_listeners()

    def _start_timers(self) -> None:
        async def _stopping(_event: Any) -> None:
            await self._async_flush()

        self._unsub = [
            async_track_time_interval(
                self._hass, self._async_tick, FLUSH_INTERVAL, cancel_on_shutdown=True
            ),
            self._hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _stopping),
        ]

    def _cancel_timers(self) -> None:
        for unsub in self._unsub:
            unsub()
        self._unsub = []

    # -- for the switch ---------------------------------------------------------

    @callback
    def add_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call the listener when the recorder changes."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _notify_listeners(self) -> None:
        for listener in list(self._listeners):
            listener()


async def async_get_recorder(hass: HomeAssistant, entry_id: str) -> EmporiaRecorder:
    """Return the entry's recorder, which outlives reloads of the entry."""
    recorders: dict[str, EmporiaRecorder] = hass.data.setdefault(RECORDERS, {})
    if entry_id not in recorders:
        recorders[entry_id] = EmporiaRecorder(hass, entry_id)
        await recorders[entry_id].async_resume()
    return recorders[entry_id]


class _WatchedSession:
    """An aiohttp session that shows the recorder what the stream receives."""

    def __init__(self, session: Any, recorder: EmporiaRecorder) -> None:
        self._session = session
        self._recorder = recorder

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)

    def get(self, *args: Any, **kwargs: Any) -> _WatchedRequest:
        return _WatchedRequest(self._session.get(*args, **kwargs), self._recorder)


class _WatchedRequest:
    def __init__(self, request: Any, recorder: EmporiaRecorder) -> None:
        self._request = request
        self._recorder = recorder

    async def __aenter__(self) -> _WatchedResponse:
        try:
            response = await self._request.__aenter__()
        except Exception as err:
            self._recorder.record_stream("failed", type(err).__name__)
            raise
        self._recorder.record_stream("connect", str(response.status))
        return _WatchedResponse(response, self._recorder)

    async def __aexit__(self, *details: Any) -> Any:
        self._recorder.record_stream(
            "disconnect", details[0].__name__ if details[0] else ""
        )
        return await self._request.__aexit__(*details)


class _WatchedResponse:
    def __init__(self, response: Any, recorder: EmporiaRecorder) -> None:
        self._response = response
        self._recorder = recorder

    def __getattr__(self, name: str) -> Any:
        return getattr(self._response, name)

    @property
    def content(self) -> AsyncIterator[bytes]:
        return self._read()

    async def _read(self) -> AsyncIterator[bytes]:
        buffer = b""
        event_type = ""
        data: list[str] = []
        async for chunk in self._response.content:
            buffer += chunk
            while b"\n" in buffer:
                raw, buffer = buffer.split(b"\n", 1)
                line = raw.decode("utf-8", errors="replace").rstrip("\r")
                if line.startswith("event:"):
                    event_type = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
                elif not line and (data or event_type):
                    self._recorder.record_stream("message", event_type, "\n".join(data))
                    event_type, data = "", []
            if len(buffer) > MAX_STREAM_MESSAGE:
                buffer = b""
            yield chunk
