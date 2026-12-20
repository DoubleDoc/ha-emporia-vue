"""Replay recordings and check every sensor against what Emporia sent.

EMPORIA_RECORDINGS can name a folder with more recordings, EMPORIA_WHAT_IFS how many
fabricated variations of each to run, and EMPORIA_REPLAY_OUTPUT where to save results.
"""

import json
import os
from pathlib import Path
from unittest.mock import patch

from homeassistant.core import HomeAssistant
import pytest

import custom_components.emporia_vue as emporia

from tests.replay.check import broken_rules
from tests.replay.player import Player
from tests.replay.recording import load
from tests.replay.sample import sample
from tests.replay.what_if import describe, fabricate

pytestmark = [
    pytest.mark.usefixtures("enable_custom_integrations"),
    pytest.mark.asyncio,
]

FOLDERS = [Path(__file__).parent / "recordings"]
if os.environ.get("EMPORIA_RECORDINGS"):
    FOLDERS.append(Path(os.environ["EMPORIA_RECORDINGS"]))
RECORDINGS = sorted(path for folder in FOLDERS for path in folder.glob("*.ndjson.gz"))
WHAT_IFS = int(os.environ.get("EMPORIA_WHAT_IFS", "3"))


@pytest.fixture(autouse=True)
def _clean():
    yield
    for store in (
        emporia.DEVICE_INFORMATION,
        emporia.LAST_MINUTE_DATA,
        emporia.LAST_DAY_DATA,
        emporia.LAST_MONTH_DATA,
    ):
        store.clear()
    emporia.LAST_DAY_UPDATE = None
    emporia.LAST_MONTH_UPDATE = None


async def _check(hass, freezer, events, name: str, log: list[str]) -> None:
    player = Player(hass, freezer, events)
    polls = await player.run()
    problems = broken_rules(polls)
    if output := os.environ.get("EMPORIA_REPLAY_OUTPUT"):
        result = {
            "polls": len(polls),
            "problems": problems,
            "missing": player.answers.missing,
            "changes": log,
            "states": [[poll.at.isoformat(), poll.states] for poll in polls],
        }
        Path(output, f"{name}.json").write_text(json.dumps(result), encoding="utf-8")
    assert not player.answers.missing, player.answers.missing[:5]
    assert not problems, "\n".join([*problems[:15], describe(log)])


async def test_sample(hass: HomeAssistant, freezer) -> None:
    await _check(hass, freezer, sample(), "sample", [])


# Failures the checker reports today. Each must keep failing until its cause is fixed.
STARTUP = "no sensor starts until every first request works; a refused plug command shows"
KNOWN = dict.fromkeys((5, 6, 12), STARTUP)


@pytest.mark.parametrize(
    "seed",
    [
        pytest.param(n, marks=pytest.mark.xfail(reason=KNOWN[n], strict=True))
        if n in KNOWN
        else n
        for n in range(25)
    ],
)
async def test_sample_what_if(hass: HomeAssistant, freezer, seed: int) -> None:
    events, log = fabricate(sample(), seed, count=5)
    await _check(hass, freezer, events, f"sample_{seed}", log)


async def test_a_recording_replays_exactly(hass: HomeAssistant, freezer, tmp_path) -> None:
    """Record a replay, replay that recording, and compare every sensor."""
    seen = {}

    async def control(player: Player) -> None:
        recorder = hass.data[emporia.DOMAIN][player.entry.entry_id]["recorder"]
        if len(player.polls) == 5:
            await recorder.async_start()
        if len(player.polls) == 40:
            seen["ids"] = dict(recorder._scrubber.stand_ins)
            await recorder.async_stop()
            seen["path"] = recorder.path

    with patch.object(hass.config, "config_dir", str(tmp_path)):
        first = await Player(hass, freezer, sample()).run(after_poll=control)
        second = Player(hass, freezer, load(seen["path"]))
        again = await second.run()
    assert not second.answers.missing
    assert len(again) == 35

    def renamed(unique_id: str) -> str:
        for original, number in seen["ids"].items():
            unique_id = unique_id.replace(original.removeprefix("id:"), f"#{number}")
        return unique_id

    def second_names(unique_id: str) -> str:
        for number in seen["ids"].values():
            unique_id = unique_id.replace(str(900000 + number), f"#{number}")
        return unique_id

    live = ("instant", "voltage", "session_energy", "session_cost", "charging_")
    for before, after in zip(first[5:40], again, strict=True):
        expected = {renamed(k): v for k, v in before.states.items() if any(x in k for x in live)}
        actual = {second_names(k): v for k, v in after.states.items() if any(x in k for x in live)}
        assert actual == expected
        assert len(actual) == 14  # 6 circuits, 4 legs and 4 charger details


async def test_the_checker_notices_mistakes(hass: HomeAssistant, freezer) -> None:
    polls = await Player(hass, freezer, sample(12)).run()
    assert not broken_rules(polls)
    power = f"sensor.emporia_vue.instant.{900001}-1"
    for wrong in ("unavailable", "unknown", "5.0"):
        original = polls[6].states[power]
        polls[6].states[power] = wrong
        assert broken_rules(polls)
        polls[6].states[power] = original
    for control in (
        "switch.emporia_vue.900004",
        "charger.emporia_vue.900003",
        "emporia_vue.charger_current_900003",
    ):
        original = polls[6].states[control]
        for wrong in ("unavailable", "off", "6.0"):
            polls[6].states[control] = wrong
            assert broken_rules(polls)
        polls[6].states[control] = original


async def test_the_replay_presses_the_recorded_controls(hass: HomeAssistant, freezer) -> None:
    player = Player(hass, freezer, sample())
    polls = await player.run()
    assert not player.failed_commands
    for control, normal, changed in (
        ("switch.emporia_vue.900004", "on", "off"),
        ("charger.emporia_vue.900003", "on", "off"),
        ("emporia_vue.charger_current_900003", "32.0", "16.0"),
    ):
        states = [poll.states[control] for poll in polls]
        assert states.count(changed) == 3
        assert set(states) == {normal, changed}


@pytest.mark.parametrize("path", RECORDINGS, ids=lambda path: path.name.split(".")[0])
async def test_recording(hass: HomeAssistant, freezer, path: Path) -> None:
    await _check(hass, freezer, load(path), path.name.split(".")[0], [])


@pytest.mark.parametrize("seed", range(WHAT_IFS))
@pytest.mark.parametrize("path", RECORDINGS, ids=lambda path: path.name.split(".")[0])
async def test_what_if(hass: HomeAssistant, freezer, path: Path, seed: int) -> None:
    events = load(path)
    count = 20
    if os.environ.get("EMPORIA_WHAT_IFS_PER_HOUR"):
        # Short clips get as many failures per hour as a long recording would, not 20.
        hours = (events[-1]["at"] - events[0]["at"]) / 3600
        count = max(1, round(hours * float(os.environ["EMPORIA_WHAT_IFS_PER_HOUR"])))
    events, log = fabricate(events, seed, count=count)
    await _check(hass, freezer, events, f"{path.name.split('.')[0]}_{seed}", log)
