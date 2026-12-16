# Recording and replaying Emporia's answers

## Recording

Turn on **Record Emporia data**, a switch that is off by default. It saves every request to Emporia with
its answer, error and duration, every message on the live status stream, and the commands Home
Assistant sends. It stops when you turn it off, after 2 days, or at 50 MB, and then shows a
notification with the file's location: `emporia_recordings/` in your configuration folder. It
continues after a Home Assistant restart. If the recorder itself fails, only the recording stops.

When it starts, it also reads the device list and the day and month totals once, because a replay needs them.

### What is and isn't in the file

Logins, tokens and request headers are never recorded. Names, serial numbers, device and account
numbers are replaced by stand-ins before anything is written. Location and real sunrise and sunset
times are left out. Only fields on a list in `recorder.py` are kept, so a field Emporia adds later is
saved by name, without its value.

**The readings themselves are kept, and they show when someone is home.** The file stays on your system
unless you share it. It is included in Home Assistant backups. The folder is ignored by git.

While a recording is running, the list linking the stand-ins to the originals is kept in Home
Assistant's private storage, so it can continue after a restart. It is deleted when the recording stops.

## Replaying

`tests/replay` runs the real integration and the real PyEmVue library against a recording:

    EMPORIA_RECORDINGS=/path/to/folder EMPORIA_WHAT_IFS=10 pytest tests/test_replay.py

- The clock follows the recording, and each request gets the answer recorded for that kind of request
  at that time. A request with no recorded answer fails the test; it is never guessed.
- `check.py` works out what every circuit, mains leg and energy total should show from Emporia's
  answers alone, without the integration's code, and compares it with the sensors after every poll.
- `what_if.py` adds random failures to a recording. A seed always gives the same changes.
- `sample.py` is an invented house, so the tests need nobody's data.

Recordings say where they come from: `recorded`, `reconstructed` (from Home Assistant history) or
`fabricated`. Do not add a real recording to the repository without its owner's agreement.

**Not covered yet:** checking commands. They are recorded, but what a switch should show when its
command fails hasn't been decided, and the checker doesn't judge charger details.
