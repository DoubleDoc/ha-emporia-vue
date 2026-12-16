"""Reading and writing recordings, and matching requests to recorded answers."""

from bisect import bisect_left, insort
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
        self.missing: list[str] = []

    def find(self, key: str, at: float) -> dict[str, Any]:
        """Return the closest answer not served yet; never an unrelated one."""
        for outage in self._outages:
            if outage["at"] <= at < outage["until"]:
                return outage
        recorded = self._by_key.get(key, [])
        reach = NEAR if '"MINUTE"' in key or "1MIN" in key else FAR
        first = bisect_left(recorded, (at - reach,))
        last = bisect_left(recorded, (at + reach,))
        near = sorted(recorded[first:last], key=lambda item: abs(item[0] - at))
        for _, number, event in near:
            if number not in self._used:
                self._used.add(number)
                return event
        if near and (reach == FAR or near[0][2].get("fabricated")):
            return near[0][2]
        self.missing.append(f"{datetime.fromtimestamp(at).isoformat()} {key}")
        raise NoRecordedAnswer(key)
