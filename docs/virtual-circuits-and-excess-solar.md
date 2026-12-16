# Virtual circuits, excess-solar switches, and who decides what

Notes from a live installation (three Vues: one Vue 2 on the main panel, two Vue 3s, one
EV charger, two smart plugs), checked against Emporia's API on 2026-12-14.

## Virtual circuits

Emporia adds channels to a Vue's usage data that have no CT behind them. The integration
adds any channel that appears in the usage data but not in the Vue's port list
(`handle_special_channels_for_device`, since 2022) and creates sensors for it; since the
device-hierarchy change each one is its own Home Assistant device, labelled
"Virtual circuit (...)".

| Channel | Emporia's meaning | What we saw |
|---|---|---|
| `Balance` | the Vue's mains (`1,2,3`) minus all of its circuits | on every Vue; only meaningful when every circuit is measured on the right line |
| `TotalUsage` | total consumption | identical to `1,2,3` (energy and power) on a Vue with no solar CT |
| `MainsFromGrid` | the import side of the mains | day/month energy only; Emporia sent no per-minute value |
| `MainsToGrid` | the export side of the mains | day/month energy only (0 here) |

Only one of the three Vues had `TotalUsage`, `MainsFromGrid` and `MainsToGrid`. They appear
to depend on how the Vue is set up in Emporia's app (solar or bidirectional), not on the
model: the other Vue 3 has none (unverified; Emporia does not document it).

**Per-minute power for `MainsFromGrid` / `MainsToGrid`:** on this account Emporia sends no
minute value for them (PyEmVue's `get_chart_usage` also notes the special mains channels are
not populated). Since upstream's change "Do not create 0.0 W entities for channels that have
never reported", no minute power sensor is created for them unless Emporia sends a number.
Installations from before that change can still have a leftover minute power sensor, which
showed a constant 0.0 W and, from 0.13.1-dd.90, "unavailable". The integration does not remove
it; delete it in Home Assistant if it is not wanted. Their energy sensors are not affected.

## Merged circuits

A merged circuit (`channel_classification: MERGED`, e.g. `Merged_100`) carries the readings of
its member ports. Emporia's device list still lists each member port with `has_data: true`
and `parent_channel_id` set to the merged circuit, but sends no usage for it. The integration
does not check `parent_channel_id`, so member ports get sensors that never have a value (a
constant 0 W before 0.13.1-dd.90, "unavailable"/"unknown" since). Not changed yet.

## Excess-solar switches

Emporia's Excess Solar feature lets a controllable load (EV charger, smart plug) run only while
a chosen Vue sees power flowing out to the grid; otherwise Emporia pauses the charger or turns
the plug off. The integration (excess-solar controls added upstream on 2026-11-02):

- on each device-status poll, asks Emporia which Vues are excess-solar monitors
  (`customers/excess-generation`) and fetches each one's settings;
- creates one switch per monitor for each controllable load, showing Emporia's stored setting;
- refuses to enable a load on one Vue while it is enabled on another (a load follows one Vue).

**Emporia decides which Vues get the switches.** Here it listed one Vue (the one with the
`MainsFromGrid`/`MainsToGrid` channels) and not the other two, so only that Vue has switches.

A switch is available only while that poll's excess-solar fetch succeeded. A failed fetch is
logged at debug level only, and all switches go unavailable until the next good poll (one
75-second gap seen on 2026-12-14 with no log line). Not changed yet.

## EV charger session sensors

Session energy, Session cost and Plug-in time come from Emporia's session data for the charger.
Emporia clears that data when the vehicle is unplugged, so these sensors are "unknown" between
sessions; that is expected. "Unavailable" means the details could not be read for three polls in a
row (see [missed-readings.md](missed-readings.md)).

## What Emporia decides and what the integration decides

| Emporia (cloud) | The integration |
|---|---|
| which channels exist, including virtual and merged ones | which channels get Home Assistant entities and devices |
| `has_data` per channel, and whether a channel's usage is sent at each scale | how a missing value is shown (last value, unavailable, or skipped) |
| day/month totals (the integration copies them every 15/30 minutes) | integrating minutes between those refreshes |
| which Vues are excess-solar monitors, and each load's setting | the switches that show and change those settings |
| session data for the EV charger, and when it is cleared | the sensors that show it |
| a device's `connected` status | shown for plugs and chargers; power and voltage sensors don't use it (from 0.13.1-dd.100) |
