# Missed readings

One rule covers everything read from Emporia: the last value is kept for two consecutive polls
without a good reading, and the sensor is unavailable from the third. The first good reading brings
it back. The limit is `TOLERATED_UPDATE_FAILURES` (2) in `__init__.py`.

Each circuit, mains leg, charger and excess-solar monitor has its own count (`ReadingTracker` in
`resilience.py`), so one never uses up another's. Different causes add up for the same item: two
failed calls followed by an answer without the circuit are three polls without a reading.

| Emporia... | What happens at the third poll |
|---|---|
| fails or times out, or answers with nothing | what that call provides is unavailable |
| leaves out a whole Vue | that Vue's power and voltages are unavailable |
| leaves out one circuit, or sends null | that circuit's power is unavailable |
| leaves out one mains leg, or sends null | that leg's voltage is unavailable |
| repeats an old answer (same time and values, or an older time) | treated as no reading |
| sends old values with a new time | cannot be detected; shown as readings |
| answers one call and not another | only the failed call's sensors are affected |
| does any of this during a restart | unavailable at once, as there is no value to keep; sensors that reported before are kept |
| does any of this at midnight or on the billing day | totals still reset when Emporia's data passes it |

Energy totals are not blanked by a missing reading. A kept value is never added to them.

**Known limitation:** if Emporia has no total for a circuit (its CT is out), Home Assistant restarts,
and a new day or billing month then begins, that circuit's energy total shows "unknown" until Emporia
sends one. The saved total belongs to the previous period. Without a restart it starts again at 0.
The circuit's power sensor shows "unavailable" throughout.
The replay checker still reports this case.

**Known limitation:** when Home Assistant starts or the integration reloads, the device list and the
first minute, day, month and status requests must all succeed. If any of them fails, none of the integration's sensors
or controls start, even if the other requests work: all show "unavailable", energy totals included.
Home Assistant keeps retrying by itself, and they all start at the first try where every request
succeeds. For example, power readings stay unavailable after a restart while only the status request
is failing. A failed v1 device list is retried rather than replaced by the legacy list, which has
no mains leg channels and numbers merged circuits 97/98. Once running, a failed request affects only
its own sensors. The replay checker still
reports this case.

## EV charger session energy, cost and plug-in time

| What happened | Session energy, cost and plug-in time |
|---|---|
| Car unplugged | "unknown" right away |
| Call fails once or twice | keep the last values |
| Call fails a third time | "unavailable" |
| Next good answer | show whatever Emporia reports |

The charging current and power come from the same call and also become unavailable at the third failure.

Tests: `tests/test_missed_readings.py`, run with limits of 1, 2 and 3.
