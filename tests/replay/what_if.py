"""Fabricate failures on top of a recording. The result is marked as fabricated."""

import copy
import json
import random
from typing import Any

MIDNIGHT = "05:00"  # UTC, in America/New_York in winter
KINDS = (
    "power_fails",
    "voltage_fails",
    "both_fail",
    "power_empty",
    "voltage_empty",
    "device_missing",
    "channel_missing",
    "channel_null",
    "leg_missing",
    "old_answer",
    "totals_fail",
    "status_fails",
    "details_fail",
    "restart",
    # Every call to Emporia fails this way:
    "no_connection",
    "server_error",
    "too_many_requests",
    "login_refused",
    "web_page",
    # The minute readings only:
    "cut_off",
    "slow",
    "negative",
    "huge",
)
EVERY_CALL = {
    "no_connection": ({"error": "ConnectTimeout"},),
    "server_error": tuple({"status": code, "raw": "error"} for code in (500, 502, 503)),
    "too_many_requests": ({"status": 429, "raw": "error"},),
    "login_refused": ({"status": 401, "raw": "error"},),
    "web_page": ({"status": 200, "raw": "<html>Down for maintenance</html>"},),
}
# Where a failure starts: at random, or just before one of these moments.
PLACES = ("any", "any", "midnight", "restart", "command")


def _is(event: dict[str, Any], scale: str, unit: str | None = None) -> bool:
    query = event.get("query", {})
    return (
        event["e"] == "request"
        and query.get("scale") == scale
        and (unit is None or query.get("energy_unit") == unit)
    )


def _fail(event: dict[str, Any]) -> None:
    event.pop("answer", None)
    event.pop("status", None)
    event["error"] = "ReadTimeout"
    event["fabricated"] = True


def _older_service_failing(hit: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """When the new service fails the integration asks the older one; let that fail too."""
    scales = {"MINUTE": "1MIN", "DAY": "1D", "MONTH": "1MON"}
    result = []
    for event in hit:
        query = event.get("query", {})
        if query.get("energy_unit") == "KILOWATT_HOURS" and query.get("scale") in scales:
            result.append(
                {
                    "t": event["t"],
                    "at": event["at"],
                    "e": "request",
                    "api": "legacy",
                    "method": "GET",
                    "path": "AppAPI",
                    "query": {
                        "apiMethod": "getDeviceListUsages",
                        "deviceGids": query["device_gids"],
                        "instant": query.get("instant"),
                        "scale": scales[query["scale"]],
                        "energyUnit": "KilowattHours",
                    },
                    "error": "ReadTimeout",
                    "fabricated": True,
                }
            )
    return result


def fabricate(
    events: list[dict[str, Any]], seed: int, count: int = 20
) -> tuple[list[dict[str, Any]], list[str]]:
    """Add random failures of one to five minutes. The same seed gives the same result."""
    chance = random.Random(seed)
    changed = copy.deepcopy(events)
    requests = [e for e in changed if e["e"] == "request"]
    polls = [e for e in requests if _is(e, "MINUTE", "KILOWATT_HOURS")]
    commands = [e["at"] for e in requests if e["method"] != "GET"]
    midnights = [e["at"] for e in polls if e["t"][11:16] == MIDNIGHT]
    log = []
    extra: list[dict[str, Any]] = []
    for _ in range(count):
        kind = chance.choice(KINDS)
        start = chance.randrange(5, len(polls) - 8)
        length = chance.randint(1, 5)
        place = chance.choice(PLACES)
        moments = {"midnight": midnights, "command": commands}.get(place)
        if moments:
            moment = chance.choice(moments)
            later = [n for n, poll in enumerate(polls) if poll["at"] > moment]
            # A failure at midnight starts up to two polls early, one at a command after it.
            early = chance.randint(1, 3) if place == "midnight" else 0
            start = max(5, min((later or [start])[0] - early, len(polls) - 8))
        first = polls[start]["at"] - 5
        last = polls[start + length]["at"] - 5
        hit = [e for e in requests if first <= e["at"] < last]
        log.append(f"{polls[start]['t'][:16]} {kind} for {length} polls ({place})")
        if place == "restart" and kind != "restart":
            middle = polls[start + length // 2]
            extra.append({"t": middle["t"], "at": middle["at"] - 1, "e": "setup"})
        if kind in EVERY_CALL:
            extra.append(
                {"t": polls[start]["t"], "at": first, "until": last, "e": "outage"}
                | {"fabricated": True}
                | chance.choice(EVERY_CALL[kind])
            )
            continue
        if kind == "restart":
            extra.append(
                {"t": polls[start]["t"], "at": polls[start]["at"] - 1, "e": "setup"}
            )
            continue
        if kind in ("power_fails", "both_fail", "power_empty", "totals_fail", "cut_off"):
            extra += _older_service_failing(hit)
        target = None
        previous = None
        for event in hit:
            power = _is(event, "MINUTE", "KILOWATT_HOURS")
            volts = _is(event, "MINUTE", "VOLTAGE")
            path = event["path"]
            if (
                (power and kind in ("power_fails", "both_fail"))
                or (volts and kind in ("voltage_fails", "both_fail"))
                or (kind == "totals_fail" and (_is(event, "DAY") or _is(event, "MONTH")))
                or (kind == "status_fails" and path.endswith("devices/status"))
                or (kind == "details_fail" and path.endswith("evse/control"))
            ):
                _fail(event)
                event["during"] = [first, last]
            elif (power and kind == "power_empty") or (volts and kind == "voltage_empty"):
                if "answer" in event:
                    event["answer"] = ""
                    event["fabricated"] = True
            elif (power or volts) and isinstance(event.get("answer"), dict):
                devices = event["answer"].get("device_usages")
                if not devices:
                    continue
                if power and kind in ("cut_off", "slow"):
                    whole = json.dumps(event["answer"])
                    if kind == "cut_off":
                        event["raw"] = whole[: len(whole) // 2]
                        del event["answer"]
                    else:
                        event["slow"] = 12
                    event["fabricated"] = True
                elif power and kind in ("negative", "huge"):
                    target = target or _pick(chance, devices, legs=False)
                    _set(devices, target, -0.5 if kind == "negative" else 1000.0)
                elif kind == "device_missing":
                    target = target or chance.choice(devices)["device_gid"]
                    event["answer"]["device_usages"] = [
                        d for d in devices if d["device_gid"] != target
                    ]
                elif kind in ("channel_missing", "channel_null") and power:
                    target = target or _pick(chance, devices, legs=False)
                    _drop(devices, target, null=kind == "channel_null")
                elif kind == "leg_missing" and volts:
                    target = target or _pick(chance, devices, legs=True)
                    _drop(devices, target, null=False)
                elif kind == "old_answer" and power:
                    if previous is None:
                        previous = copy.deepcopy(event["answer"])
                    else:
                        event["answer"] = copy.deepcopy(previous)
    changed = sorted(changed + extra, key=lambda event: event["at"])
    changed.insert(
        0,
        {
            "t": changed[0]["t"],
            "at": changed[0]["at"],
            "e": "start",
            "origin": "fabricated",
            "seed": seed,
            "changes": log,
        },
    )
    return changed, log


def _pick(chance: random.Random, devices: list[dict], *, legs: bool) -> tuple[Any, str]:
    options = [
        (device["device_gid"], usage["channel_id"])
        for device in devices
        for usage in device["channel_usages"]
        if usage["channel_id"].startswith("Mains_") == legs
    ]
    return chance.choice(options) if options else (None, "")


def _set(devices: list[dict], target: tuple[Any, str], value: float) -> None:
    for device in devices:
        for usage in device["channel_usages"]:
            if (device["device_gid"], usage["channel_id"]) == target:
                usage["usage"] = value


def _drop(devices: list[dict], target: tuple[Any, str], *, null: bool) -> None:
    for device in devices:
        if device["device_gid"] != target[0]:
            continue
        if null:
            for usage in device["channel_usages"]:
                if usage["channel_id"] == target[1]:
                    usage["usage"] = None
        else:
            device["channel_usages"] = [
                u for u in device["channel_usages"] if u["channel_id"] != target[1]
            ]


def describe(log: list[str]) -> str:
    """Return the list of changes as text for a failed run."""
    return json.dumps(log, indent=1)
