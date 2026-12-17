"""Work out what every reading should show from the answers alone.

This doesn't use any of the integration's code, so the integration can't confirm its
own mistakes. It covers circuit power, mains voltage, energy totals, and the
plug, charger and current limit controls.
"""

from collections.abc import Iterator
from datetime import datetime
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
            time = usages.get("instant")
            values = {
                f"{name.split('-')[0]}-{_number(poll.older_names[name])}"
                if name in poll.older_names
                else name: value
                for name, value in _channels(usages.get("devices"))
            }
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
    problems += _control_problems(polls, tolerated)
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


def _reported(kind: str, data: Any) -> Iterator[tuple[str, str]]:
    """Yield (control, state) as Emporia reported it."""
    if kind == "command":
        yield f"switch.emporia_vue.{data['deviceGid']}", "on" if data["outletOn"] else "off"
        return
    if kind == "details":
        names = (f"charger.emporia_vue.{data['gid']}", f"emporia_vue.charger_current_{data['gid']}")
        ending = (data["status"] or "").rpartition("_")[2]
        if ending == "OFFLINE":
            yield from ((name, "unavailable") for name in names)
        elif ending in ("ON", "OFF", "CHARGING"):
            yield names[0], "off" if ending == "OFF" else "on"
        return
    if kind == "stream":
        data = data.get("data") or {}
    for item in [*(data.get("outlets") or []), *(data.get("evses") or [])]:
        gid = item.get("device_gid")
        names = [f"switch.emporia_vue.{gid}"]
        if "charger_status" in item:
            names = [f"charger.emporia_vue.{gid}", f"emporia_vue.charger_current_{gid}"]
        if item.get("connected") is False:
            yield from ((name, "unavailable") for name in names)
        elif "outlet_on" in item:
            yield names[0], "on" if item["outlet_on"] else "off"
        elif item.get("charging_rate") is not None and item.get("charger_status"):
            yield names[1], str(float(item["charging_rate"]))
            ending = item["charger_status"].rpartition("_")[2]
            if ending in ("ON", "OFF", "CHARGING"):
                yield names[0], "off" if ending == "OFF" else "on"


def _control_problems(polls: list[Poll], tolerated: int) -> list[str]:
    """A control shows what Emporia last reported, never what was asked for."""
    problems = []
    last: dict[str, str] = {}
    newest: dict[str, float] = {}
    missed = 0
    for poll in polls:
        if poll.restarted:
            last.clear()
            missed = 0
        checks: dict[datetime, bool] = {}
        for kind, data, time, recorded in poll.reports:
            if poll.restarted and time < poll.at:
                continue  # before the restart
            if isinstance(data, dict):
                for name, state in _reported(kind, data):
                    # Answers are served at the nearest time; the newest one counts.
                    if recorded >= newest.get(name, 0):
                        newest[name], last[name] = recorded, state
            if kind == "status":
                # One check may ask more than once, at the same moment.
                checks[time] = checks.get(time, False) or isinstance(data, dict)
        for good in checks.values():
            missed = 0 if good else missed + 1
        pushed = any(kind == "stream" for kind, *_ in poll.reports)
        for name, reported in last.items():
            state = poll.states.get(name)
            expected = "unavailable" if missed > tolerated else reported
            if state is None or state == expected or (pushed and state == reported):
                continue
            problems.append(f"{poll.at:%m-%d %H:%M} {name}: {state}, expected {expected}")
    return problems
