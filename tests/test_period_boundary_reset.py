"""Day and billing-cycle resets apply to totals that have no minute data."""

from datetime import datetime
from zoneinfo import ZoneInfo

from pyemvue.device import VueDevice, VueDeviceChannel
import pytest

import custom_components.emporia_vue as emporia

ET = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _device():
    device = VueDevice(gid=7, manId="m", modelNum="Vue3", firmwareVersion="1")
    device.time_zone = "America/New_York"
    device.billing_cycle_start_day = 15
    device.channels = [
        VueDeviceChannel(gid=7, name=n, channelNum=n) for n in ("1,2,3", "MainsFromGrid")
    ]
    emporia.DEVICE_INFORMATION.clear()
    emporia.DEVICE_INFORMATION[7] = device
    emporia.LAST_DAY_DATA.clear()
    emporia.LAST_MONTH_DATA.clear()
    yield
    emporia.DEVICE_INFORMATION.clear()
    emporia.LAST_DAY_DATA.clear()
    emporia.LAST_MONTH_DATA.clear()


def _minute(ts: datetime) -> dict:
    return {"7-1,2,3-1MIN": {"usage": 0.07, "timestamp": ts}}


async def test_day_total_without_minute_data_resets_at_midnight():
    """MainsFromGrid has day energy but no minute data; it still resets at midnight."""
    yesterday = datetime(2026, 12, 14, tzinfo=ET)
    emporia.LAST_DAY_DATA["7-MainsFromGrid-1D"] = {"usage": 99.38, "reset": yesterday}

    # Emporia's newest minute is still yesterday: nothing resets.
    await emporia.reset_totals_past_boundary(
        emporia.LAST_DAY_DATA,
        _minute(datetime(2026, 12, 14, 23, 59, tzinfo=ET)),
        emporia.check_for_midnight,
    )
    assert emporia.LAST_DAY_DATA["7-MainsFromGrid-1D"]["usage"] == 99.38

    # The first minute of the new day resets it, whatever channel carried it.
    await emporia.reset_totals_past_boundary(
        emporia.LAST_DAY_DATA,
        _minute(datetime(2026, 12, 15, 0, 0, tzinfo=ET)),
        emporia.check_for_midnight,
    )
    entry = emporia.LAST_DAY_DATA["7-MainsFromGrid-1D"]
    assert entry["usage"] == 0
    assert entry["reset"] == datetime(2026, 12, 15, tzinfo=ET)


async def test_no_minute_data_means_no_reset():
    """Without any minute timestamp from Emporia there is no boundary to judge."""
    emporia.LAST_DAY_DATA["7-MainsFromGrid-1D"] = {
        "usage": 99.38,
        "reset": datetime(2026, 12, 14, tzinfo=ET),
    }
    await emporia.reset_totals_past_boundary(
        emporia.LAST_DAY_DATA, {}, emporia.check_for_midnight
    )
    assert emporia.LAST_DAY_DATA["7-MainsFromGrid-1D"]["usage"] == 99.38


async def test_month_total_without_minute_data_resets_on_billing_day():
    """The billing-cycle start (day 15 here) resets month totals the same way."""
    emporia.LAST_MONTH_DATA["7-MainsFromGrid-1MON"] = {
        "usage": 310.0,
        "reset": datetime(2026, 11, 15, tzinfo=ET),
    }
    await emporia.reset_totals_past_boundary(
        emporia.LAST_MONTH_DATA,
        _minute(datetime(2026, 12, 14, 23, 59, tzinfo=ET)),
        emporia.check_for_new_month,
    )
    assert emporia.LAST_MONTH_DATA["7-MainsFromGrid-1MON"]["usage"] == 310.0
    await emporia.reset_totals_past_boundary(
        emporia.LAST_MONTH_DATA,
        _minute(datetime(2026, 12, 15, 0, 1, tzinfo=ET)),
        emporia.check_for_new_month,
    )
    assert emporia.LAST_MONTH_DATA["7-MainsFromGrid-1MON"]["usage"] == 0


async def test_unknown_totals_are_left_alone():
    """A total with no value yet is not given one by the reset."""
    emporia.LAST_DAY_DATA["7-MainsFromGrid-1D"] = {"usage": None, "reset": None}
    await emporia.reset_totals_past_boundary(
        emporia.LAST_DAY_DATA,
        _minute(datetime(2026, 12, 15, 0, 0, tzinfo=ET)),
        emporia.check_for_midnight,
    )
    assert emporia.LAST_DAY_DATA["7-MainsFromGrid-1D"]["usage"] is None


def test_never_has_minute_usage_marks_mains_legs_and_merged_members():
    """Only voltage-only legs and merged member ports are exempt from the log line."""
    leg = VueDeviceChannel(gid=7, name="A", channelNum="Mains_A")
    member = VueDeviceChannel(gid=7, name="2", channelNum="2")
    member.parent_channel_id = "Merged_100"
    branch = VueDeviceChannel(gid=7, name="3", channelNum="3")
    grid = VueDeviceChannel(gid=7, name="g", channelNum="MainsFromGrid")
    assert emporia.never_has_minute_usage(leg)
    assert emporia.never_has_minute_usage(member)
    assert not emporia.never_has_minute_usage(branch)
    assert not emporia.never_has_minute_usage(grid)


async def test_refresh_before_the_first_minute_of_the_day_on_a_channel_without_minutes():
    """A lagging refresh that sees the new day first leaves 0, and it stays 0."""
    today = datetime(2026, 12, 15, tzinfo=ET)
    day_id = "7-MainsFromGrid-1D"
    existing = {day_id: {"usage": 99.38, "reset": datetime(2026, 12, 14, tzinfo=ET)}}
    updated = {
        day_id: {
            "usage": 99.40,
            "reset": today,
            "timestamp": datetime(2026, 12, 15, 0, 0, 5, tzinfo=ET),
        }
    }
    emporia.apply_api_update_debounce(updated, existing, "day")
    emporia.LAST_DAY_DATA.update(updated)

    await emporia.reset_totals_past_boundary(
        emporia.LAST_DAY_DATA,
        _minute(datetime(2026, 12, 15, 0, 1, tzinfo=ET)),
        emporia.check_for_midnight,
    )
    assert emporia.LAST_DAY_DATA[day_id]["usage"] == 0
    assert emporia.LAST_DAY_DATA[day_id]["reset"] == today
