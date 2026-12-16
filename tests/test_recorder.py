"""The optional recorder: what it saves, what it must never save, and its limits."""

from datetime import UTC, datetime, timedelta
import gzip
import json
from unittest.mock import MagicMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
import requests

import custom_components.emporia_vue as emporia
from custom_components.emporia_vue import recorder as recorder_module
from custom_components.emporia_vue.const import DOMAIN
from custom_components.emporia_vue.recorder import EmporiaRecorder, Scrubber
from tests.test_missed_readings import Cloud, House, _login

pytestmark = [
    pytest.mark.usefixtures("enable_custom_integrations"),
    pytest.mark.asyncio,
]

SECRETS = (
    "A2123SERIAL", "123456", "Jane's bedroom", "me@example.com", "51.4779",
    "Jane", "SQFT", "hunter2", "new-secret", "07:31",
)
ANSWER = {
    "customerGid": 123456,
    "email": "me@example.com",
    "firstName": "Jane",
    "devices": [
        {
            "deviceGid": 123456,
            "manufacturerDeviceId": "A2123SERIAL",
            "model": "VUE003",
            "timeZone": "America/New_York",
            "locationProperties": {
                "deviceName": "Jane's bedroom",
                "latitudeLongitude": {"latitude": 51.4779, "longitude": -0.0015},
                "locationInformation": {"locationSqFt": "SQFT"},
                "billingCycleStartDay": 12,
            },
            "channels": [{"channelNum": "1,2,3", "name": "Jane's bedroom"}],
            "addedByEmporiaLater": "new-secret",
        }
    ],
    "sunrise": "2026-12-16T07:31:12Z",
}


@pytest.fixture(autouse=True)
def folder(hass: HomeAssistant, tmp_path):
    with patch.object(hass.config, "config_dir", str(tmp_path)):
        yield tmp_path


def response(body, status=200) -> requests.Response:
    result = requests.Response()
    result.status_code = status
    result._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return result


def lines(recorder: EmporiaRecorder) -> list[dict]:
    with gzip.open(recorder.path, "rt", encoding="utf-8") as file:
        return [json.loads(line) for line in file]


class Auth:
    def __init__(self, result):
        self.result = result

    def _do_request(self, method, path, **kwargs):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def recording(hass, result) -> tuple[EmporiaRecorder, Auth]:
    recorder = EmporiaRecorder(hass, "e1")
    auth = Auth(result)
    recorder.attach(MagicMock(auth=auth, auth_v1=auth))
    await recorder.async_start()
    return recorder, auth


async def test_nothing_identifying_is_saved(hass: HomeAssistant) -> None:
    recorder, auth = await recording(hass, response(ANSWER))
    auth._do_request(
        "get",
        "devices/123456/locationProperties?deviceGids=123456+77&instant=2026-12-16T01:00:00Z",
        params={"device_gids": "123456,77", "scale": "MINUTE"},
        json={"device_id": "A2123SERIAL", "outletOn": True, "password": "hunter2"},
        headers={"authtoken": "hunter2"},
    )
    recorder.record_stream(
        "message", "DEVICE_STATUS", json.dumps({"device_gid": 123456, "who": "Jane"})
    )
    await recorder.async_stop()
    text = json.dumps(lines(recorder))
    for secret in SECRETS:
        assert secret not in text
    request = next(e for e in lines(recorder) if e["e"] == "request")
    device = request["answer"]["devices"][0]
    # the same original has the same stand-in everywhere
    assert request["query"]["device_gids"].split(",")[0] == str(device["deviceGid"])
    assert request["query"]["deviceGids"] == request["query"]["device_gids"]
    assert request["path"] == f"devices/{device['deviceGid']}/locationProperties"
    assert request["body"]["device_id"] == device["manufacturerDeviceId"]
    # what a replay needs is kept, and what was left out is named
    assert device["timeZone"] == "America/New_York"
    assert device["locationProperties"]["billingCycleStartDay"] == 12
    assert device["channels"][0]["channelNum"] == "1,2,3"
    assert request["body"]["outletOn"] is True
    assert {"addedByEmporiaLater", "password", "email"} <= set(request["left_out"])


async def test_errors_and_bad_answers_are_saved_without_their_text(
    hass: HomeAssistant,
) -> None:
    recorder, auth = await recording(hass, requests.ReadTimeout("host/A2123SERIAL"))
    with pytest.raises(requests.ReadTimeout):
        auth._do_request("get", "customers/devices/status")
    for body, status in ((b"", 200), (b"<html>A2123SERIAL", 502)):
        auth.result = response(body, status)
        auth._do_request("get", "customers/devices/status")
    await recorder.async_stop()
    events = [e for e in lines(recorder) if e["e"] == "request"]
    assert events[0]["error"] == "ReadTimeout"
    assert events[1]["answer"] == ""
    assert (events[2]["status"], events[2]["answer"]) == (502, None)
    assert "A2123SERIAL" not in json.dumps(events)


async def test_off_records_nothing(hass: HomeAssistant, folder) -> None:
    recorder = EmporiaRecorder(hass, "e1")
    auth = Auth(response(ANSWER))
    recorder.attach(MagicMock(auth=auth, auth_v1=None))
    assert auth._do_request("get", "customers/devices").status_code == 200
    assert not recorder._lines
    assert not (folder / recorder_module.FOLDER).exists()


async def test_a_recorder_error_never_reaches_the_integration(
    hass: HomeAssistant,
) -> None:
    recorder, auth = await recording(hass, response(ANSWER))
    with patch.object(Scrubber, "scrub", side_effect=KeyError("boom")):
        assert auth._do_request("get", "customers/devices").status_code == 200
        recorder.record_stream("message", "X", "{}")
    await hass.async_block_till_done()
    assert not recorder.active


async def test_stops_at_the_time_limit(hass: HomeAssistant) -> None:
    recorder, _ = await recording(hass, response(ANSWER))
    assert recorder.ends - recorder.started == timedelta(days=2)
    await recorder._async_tick()
    assert recorder.active
    recorder.ends = datetime.now(UTC)
    await recorder._async_tick()
    assert not recorder.active
    assert lines(recorder)[-1]["reason"] == "the time limit was reached"


async def test_stops_at_the_size_limit(hass: HomeAssistant) -> None:
    recorder, _ = await recording(hass, response(ANSWER))
    with patch.object(recorder_module, "MAX_BYTES", 10):
        await recorder._async_tick()
    assert not recorder.active


async def test_continues_after_a_restart_with_the_same_stand_ins(
    hass: HomeAssistant,
) -> None:
    before, auth = await recording(hass, response(ANSWER))
    auth._do_request("get", "customers/devices")
    await before._async_flush()
    before._cancel_timers()

    after = EmporiaRecorder(hass, "e1")
    await after.async_resume()
    assert after.active
    assert after.path == before.path
    auth = Auth(response(ANSWER))
    after.attach(MagicMock(auth=auth, auth_v1=None))
    auth._do_request("get", "customers/devices")
    await after.async_stop()
    answers = [e["answer"] for e in lines(after) if e["e"] == "request"]
    assert len(answers) == 2
    assert answers[0] == answers[1]
    # a finished recording isn't resumed, and its stand-ins are gone
    finished = EmporiaRecorder(hass, "e1")
    await finished.async_resume()
    assert not finished.active


async def test_recordings_are_kept_out_of_git(hass: HomeAssistant, folder) -> None:
    recorder, _ = await recording(hass, response(ANSWER))
    await recorder.async_stop()
    assert (recorder.path.parent / ".gitignore").read_text() == "*\n"


async def test_stream_is_recorded_and_passed_on_unchanged(hass: HomeAssistant) -> None:
    recorder, _ = await recording(hass, response(ANSWER))
    chunks = [b"event: DEVICE_ST", b'ATUS\ndata: {"device_gid": 123456,', b' "connected": false}\n\n: beat\n']

    class Stream:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_details):
            return None

        @property
        def content(self):
            async def read():
                for chunk in chunks:
                    yield chunk

            return read()

    session = recorder.watch_session(MagicMock(get=MagicMock(return_value=Stream())))
    async with session.get("url", headers={"authtoken": "hunter2"}) as stream:
        assert [chunk async for chunk in stream.content] == chunks
    await recorder.async_stop()
    events = [e for e in lines(recorder) if e["e"] == "stream"]
    assert [e["kind"] for e in events] == ["connect", "message", "disconnect"]
    assert events[1]["answer"]["connected"] is False
    assert events[1]["answer"]["device_gid"] != 123456


async def test_the_switch_starts_and_stops_a_recording(hass: HomeAssistant) -> None:
    cloud = Cloud()
    with (
        patch.object(emporia, "async_login_vue", _login),
        patch.object(emporia, "EmporiaStreamClient", None),
        patch.object(emporia, "PyEmVue", return_value=cloud.vue),
    ):
        house = House(hass, cloud)
        await house.start()
        entity_id = er.async_get(hass).async_get_entity_id(
            "switch", DOMAIN, f"switch.emporia_vue.recording.{house.entry.entry_id}"
        )
        assert hass.states.get(entity_id).state == "off"
        reads = cloud.vue.get_devices_v1.call_count
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": entity_id}, blocking=True
        )
        assert hass.states.get(entity_id).state == "on"
        assert hass.states.get(entity_id).attributes["file"].endswith(".ndjson.gz")
        assert cloud.vue.get_devices_v1.call_count == reads + 1
        await house.restart()  # a reload doesn't end it
        assert hass.states.get(entity_id).state == "on"
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": entity_id}, blocking=True
        )
        assert hass.states.get(entity_id).state == "off"
