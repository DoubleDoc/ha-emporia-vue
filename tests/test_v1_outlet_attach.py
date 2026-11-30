"""V1 discovery must keep smart-plug outlets (pyemvue 0.19.0 leaves outlet=None)."""

import asyncio
from unittest.mock import MagicMock

from pyemvue.device import EVSEDevice, OutletDevice, VueDevice

from custom_components.emporia_vue import _async_discover_devices


async def test_v1_discovery_attaches_outlets_and_chargers() -> None:
    plug = VueDevice(gid=1001)
    plug.outlet = None
    charger = VueDevice(gid=1002)
    charger.evse = None
    monitor = VueDevice(gid=1003)

    vue = MagicMock()
    vue.get_devices_v1.return_value = [plug, charger, monitor]
    outlet = OutletDevice(gid=1001, on=True)
    evse = EVSEDevice(gid=1002)
    vue.get_devices_status.return_value = ([outlet], [evse])

    devices = await _async_discover_devices(vue, asyncio.get_running_loop())

    assert devices == [plug, charger, monitor]
    assert plug.outlet is outlet
    assert charger.evse is evse
    assert not monitor.outlet
    vue.get_devices.assert_not_called()


async def test_v1_discovery_survives_status_failure() -> None:
    plug = VueDevice(gid=1001)
    vue = MagicMock()
    vue.get_devices_v1.return_value = [plug]
    vue.get_devices_status.side_effect = RuntimeError("boom")

    devices = await _async_discover_devices(vue, asyncio.get_running_loop())

    assert devices == [plug]
    vue.get_devices.assert_not_called()
