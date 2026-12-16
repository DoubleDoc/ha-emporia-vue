"""Work out what every reading should show from the answers alone.

This doesn't use any of the integration's code, so the integration can't confirm its
own mistakes. It covers circuit power, mains voltage and energy totals.
"""

from collections.abc import Iterator
import json
from typing import Any

from .player import Poll

POWER = "sensor.emporia_vue.instant."
VOLTAGE = "sensor.emporia_vue.voltage."
ENERGY = ("sensor.emporia_vue.1D.", "sensor.emporia_vue.1MON.")


def _number(name: str) -> str:
    """Return the circuit number for a name in either of Emporia's two services."""
    return "1,2,3" if name == "Mains" else name.removeprefix("Branch_")


def _channels(devices: Any) -> Iterator[tuple[str, Any]]:
    """Yield (device-channel, value) as Emporia sent it, at every level."""
    for device in devices or []:
        usages = device.get("channel_usages", device.get("channelUsages")) or []
        gid = device.get("device_gid", device.get("deviceGid"))
        for usage in usages:
            number = _number(usage.get("channel_id", usage.get("channelNum")))
            yield f"{gid}-{number}", usage.get("usage")
            yield from _channels(usage.get("nested_devices", usage.get("nestedDevices")))


def _readings(poll: Poll, unit: str) -> tuple[str | None, dict[str, Any]]:
    """Return the last usable minute answer for a unit in this poll."""
    time, values = None, {}
    for key, event in poll.served:
        if "error" in event or event.get("status") != 200:
            continue
        answer = event.get("answer")
        if not isinstance(answer, dict):
            continue
        query = json.loads(key)[3]
        asked = dict(query)
        if asked.get("scale") == "MINUTE" and asked.get("energy_unit") == unit:
            found = dict(_channels(answer.get("device_usages")))
            if found:
                time, values = answer.get("instant"), found
        elif unit == "KILOWATT_HOURS" and asked.get("scale") == "1MIN" and not values:
            usages = answer.get("deviceListUsages") or {}
            time, values = usages.get("instant"), dict(_channels(usages.get("devices")))
    return time, values


def broken_rules(polls: list[Poll], tolerated: int = 2) -> list[str]:
    """Return every place a sensor didn't follow the rule."""
    problems: list[str] = []
    for prefix, unit in ((POWER, "KILOWATT_HOURS"), (VOLTAGE, "VOLTAGE")):
        last: dict[str, tuple[str | None, Any]] = {}
        shown: dict[str, str] = {}
        missed: dict[str, int] = {}
        for poll in polls:
            time, values = _readings(poll, unit)
            if poll.restarted:
                shown.clear()
            for unique_id, state in poll.states.items():
                if not unique_id.startswith(prefix):
                    continue
                name = unique_id[len(prefix) :]
                value = values.get(name)
                seen = last.get(name)
                repeat = (
                    seen is not None
                    and time is not None
                    and seen[0] is not None
                    and (time < seen[0] or (time == seen[0] and value == seen[1]))
                    and not poll.restarted
                )
                good = value is not None and not repeat
                where = f"{poll.at:%m-%d %H:%M} {unique_id}"
                if good:
                    last[name] = (time, value)
                    missed[name] = 0
                    if state in ("unavailable", "unknown"):
                        problems.append(f"{where}: {state} despite a good reading")
                    else:
                        factor = 60000 if prefix == POWER else 1
                        if abs(abs(float(state)) - abs(value * factor)) > 0.51:
                            problems.append(f"{where}: shows {state}, sent {value * factor}")
                    shown[name] = state
                    continue
                missed[name] = missed.get(name, 0) + 1
                if state == "unknown":
                    problems.append(f"{where}: unknown")
                elif name in shown and missed[name] <= tolerated:
                    if state != shown[name]:
                        problems.append(
                            f"{where}: {state} after {missed[name]} missed, expected "
                            f"{shown[name]}"
                        )
                elif state != "unavailable":
                    problems.append(f"{where}: {state} after {missed[name]} missed")
    problems += _energy_problems(polls)
    return problems


def _energy_problems(polls: list[Poll]) -> list[str]:
    """Totals never go blank once shown, except when their own calls keep failing."""
    problems = []
    previous: dict[str, str] = {}
    for poll in polls:
        for unique_id, state in poll.states.items():
            if not unique_id.startswith(ENERGY):
                continue
            blank = state in ("unavailable", "unknown")
            if (
                blank
                and not poll.restarted
                and previous.get(unique_id) not in (None, "unavailable", "unknown")
                and not _totals_failed(poll)
            ):
                problems.append(f"{poll.at:%m-%d %H:%M} {unique_id}: total went {state}")
            previous[unique_id] = state
    return problems


def _totals_failed(poll: Poll) -> bool:
    return any(
        ('"DAY"' in key or '"MONTH"' in key)
        and ("error" in event or event.get("status") != 200 or not event.get("answer"))
        for key, event in poll.served
    )
