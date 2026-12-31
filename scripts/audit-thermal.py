#!/usr/bin/env python3
"""Read Linux hwmon temperatures and fan speeds. CPU load requires explicit opt-in."""
import argparse
import multiprocessing as mp
import os
from pathlib import Path
import signal
from statistics import mean
import sys
import time

HWMON = Path("/sys/class/hwmon")
# Test policy only. These values do not describe hardware limits.
STOP = 75
START = 50
ADVANCE = 65
PROFILES = {
    "short": (("Idle", 30, 0), ("Load-1", 60, 1), ("Pause", 60, 0),
              ("Load-4", 90, 4), ("Recovery", 120, 0)),
    "eight": (("Idle", 30, 0), ("Load-8", 180, 8), ("Recovery", 180, 0)),
}


def inventory():
    """Only pair a Tdie label with its own k10temp input."""
    candidates = []
    for chip in sorted(HWMON.glob("hwmon*")):
        name = (chip / "name").read_text().strip()
        print(f"{chip.name} · {name}")
        for path in sorted(chip.glob("*_input")):
            key = path.name.split("_")[0]
            if not key.startswith(("fan", "temp")):
                continue
            label_file = chip / (key + "_label")
            try:
                label = label_file.read_text().strip() if label_file.exists() else key
                value = int(path.read_text())
            except (OSError, ValueError):
                print(f"  {key} unavailable")
                if name == "k10temp" and key.startswith("temp"):
                    raise RuntimeError("Cannot verify all k10temp readings.")
                continue
            reading = f"{value} RPM" if key.startswith("fan") else f"{value/1000:.1f} °C"
            print(f"  {label} {reading}")
            if name == "k10temp" and key.startswith("temp") and label == "Tdie":
                candidates.append(path)
    return candidates


def measure(sensor):
    value = int(sensor.read_text()) / 1000
    if not 5 <= value <= 125:
        raise RuntimeError(f"Invalid Tdie reading ({value:.1f} °C).")
    if value >= STOP:
        raise RuntimeError(f"Tdie {value:.1f} °C reached the {STOP} °C stop threshold.")
    return value


def worker(sensor, parent, deadline, pulse):
    # Every process checks the sensor even if the supervisor stalls or exits.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    os.nice(5)
    x = 1.0
    while time.monotonic() < deadline:
        if os.getppid() != parent or time.monotonic() - pulse.value > 2:
            sys.exit(3)
        try:
            measure(sensor)
        except (ValueError, OSError, RuntimeError) as error:
            print(f"Worker stopped · {error}", file=sys.stderr, flush=True)
            sys.exit(4)
        until = min(deadline, time.monotonic() + 0.20)
        while time.monotonic() < until:
            for _ in range(2500):
                x = 3.91 * x * (1.0 - x) + 0.000001


def phase(sensor, name, seconds, count):
    print(f"\n{name} · {seconds} s · {count} workers", flush=True)
    first = measure(sensor)
    if count and first >= START:
        raise RuntimeError(f"Tdie {first:.1f} °C too high to start a load.")
    samples = [first]
    start = time.monotonic()
    deadline = start + seconds
    report_at = start + 10
    children = []
    ctx = mp.get_context("fork")
    pulse = ctx.RawValue("d", start)
    try:
        for _ in range(count):
            child = ctx.Process(target=worker, args=(sensor, os.getpid(), deadline, pulse),
                                daemon=True)
            child.start()
            children.append(child)
        while time.monotonic() < deadline:
            value = measure(sensor)
            now = time.monotonic()
            if count and now - pulse.value > 2:
                raise RuntimeError("Monitoring stalled.")
            pulse.value = now
            samples.append(value)
            if any(child.exitcode not in (None, 0) for child in children):
                raise RuntimeError("A worker stopped early.")
            if now >= report_at:
                print(f"{now-start:5.0f} s · Tdie {value:.1f} °C", flush=True)
                report_at += 10
            time.sleep(min(0.25, max(0, deadline - now)))
        for child in children:
            child.join(0.5)
            if child.exitcode != 0:
                raise RuntimeError("Worker did not finish normally.")
        samples.append(measure(sensor))
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
        for child in children:
            child.join(0.5)
            if child.is_alive():
                child.kill()
                child.join()
    print(f"SUMMARY {name} · Tdie start {first:.1f} · mean {mean(samples):.1f} · "
          f"peak {max(samples):.1f} · end {samples[-1]:.1f} °C", flush=True)
    return max(samples)


def cancel(signum, frame):
    raise KeyboardInterrupt


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--load", choices=PROFILES,
                        help="Supervised CPU load. Run short before considering eight.")
    profile = parser.parse_args(args).load
    candidates = inventory()
    if not profile:
        if not candidates:
            print("No k10temp Tdie input detected. Load profiles unavailable.")
        return
    if os.geteuid() == 0:
        raise RuntimeError("Run as an ordinary user without sudo.")
    if len(candidates) != 1:
        raise RuntimeError("Load requires exactly one k10temp Tdie input.")
    plan = PROFILES[profile]
    if len(os.sched_getaffinity(0)) < max(step[2] for step in plan):
        raise RuntimeError("Insufficient logical CPUs available for this profile.")
    print(f"Supervise this test. Ctrl+C cancels. Stop at Tdie {STOP} °C.")
    previous_peak = 0
    for name, seconds, count in plan:
        if count and previous_peak >= ADVANCE:
            raise RuntimeError("Previous load reached the escalation limit.")
        peak = phase(candidates[0], name, seconds, count)
        if name == "Idle" and peak >= START:
            raise RuntimeError("Idle temperature too high to begin.")
        if count:
            previous_peak = peak
    print("Completed. Review peak, trend and recovery before further testing.")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGHUP, cancel)
    try:
        main()
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        sys.exit(130)
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(f"Stopped · {exc}")
