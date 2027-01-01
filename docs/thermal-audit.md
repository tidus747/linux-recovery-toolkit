# Thermal diagnostics

Run `python3 scripts/audit-thermal.py` on Linux with Python 3.9 or later.
With no arguments it prints a single snapshot. It never writes to sysfs, sets
fan speeds, loads drivers or changes firmware. Run it as an ordinary user.

## Observe a workload or record a baseline

```bash
mkdir -p reports
python3 scripts/audit-thermal.py --watch 60 --csv reports/baseline.csv
```

Use `--watch SECONDS` for 1 to 3600 seconds. This passively samples readable hwmon
temperature, RPM and raw PWM channels about once a second. It runs without a CPU
temperature guard because it generates no load. Omit `--csv` for summaries only.

CSV output requires an explicit path and either `--watch` or `--load`. Use a new
file in a private directory. The tool requests mode 0600, refuses to overwrite an
existing path or symlink, and leaves partial results if interrupted. An output
file can reveal details of your hardware. Keep it out of version control.

- `phase` and `seconds` identify each sample. Elapsed time resets at the start
  of each phase. Endpoints are included, so adjacent phases can share a boundary.
- The remaining columns are temperatures in °C, fan speed in RPM and PWM
  commands in the range 0–255. A PWM value is a command, not a measured RPM.
- Channels are discovered at startup. A missing input gives no reading. A zero
  is a reported value. Numbers on fans, PWM channels and physical headers can
  differ. Confirm the wiring before interpreting a channel as a pump.
- Simple temperature labels are used as headers. Unsafe labels fall back to
  the raw sensor key. Collisions use a hwmon path prefix. Device numbering may
  change across boots. Check the inventory when comparing separate runs.

## Optional supervised CPU load

These profiles require one readable AMD k10temp sensor labelled Tdie. Tctl can
include an offset and is never substituted. Check the processor and cooler
specifications before testing. Skip load if cooling is suspect, idle temperature
keeps rising, or the system is unstable. Save your work, pause background jobs
and use a local terminal. Watch the entire run. Press Ctrl+C if you hear unusual
noise or see unexpected behaviour. Load temporarily increases power use,
temperature and fan noise. Software checks cannot prevent overshoot.

| Profile | Phases in seconds | Tdie stop |
| --- | --- | --- |
| `--load short` | idle 30, one worker 60, pause 60, four workers 90, recovery 120 | 75 °C |
| `--load four` | idle 30, four workers 90, recovery 120 | 70 °C |
| `--load eight` | idle 30, eight workers 180, recovery 180 | 75 °C |

Start with the short profile. For a repeatable comparison with a prior baseline
use the four-worker profile. Only consider increasing load after reviewing the
lower profiles, with peaks below 65 °C, stable operation and recovery close to
baseline. Separate runs do not verify earlier results.

```bash
python3 scripts/audit-thermal.py --load four --csv reports/four.csv
```

The four-worker profile always records channel summaries. Adding `--csv` to the
other two profiles enables the same monitoring. When monitoring is active under
load, a fan channel that reports positive RPM and subsequently falls to zero
stops the test, even for a normal fan-stop policy. Zero-only channels remain
visible. If RPM inputs are absent, RPM loss cannot be detected. Loss of a
previously readable monitored input also aborts capture. No channel identity
or minimum pump speed is assumed.

All load profiles refuse root and check available logical CPUs. Idle peak and
starting Tdie must be below 50 °C. A first peak at or above 65 °C prevents
escalation in the short profile. A Tdie error, a lost monitoring heartbeat or
the profile's stop temperature terminates load. These are tool policies.
After a stop let the machine cool and inspect the cause before retrying.

Tdie safety checks run about four times a second in the supervisor and separately
in each worker. The Tdie summary can capture a higher peak than the one-second
snapshots. Compare results with similar room temperature and background activity.
A rising temperature at the end of a phase means equilibrium may still be ahead.
This Python workload uses scheduler-selected logical CPUs and does not establish
worst-case power or long-term stability.

Run fixture tests with `python3 -B -m unittest discover -s tests -p 'test_thermal.py'`.
