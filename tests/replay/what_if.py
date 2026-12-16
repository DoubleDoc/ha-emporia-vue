"""Fabricate failures on top of a recording. The result is marked as fabricated."""

import copy
import json
import random
from typing import Any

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
)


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
    log = []
    extra: list[dict[str, Any]] = []
    for _ in range(count):
        kind = chance.choice(KINDS)
        start = chance.randrange(5, len(polls) - 8)
        length = chance.randint(1, 5)
        first = polls[start]["at"] - 5
        last = polls[start + length]["at"] - 5
        hit = [e for e in requests if first <= e["at"] < last]
        log.append(f"{polls[start]['t'][:16]} {kind} for {length} polls")
        if kind == "restart":
            extra.append(
                {"t": polls[start]["t"], "at": polls[start]["at"] - 1, "e": "setup"}
            )
            continue
        if kind in ("power_fails", "both_fail", "power_empty", "totals_fail"):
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
            elif (power and kind == "power_empty") or (volts and kind == "voltage_empty"):
                if "answer" in event:
                    event["answer"] = ""
                    event["fabricated"] = True
            elif (power or volts) and isinstance(event.get("answer"), dict):
                devices = event["answer"].get("device_usages")
                if not devices:
                    continue
                if kind == "device_missing":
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
