"""Reading and writing recordings, and matching requests to recorded answers."""

import copy
from bisect import bisect_left, bisect_right, insort
from datetime import datetime
import gzip
import json
from pathlib import Path
from typing import Any

# How far from the asked time an answer may be. Readings are asked for every minute;
# device lists and totals rarely, and another version may ask at other minutes.
NEAR = 45
FAR = 45 * 60


def load(path: Path) -> list[dict[str, Any]]:
    """Return the events in time order; a file cut short by a crash is used as far as it goes."""
    events = []
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as file:
        try:
            for line in file:
                events.append(json.loads(line))
        except (EOFError, json.JSONDecodeError):
            pass
    for event in events:
        event["at"] = datetime.fromisoformat(event["t"]).timestamp()
    return sorted(events, key=lambda event: event["at"])


def save(path: Path, events: list[dict[str, Any]]) -> None:
    """Write events as a recording."""
    with gzip.open(path, "wt", encoding="utf-8") as file:
        for event in events:
            kept = {key: value for key, value in event.items() if key != "at"}
            file.write(json.dumps(kept, separators=(",", ":")) + "\n")


def _plain(value: Any) -> str:
    return str(value).replace("+", ",").replace(" ", ",")


def request_key(api: str, method: str, path: str, query: dict[str, Any], body: Any) -> str:
    """Identify a kind of request: everything but the moment it asks about."""
    asked = sorted(
        (name, ",".join(sorted(_plain(value).split(","))))
        for name, value in query.items()
        if name != "instant"
    )
    return json.dumps([api, method.upper(), path, asked, body], sort_keys=True)


class NoRecordedAnswer(Exception):
    """The integration asked something the recording can't answer."""


def _failed(event: dict[str, Any]) -> bool:
    return "error" in event or event.get("status") != 200


class Answers:
    """Serves each request the answer recorded for it at that time."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._by_key: dict[str, list[tuple[float, int, dict[str, Any]]]] = {}
        self._used: set[int] = set()
        for number, event in enumerate(events):
            if event["e"] == "request":
                key = request_key(
                    event["api"], event["method"], event["path"], event["query"], event.get("body")
                )
                insort(self._by_key.setdefault(key, []), (event["at"], number, event))
        self._outages = [event for event in events if event["e"] == "outage"]
        messages = [
            event for event in events if event["e"] == "stream" and event.get("kind") == "message"
        ]
        self._live = sorted(event["at"] for event in messages)
        self._messages = sorted(messages, key=lambda event: event["at"])
        self.missing: list[str] = []
        # When the last live message was recorded: no older status is served after it.
        self.live_at = 0.0

    def _with_live_changes(self, event: dict[str, Any], moment: float) -> dict[str, Any]:
        """A status answer with each device replaced as later live messages reported it."""
        if event.get("status") != 200 or not isinstance(event.get("answer"), dict):
            return event
        answer = copy.deepcopy(event["answer"])
        for message in self._messages:
            if not moment < message["at"] <= self.live_at:
                continue
            data = (message.get("answer") or {}).get("data") or {}
            for group, items in data.items():
                if not isinstance(items, list) or not isinstance(answer.get(group), list):
                    continue
                for item in items:
                    gid = item.get("device_gid") if isinstance(item, dict) else None
                    answer[group] = [
                        item if isinstance(old, dict) and old.get("device_gid") == gid else old
                        for old in answer[group]
                    ]
        return {**event, "answer": answer, "patched": True}

    def find(self, key: str, at: float) -> dict[str, Any]:
        """Return the closest answer not served yet; never an unrelated one."""
        for outage in self._outages:
            if outage["at"] <= at < outage["until"]:
                return outage
        recorded = self._by_key.get(key, [])
        reach = NEAR if '"MINUTE"' in key or "1MIN" in key else FAR
        if '"customers/devices"' in key or '"customers/sites"' in key:
            reach = float("inf")  # rarely asked, and the answer rarely changes
        first = bisect_left(recorded, (at - reach,))
        last = bisect_left(recorded, (at + reach,))
        near = sorted(
            (
                item
                for item in recorded[first:last]
                # A fabricated failure ends when it was meant to.
                if "during" not in item[2] or item[2]["during"][0] <= at < item[2]["during"][1]
            ),
            key=lambda item: abs(item[0] - at),
        )
        state = "devices/status" in key or "evse/control" in key
        if state:
            # A device's state comes from between the last live message played and
            # the next one: an answer from after the next message would show its
            # change early (a burst of messages, 2026-12-19).
            upcoming = self._live[bisect_right(self._live, max(self.live_at, at)) :]
            ahead = upcoming[0] if upcoming else float("inf")
            near = [item for item in near if item[0] < ahead]
            current = [item for item in near if item[0] >= self.live_at]
            if not current and near and "devices/status" in key:
                # Not asked for between those messages when recorded: the newest
                # earlier answer, changed by the live messages played since it.
                moment, number, event = max(near, key=lambda item: item[0])
                return self._with_live_changes(event, moment)
            near = current or near
        if reach != NEAR and near:
            # Anything but a minute reading may be asked more often than it was when
            # recorded. Skip an answer already served only for one from the same moment.
            closest = abs(near[0][0] - at)
            near = [item for item in near if abs(item[0] - at) <= closest + 5]
        for _, number, event in near:
            if number not in self._used:
                self._used.add(number)
                return event
        if reach == float("inf") and near and _failed(near[0][2]):
            # The device and site lists were recorded only now and then: a failure
            # stands for the one request that failed, not for every later try.
            good = [item for item in recorded if not _failed(item[2])]
            if good:
                return min(good, key=lambda item: abs(item[0] - at))[2]
        if near and (reach != NEAR or near[0][2].get("fabricated")):
            return near[0][2]
        place = bisect_left(recorded, (at,))
        # A call that failed first delayed the ones after it.
        for moment, number, event in recorded[place : place + 1]:
            if moment - at < 3 * NEAR and number not in self._used and (
                not state or moment < ahead
            ):
                self._used.add(number)
                return event
        # Polls take longer during an outage, so fewer were recorded than are asked now.
        around = recorded[max(place - 1, 0) : place + 1]
        if len(around) == 2 and all(
            "error" in item[2] and abs(item[0] - at) < FAR for item in around
        ):
            return around[0][2]
        self.missing.append(f"{datetime.fromtimestamp(at).isoformat()} {key}")
        raise NoRecordedAnswer(key)
