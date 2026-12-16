"""A small invented house, so the replay tests need nobody's data."""

import copy
from datetime import UTC, datetime, timedelta
from typing import Any

GIDS = (900001, 900002)
CHARGER = 900003
PLUG = 900004


def _device(
    gid: int, channels: tuple[str, ...], model: str, kind: str = "MONITOR"
) -> dict[str, Any]:
    return {
        "device_gid": gid,
        "device_id": f"ID{gid}",
        "model": model,
        "device_type": kind,
        "category": "EVSE" if kind == "EV_CHARGER" else kind,
        "firmware": "1",
        "display_name": f"Name {gid}",
        "time_zone": "America/New_York",
        "billing_cycle_start_day": 12,
        "channels": [
            {
                "name": None if channel.startswith("Mains") else f"Name {channel}",
                "channel_id": channel,
                "multiplier": 1.0,
                "has_data": True,
            }
            for channel in channels
        ],
    }


DEVICES = {
    "devices": [
        *(_device(gid, ("Mains", "Mains_A", "Mains_B", "Branch_1", "Branch_2"), "VUE003") for gid in GIDS),
        _device(CHARGER, (), "VVDN01", "EV_CHARGER"),
        _device(PLUG, (), "SSO001", "OUTLET"),
    ]
}
def _status(minute: int) -> dict[str, Any]:
    """Return the state after the commands in COMMANDS."""
    answer = copy.deepcopy(STATUS)
    answer["outlets"][0]["outlet_on"] = not 12 <= minute < 15
    answer["evses"][0]["charging_rate"] = 16 if 25 <= minute < 28 else 32
    if 31 <= minute < 34:
        answer["evses"][0]["charger_status"] = "CONNECTED_OFF"
    return answer


# Minute, service, path and body of each command; it takes effect in the next minute.
COMMANDS = (
    *(
        (minute, "PUT", "legacy", "devices/outlet",
         {"deviceGid": PLUG, "outletOn": on, "loadGid": PLUG, "deviceId": f"ID{PLUG}"})
        for minute, on in ((11, False), (14, True))
    ),
    *(
        (minute, "PUT", "v1", "devices/evses/settings",
         {"settings": [{"device_id": f"ID{CHARGER}", "charge_rate_amps": amps}]})
        for minute, amps in ((24, 16), (27, 32))
    ),
    *(
        (minute, "POST", "v1", "customers/evse/control",
         {"device_id": f"ID{CHARGER}", "command": command})
        for minute, command in ((30, "TURN_OFF"), (33, "TURN_ON"))
    ),
)
STATUS = {
    "evses": [
        {
            "device_gid": CHARGER,
            "device_id": f"ID{CHARGER}",
            "load_gid": CHARGER,
            "connected": True,
            "charger_status": "CHARGING",
            "charging_rate": 32,
            "max_charging_rate": 48,
        }
    ],
    "outlets": [
        {
            "device_gid": PLUG,
            "device_id": f"ID{PLUG}",
            "load_gid": PLUG,
            "connected": True,
            "outlet_on": True,
        }
    ],
    "monitors": [],
    "devices_connected": [],
}


def sample(minutes: int = 45) -> list[dict[str, Any]]:
    """Return a recording that crosses midnight in New York."""
    start = datetime(2026, 12, 3, 4, 40, 10, tzinfo=UTC)
    events: list[dict[str, Any]] = [
        {"t": start.isoformat(), "at": start.timestamp(), "e": "start", "format": 1,
         "origin": "fabricated"}
    ]

    def request(at: datetime, path: str, answer: Any, query: dict | None = None, api="v1"):
        events.append(
            {"t": at.isoformat(), "at": at.timestamp(), "e": "request", "api": api,
             "method": "GET", "path": path, "query": query or {}, "seconds": 0.2,
             "status": 200, "answer": answer}
        )

    def details(at: datetime, minute: int) -> None:
        request(
            at,
            "customers/evse/control",
            {
                "status": {
                    "charger_status": _status(minute)["evses"][0]["charger_status"]
                },
                "session_active": True,
                "energy_delivered": 1 + minute / 10, "cost": minute / 100,
                "charging_rate_amps": 30, "charging_rate_kw": 7.2,
                "plug_in": start.isoformat(),
            },
            {"device_id": f"ID{CHARGER}"},
        )

    for minute in range(minutes):
        at = start + timedelta(minutes=minute)
        after_midnight = max(0, minute - 20)
        day_minutes = after_midnight if minute >= 20 else 1420 + minute
        for scale, unit, value in (
            ("MINUTE", "KILOWATT_HOURS", lambda n, m=minute: 0.01 * n + 0.0001 * m),
            ("MINUTE", "VOLTAGE", lambda n, m=minute: 119.0 + n / 10 + (m % 7) / 100),
            ("DAY", "KILOWATT_HOURS", lambda n, d=day_minutes: 0.01 * n * d),
            ("MONTH", "KILOWATT_HOURS", lambda n, m=minute: 5.0 * n + 0.01 * n * m),
        ):
            names = ("Mains_A", "Mains_B") if unit == "VOLTAGE" else ("Mains", "Branch_1", "Branch_2")
            answer = {
                "instant": at.isoformat(), "scale": scale, "energy_unit": unit,
                "device_usages": [
                    {
                        "device_gid": gid,
                        "channel_usages": [
                            {"device_gid": gid, "channel_id": name,
                             "usage": value(number + 1), "percentage": 0.0,
                             "nested_devices": []}
                            for number, name in enumerate(names)
                        ],
                    }
                    for gid in GIDS
                ],
            }
            query = {
                "device_gids": ",".join(map(str, (*GIDS, CHARGER, PLUG))),
                "instant": at.isoformat(), "scale": scale, "energy_unit": unit,
            }
            if scale == "MINUTE" or minute % 5 == 0:
                request(at, "customers/devices/usages", answer, query)
        request(at, "customers/devices/status", _status(minute))
        request(at, "customers/excess-generation", {"monitors": [], "unavailable_monitors": []})
        details(at, minute)
        if minute % 10 == 0:
            request(at, "customers/devices", DEVICES)
            request(at, "customers/devices", {"devices": []}, api="legacy")
            request(at, "customers/sites", {"sites": []})
    for minute, method, api, path, body in COMMANDS:
        at = start + timedelta(minutes=minute, seconds=30)
        if minute < minutes:
            request(at, path, body if api == "legacy" else {"success": [], "error": []}, api=api)
            events[-1] |= {"method": method, "body": body}
            request(at + timedelta(seconds=1), "customers/devices/status", _status(minute + 1))
            details(at + timedelta(seconds=1), minute + 1)
    return sorted(events, key=lambda event: event["at"])
