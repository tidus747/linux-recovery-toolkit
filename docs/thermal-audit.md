# Thermal diagnostics

Run `python3 scripts/audit-thermal.py` on Linux with Python 3.9 or later.
The default action reads temperatures and fan speeds exposed through hwmon.
An absent RPM channel means the kernel has no reading to show. The tool cannot
identify a pump from RPM alone. It never writes to sysfs, changes fan settings,
loads drivers, modifies firmware or saves reports.

## Optional supervised CPU load

These profiles require one readable AMD k10temp sensor labelled Tdie. Tctl can
include an offset and is never substituted. Check the processor and cooler
specifications before testing. Skip load if cooling is suspect, idle temperature
keeps rising, or the system is unstable. Save your work, pause background jobs
and use a local terminal as an ordinary user. Watch the entire run. Press Ctrl+C
if you hear unusual noise or see unexpected behaviour. Load temporarily increases
power use, temperature and fan noise. Software checks cannot prevent overshoot.

1. Run `python3 scripts/audit-thermal.py --load short`. This measures idle for
   30 seconds, runs one worker for 60 seconds, pauses for 60 seconds, then runs
   four workers for 90 seconds and watches recovery for 120 seconds.
2. Review the summaries. Only consider increasing the load if both peaks stayed
   below 65 °C, the CPU cooled close to baseline, and the system stayed stable.
3. In a separate session, `python3 scripts/audit-thermal.py --load eight` measures
   idle for 30 seconds, runs eight workers for 180 seconds and observes recovery
   for 180 seconds. This profile does not read or verify earlier results.

Each profile checks the CPU affinity mask and refuses root. The initial idle peak
and each load's starting Tdie must be below 50 °C. A first peak at or above 65 °C
suppresses escalation within the short profile. A reading at or above 75 °C,
a sensor error or a lost monitoring heartbeat stops the load. These are conservative
policy thresholds for this tool. Check your hardware's limits independently.
After a stop let the machine cool, inspect the cause and avoid repeating blindly.

The supervisor samples about four times per second. It prints progress every
ten seconds and reports the initial, mean, peak and last temperatures in °C.
The peak includes samples between progress lines. Compare runs with similar room
temperature and background activity. A rising temperature at the end of a phase
means equilibrium may still be ahead. This Python workload uses scheduler-selected
logical CPUs and does not establish worst-case power or long-term stability.

Run the fixture tests with `python3 -B -m unittest discover -s tests -p 'test_thermal.py'`.
