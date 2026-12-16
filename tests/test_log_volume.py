"""Losing and regaining many readings at once logs one line each, not one per circuit."""

import logging

from homeassistant.core import HomeAssistant
import pytest

from tests.replay.player import Player
from tests.replay.sample import sample

pytestmark = [
    pytest.mark.usefixtures("enable_custom_integrations"),
    pytest.mark.asyncio,
]


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.emporia_vue")
        and record.levelno >= logging.INFO
    ]


async def test_an_outage_and_recovery_log_one_line_each(
    hass: HomeAssistant, freezer, caplog
) -> None:
    caplog.set_level(logging.INFO)
    events = sample(20)
    for event in events:
        answer = event.get("answer")
        if event["e"] == "request" and event["query"].get("scale") == "MINUTE":
            if 600 <= event["at"] - events[0]["at"] < 900:
                answer["device_usages"] = [
                    {**device, "channel_usages": [
                        {**usage, "usage": None} for usage in device["channel_usages"]
                    ]}
                    for device in answer["device_usages"]
                ]
    await Player(hass, freezer, events).run()
    lines = _lines(caplog)
    lost = [line for line in lines if line.startswith("No reading from Emporia")]
    back = [line for line in lines if line.startswith("Reporting again")]
    # 2 houses with 3 circuits and 2 mains legs each
    assert len(lost) == len(back) == 1
    assert "(10): " in lost[0] and "(10): " in back[0]

