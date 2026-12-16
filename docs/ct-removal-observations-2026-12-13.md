# CT removal and device-offline observations (2026-12-13)

Live tests on one installation, one evening. Times are local (US Eastern), approximate to the
minute where a once-a-minute watcher sampled. Integration: DoubleDoc build 0.13.1-dd.8 until
9:42 PM, then 0.13.1-dd.10 (re-reads Emporia's per-channel `has_data` flag every 15 minutes and
makes a channel's power sensor unavailable while it is false; energy sensors are not affected).

Devices: an Emporia Vue 3 ("Inverter Vue"), a Vue 2 ("main Vue 2"), a Vue 3 subpanel monitor
("S.Panel") and an Emporia smart plug. Sources watched:

- `has_data` per channel from the device list (`get_devices_v1`), once a minute;
- device `connected` from the device status call (`get_devices_status`), once a minute;
- live usage at 1-minute scale (which channels are present, null or absent), once a minute;
- live usage at 1-second scale, every 5 seconds (from 10:50 PM);
- Emporia's DEVICE_STATUS server-sent-event stream (`/v1/customers/stream`, from 10:39 PM);
- Home Assistant entity states and history.

## CTs pulled while the device stayed online

| | Port 10 (Inverter Vue 3) | Port 11 (Inverter Vue 3) | Port 12 (Inverter Vue 3) | Oven, port 8 (main Vue 2) |
|---|---|---|---|---|
| Reporting before the pull | ~38 min | ~3 h | ~4 min | days |
| **Pulled** | 7:22 PM | 10:27:47 PM | 10:53:26 PM | 11:03:18 PM |
| Flat fill (value repeated) | 7:22–7:26 PM at 1,998.5 W | 10:27–10:30 PM at 2,025.6 W | ~10:53:45–10:57:53 PM at 1,454 W (not the last real value) | 11:04:26–11:08:34 PM at 84 W |
| Left the 1-minute data | ~7:27 PM (a null minute before it was reported at the time but is not in the logs; unverified) | 10:31:09 PM | 10:57:09 PM | 11:08:08 PM |
| Left the 1-second data | not watched | not watched | 10:57:58 PM | ~11:08:39 PM |
| **Gone from the app (live view)** | after the fill (time not logged) | ~10:31 PM | ~10:58 PM | ~11:08:50 PM |
| **`has_data` → false** | between 8:35 and 9:25 PM (1¼–2 h) | still true at 11:11 PM (44 min) | **10:55:08 PM (1¾ min)** | still true at 11:11 PM (8 min) |
| Status stream | not running yet | not running yet | nothing | nothing |
| **HA power** | frozen at 1,998.45 W (dd.8; entity deleted at the 9:42 PM restart) | frozen at 2,025.6 W | **unavailable at 10:57:21 PM** (dd.10) | frozen at 0.17 W |
| HA energy today | flat fill counted (+0.23 kWh), stopped 7:27:50 PM | flat fill counted (+0.13 kWh), later lowered at a refresh | no energy sensor yet | not checked |

## What Emporia returns at each time scale after a pull

The app's views (live, minute, hour, day, week, month, year) follow Emporia's usage data at the
matching scale, and each scale drops a port at a different time. "Gone from the app" above is
the **live view**; at the same moment the hour view still listed the Oven. Usage requested
from `/v1/customers/devices/usages` at 11:16:33 PM; `has_data` as of 11:19:09 PM.

| | Oven, main port 8 | Inverter port 11 | Inverter port 10 | Inverter port 12 |
|---|---|---|---|---|
| Pulled | 11:03 PM | 10:27 PM | 7:22 PM | 10:53 PM |
| **`has_data`** | **true** | **true** | **false** (since between 8:35 and 9:25 PM) | **false** (since 10:55:08 PM) |
| Second (live) | absent | absent | absent | absent |
| Minute | absent | absent | absent | absent |
| 15 minutes | absent | absent | absent | absent |
| Hour | **0.0011 kWh** | absent (no usage this hour) | absent | absent |
| Day | 0.640 kWh | 4.007 kWh | absent | absent |
| Week | 3.144 kWh | 4.007 kWh | absent | absent |
| Month | 0.640 kWh | 4.007 kWh | absent | absent |
| Year | 7.678 kWh | 4.007 kWh | absent | absent |

Ports with `has_data` **true** stay in every scale where they have usage in the current period.
Ports with `has_data` **false** are gone from every scale, including their usage from earlier
the same day (whether Emporia keeps that history and only hides it is not known).

### Later: port 11's `has_data` cleared after midnight

- Port 11 (pulled 10:27:47 PM) went `has_data` false at **12:05:08 AM** on 2026-12-14, 1 h 38 min
  after the pull and 5 minutes after midnight. The 0.13.1-dd.10 build, still installed, made its
  power sensor unavailable at 12:13:24 AM (its next 15-minute flag check); its energy sensors stayed
  available.
- Port 11 had two complete stored hours (8 PM and 9 PM), so "no complete hour stored" does not
  explain this flip. Its timing fits a check against the current day (no data on the new day),
  but that is one case and unverified.
- At 12:21:52 AM the Oven (pulled 11:03:18 PM, no stored minutes since midnight) was still
  `has_data` true. Asked at day, month and year scale at that moment, Emporia still returned the
  previous day's figures for both ports (Oven 0.640 kWh, port 11 4.007 kWh, devices set to
  America/New_York), and port 11 was present despite its flag being false. So the earlier
  "flag false means absent from every scale" did not hold here, at least in the first minutes
  after midnight.

## CT plugged in

| | Port 11 (7:24 PM, dd.8) | Port 12 (10:49:37 PM, dd.10) |
|---|---|---|
| In the app / 1-second data | not watched | ~10:49:50 PM / 10:50:06 PM |
| `has_data` → true | by 7:24:05 PM | 10:50:08 PM |
| In the 1-minute data | 7:25:07 PM | ~10:51 PM |
| **HA power sensor created, no reload** | 7:26:09 PM | 10:51:39 PM |
| HA energy sensor | 8:07:19 PM (first day data) | none before the pull |

## Whole device blocked on the network

| | Smart plug | S.Panel Vue 3 |
|---|---|---|
| Blocked / unblocked | 9:48:59 / 9:59:55 PM | 10:03:04 / 10:14:26 PM |
| **`connected` → false** | 9:51 PM | 10:04 PM |
| Flat fill, then dropped from data | null in live data by 9:58 PM | fill until 10:08 PM, then all ports gone, whole-device channel null |
| `has_data` | unchanged | unchanged |
| HA during the block | switch unavailable; power frozen at 0.99 W | power frozen at 933.9 W; **voltages "unknown" 10:08–10:15 PM**; energy rose with the fill, then dropped back at the 10:12 PM refresh |
| `connected` → true / data back | 10:01:40 / 10:02 PM | 10:15:09 PM, both |

## Energy totals: Emporia's figure overwrites Home Assistant's

The integration replaces Home Assistant's running day total with Emporia's figure at each day
refresh (every 15 minutes) and the month total at each month refresh (every 30 minutes);
between refreshes it adds the minute readings itself. So Emporia is the source of truth for the
current day and month.

After the S.Panel reconnected it uploaded the minutes it had buffered while blocked: Emporia's
stored minute data (read at 11:20 PM) has real, varying power and voltage for every blocked
minute (Hall Alcove circuit 443–448 W), not gaps. A pulled CT's minutes stay **MISSING**.

Hall Alcove circuit (S.Panel port 11), energy today in Home Assistant:

| Time | HA energy today | What happened |
|---|---|---|
| 10:04–10:08 PM | rose to 9.510 kWh | HA added the flat-filled minutes itself |
| 10:12:19 PM | 9.510 → 9.465 | day refresh: Emporia's total, which didn't yet have the blocked minutes |
| 10:27:20 PM | 9.546 → 9.650 (+0.104, against about +0.007 in a normal minute) | day refresh: Emporia's total now included the buffered minutes |
| 11:25 PM | 10.064 kWh | Emporia 10.093; the gap is the minutes since the last refresh |

The whole S.Panel agreed too: HA 19.748 kWh, Emporia 19.830 kWh at 11:25 PM.

Limits:

1. Only the current day and month are refreshed. If Emporia revises a total after midnight (for
   example from a buffered upload that lands after the day has rolled over), Home Assistant does
   not go back and correct the previous day.
2. Home Assistant's statistics keep both the dip and the rise, as a negative and then a positive
   change. Here both fell in the 10 PM hour and cancelled out; if they fall in different hours,
   the hourly bars shift but the day total is right.
3. Between refreshes Home Assistant's number is its own running sum, so it can briefly include
   flat-filled minutes that Emporia later leaves out.

## What held in every case

1. **A pulled CT gets 4–5 minutes of flat fill, then leaves the live data.** That's true on the
   Vue 3 and the Vue 2, and on the 1-minute and 1-second feeds alike. The app's live view hides
   the port at that moment, every time; longer views keep it while it has usage in their period.
2. **`has_data` timing is inconsistent:** false after 1¾ minutes for port 12, after 1–2 hours for
   port 10, still true for port 11 after 52 minutes and the Oven after 16 minutes (11:19 PM).
   Once false, the port is gone from every scale of Emporia's usage data.
3. **A whole device dropping off** shows up in Emporia's `connected` flag within about a minute,
   both in the device status call and in the status stream. `has_data` doesn't change.
4. **A new CT is detected in about 2 minutes,** and dd.8/dd.10 create its power sensor with no
   reload.
5. **Flat fill is counted as real energy** and corrected later at Emporia's day/month refresh,
   which shows up as small drops in the totals.
6. **The status stream carries no per-port information.** It sends DEVICE_STATUS only (the only
   event type the endpoint accepted): per device `connected` and `offline_since`, plus plug and
   charger state.

In 69 minutes of once-a-minute recording (10:00–11:09 PM, about 60 channels), every port that
left the live data had a known cause (one of these pulls or blocks).

## Mains CT clamp removed (Vue 2, 2026-12-14)

Live test on the main-panel Vue 2 (dd.94): mains clamp A unplugged about 5:12 PM, plugged back in
about 5:23 PM (local time). Home Assistant history, once-a-minute updates:

| Time | Mains A voltage | Mains B voltage | Whole-panel power |
|---|---|---|---|
| until 5:13:55 PM | identical to B every minute | 121.4-121.8 V | about 5,600-5,900 W |
| 5:14:55 PM | 121.736 V (last update) | 121.344 V | 3,054 W (one leg) |
| 5:15:55-5:17:56 PM | no updates (held at 121.736 V) | updating | about 3,000 W |
| 5:18:56-5:23:56 PM | `unknown` | updating | about 3,000 W |
| 5:24:56 PM on | identical to B again | updating | back to both legs |

- **The leg's voltage is the signal.** With a mains clamp off, Emporia stops sending that leg's
  voltage (absent from its voltage data, not zero) while the device stays connected and the other
  leg keeps reporting. Home Assistant shows the leg's voltage sensor as `unknown` after about 4
  minutes. `has_data` for the leg stays true, and nothing else goes unavailable.
- **Whole-panel power drops to one leg about a minute after the pull, with no other marker.**
  Balance stayed positive (1,920 W), so a "Balance below zero" check would have missed it.
- On a Vue 2 the two leg voltages are one averaged value and are identical every minute; they
  differed only while leg A was held.
- The same leg-voltage loss appeared in earlier leg-A dropouts caused by a bad connection on that
  leg, so the signal means "this leg's data is lost", not specifically "clamp off".
- Watching the leg's voltage sensor detects it (an alert on `unavailable` while the other leg
  reports; it was `unknown` before 0.13.1-dd.102).

Caveats: one test, one Vue 2. A Vue 3 with a mains clamp off has not been tested.

## Emporia's device status stream

Recorded 10:39 PM–12:16 AM (2026-12-13/14) with a separate logger on the same account.

- Address: `https://api.emporiaenergy.com/v1/customers/stream?event_types=DEVICE_STATUS`,
  server-sent events, with the account's login. `event_types` is required (without it: 400), and
  DEVICE_STATUS is the only value accepted (22 other names were rejected).
- Heartbeats about every 19 seconds (310 in about 97 minutes).
- The integration (through pyemvue's `EmporiaStreamClient`) already keeps this stream open; while
  it is connected the integration polls device status every 10 minutes instead of every minute
  (unless an EV charger needs per-minute session data).

Two event kinds:

| Event | When | Seen |
|---|---|---|
| `DEVICE_STATUS.COMPLETE` | full snapshot of every device: on connecting, then occasionally | 3 |
| `DEVICE_STATUS.DELTA` | only what changed | 4 |

Sections in each event:

| Section | This account | Fields |
|---|---|---|
| `devices_connected` | 6 devices: 3 Vues, 2 smart plugs, 1 EV charger | `device_gid`, `device_id`, `connected`, `offline_since` |
| `monitors` | the 3 Vues | the same 4 fields |
| `outlets` | the 2 plugs | the same, plus `outlet_on`, `load_gid`, schedules and energy-management overrides |
| `evses` | the EV charger | the same, plus `charger_status`, `charging_rate`, `max_charging_rate`, `temperature_derated`, schedules |
| `appliances`, `batteries`, `thermostats`, `vehicles` | empty | — |
| `command_acknowledged` | null | confirms commands (e.g. plug on/off) |

Not in it: usage, power, energy, voltage, or anything per port (no CT state, no `has_data`). It
can report that a whole device is offline (used from 0.13.1-dd.91), not that one CT was pulled.

Not recorded: how soon a DELTA arrives after a device goes offline. In the 1:10 AM S.Panel block,
Home Assistant (dd.91) made the power sensors unavailable 12 seconds before a once-every-30-seconds
status poll saw `connected` false, which suggests the stream reported it first.

## The integration author's notes on the same behaviour (2020–2026)

Summarised from magico13's comments on the issue trackers of ha-emporia-vue and PyEmVue. He has
years of reports from many installations; these tests are one evening on one.

| Topic | Summary of his notes | Where |
|---|---|---|
| Live data is unreliable | The live data endpoint is "unstable"; it can report zero or offline while the history graphs are right. | [#219](https://github.com/magico13/ha-emporia-vue/issues/219), [#137](https://github.com/magico13/ha-emporia-vue/issues/137) |
| The backend catches up later | Readings appear to be queued; live queries can return None or 0 until the backend catches up, and history fills in later. Emporia can usually still ingest data while the API is down. | [PyEmVue #39](https://github.com/magico13/PyEmVue/issues/39), [#432](https://github.com/magico13/ha-emporia-vue/issues/432) |
| App views differ by time scale | During API trouble the app showed devices offline at second and minute scale but fine at hour and longer. | [#111](https://github.com/magico13/ha-emporia-vue/issues/111) |
| The fair comparison | The app's home page at 1-minute scale, time "now", is what the integration sees. | [#219](https://github.com/magico13/ha-emporia-vue/issues/219), [#261](https://github.com/magico13/ha-emporia-vue/issues/261) |
| Loose CTs | Loose or pinched CT connections stop individual channels reporting; reseating the plug is the fix. | [#209](https://github.com/magico13/ha-emporia-vue/issues/209), [#261](https://github.com/magico13/ha-emporia-vue/issues/261) |
| Nulls and zeros | The first None is replaced with the previous value and a second is kept, since the device might be offline. Ignoring zeros is not viable (a dryer is often zero). | [PyEmVue #39](https://github.com/magico13/PyEmVue/issues/39), [#137](https://github.com/magico13/ha-emporia-vue/issues/137) |
| Missing at setup | A channel that reports None or is missing at setup gets no entity; he wanted entities added dynamically. | [#237](https://github.com/magico13/ha-emporia-vue/issues/237), [#68](https://github.com/magico13/ha-emporia-vue/issues/68) |
| Offline device vs API omission | From one usage call the integration can't tell a device that is offline from the API temporarily omitting it; he planned to use the device status call for that. | [#261](https://github.com/magico13/ha-emporia-vue/issues/261) |
| Stale values in totals | The live API sometimes returns old data, which Home Assistant keeps while Emporia's own database is right; past Home Assistant data can't be corrected by the integration. | [#358](https://github.com/magico13/ha-emporia-vue/issues/358), [#432](https://github.com/magico13/ha-emporia-vue/issues/432), [#189](https://github.com/magico13/ha-emporia-vue/issues/189) |

Not found in his comments: anything on `has_data`, on the DEVICE_STATUS stream, or on how soon a
pulled CT disappears.

## Missing versus null

Emporia's live usage reply lists channels, each with a `usage` value. A channel can be **missing**
(not in the list at all) or **null** (listed with `usage: null`).

| When (2026-12-13) | Device and channel | What the live minute data showed |
|---|---|---|
| through 10:02:07 PM (logger started 10:00:28 PM; blocked since 9:48:59 PM) | smart plug, its one channel | null, then a value at 10:02:08 PM |
| 10:08:08–10:15:09 PM | S.Panel Vue 3, whole-device total | null for 7 minutes; its individual ports were missing over the same period |
| after each flat fill | each pulled CT (all four) | missing |

In these tests, null appeared only on an offline device's whole-device channel; single ports went
missing. The integration author reports both during API trouble, so neither alone tells a lost CT
from an API problem.

## Design chosen: power unavailable when Emporia sends no reading (0.13.1-dd.90)

The integration previously reused a port's last power value for every minute without a reading,
indefinitely (a pulled CT's power showed its last value for hours). The live minute data is the
only responsive source: `has_data` turns on early but turns off slowly and from old history, and
Emporia's stored data can lag by hours. So the power sensor no longer tries to decide whether a CT
was lost; it only stops showing a value when Emporia's live minute data has none.

Per port, 1-minute power sensors only:

| Minute | Live minute data for the port | Power sensor | Energy |
|---|---|---|---|
| Normal | a reading (0 counts as a reading) | shows it | counted |
| 1st minute with no reading (missing or null) | none | grace: keeps the last real value | not counted |
| 2nd consecutive minute with no reading | none | unavailable | not counted; day/month totals still come from Emporia's refreshes |
| Any later minute with a reading | a reading | available again; counter reset | counted |

- Missing and null are treated the same.
- Applies to every channel that has reported since Home Assistant started, including the
  whole-device total and Balance. Channels that never report still get no entity.
- An offline device or an API outage makes the affected power sensors unavailable after the grace
  minute, instead of freezing them; power history then shows gaps during outages.
- The earlier `has_data`-false rule (dd.10) is removed: it was slow, and a port Emporia flags false
  is also missing from the live data. `has_data` is still used to add new ports.
- Energy, voltage, the 1-second sensors and automatic creation of new CT ports are unchanged.
- Emporia's 4–5 minutes of flat fill look like real readings and cannot be caught, so a pulled
  CT's power goes unavailable about 6 minutes after the pull.

Added in 0.13.1-dd.91:

- While Emporia reports a device not connected (device status call, and the DEVICE_STATUS stream
  the integration already uses), all of that device's 1-minute power sensors are unavailable at
  once, with no grace minute. Only explicit reports count (pyemvue's default for a device's
  `connected` is False, so "not heard yet" is not treated as offline). Back on when it is reported
  connected and has a reading.
- At startup, a channel Emporia flags `has_data` false that already has a power sensor in Home
  Assistant's entity registry keeps its entities (not pruned) and its power sensor starts
  unavailable until a reading arrives. Before, a restart with a CT out removed the power sensor
  (and the device if it had no energy sensors). Channels with no power sensor in the registry
  still get no entities.
- Tested with the 0.13.1-dd.90 build on 2026-12-14: both pulled CTs (Oven, Inverter port 11) went
  unavailable at 12:51:19 AM, about 6½ minutes after the pull, one minute after leaving the live
  minute data; both came back with their first reading, under their old entity IDs, about 2
  minutes after being plugged in.
- Tested with 0.13.1-dd.91 on 2026-12-14: the S.Panel Vue 3 was blocked on the network at
  1:10:14 AM; all 18 of its power sensors went unavailable at 1:11:47 AM (1 min 33 s), while
  Emporia was still sending flat-filled values. Unblocked at 1:16:33 AM: Emporia reported it
  connected at 1:17:07 AM and all 18 power sensors had values again at 1:17:30 AM (57 s). Its two
  mains voltages kept flat-filled values, then "unknown", during the block.

Added in 0.13.1-dd.92:

- Mains voltage sensors are unavailable while Emporia reports their device not connected.
- Energy sensors (today, this month) that already exist keep their value across a restart while
  Emporia's data has none for them, showing the value Home Assistant stored before the restart
  only if it is from the same day or month period. Seen with 0.13.1-dd.91: after the 1:07 AM
  restart the Oven (`has_data` false, missing from Emporia's day data) had Energy Today
  "unavailable". The value is restored only from a restart after dd.92 is installed (Home
  Assistant must have stored it first).

Caveats: one installation, one evening, four pulls, two plug-ins, two device blocks. Not a rule.

Changed in 0.13.1-dd.100:

- The device `connected` rule from dd.91 (power) and dd.92 (voltage) is removed. It reacted to every
  short drop: on 2026-12-15 an EV charger was reported not connected for 19 seconds (9:34:35 to
  9:34:54 PM), which left a gap in its power history. Power still goes unavailable after two
  consecutive minutes without a reading, so an offline device shows up a few minutes later than
  with the flag, after Emporia's flat fill. Voltage follows Emporia's data again and becomes
  "unknown" when Emporia stops sending it. The charger's own status and controls keep upstream's
  offline handling.

Changed in 0.13.1-dd.102: the one-minute grace is gone. Power, voltage, charger details and excess
solar all follow the rule in [missed-readings.md](missed-readings.md), and a mains leg without a
voltage is "unavailable", never "unknown".
