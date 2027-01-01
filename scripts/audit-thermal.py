#!/usr/bin/env python3
"""Read Linux hwmon temperatures and fan speeds. CPU load requires explicit opt-in."""
import argparse
from contextlib import contextmanager
import csv
import multiprocessing as mp
import os
from pathlib import Path
import re
import signal
from statistics import mean, median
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
    "four": (("Idle", 30, 0), ("Load-4", 90, 4), ("Recovery", 120, 0)),
    "eight": (("Idle", 30, 0), ("Load-8", 180, 8), ("Recovery", 180, 0)),
}


def inventory():
    """Only pair a Tdie label with its own k10temp input."""
    candidates = []
    for chip in sorted(HWMON.glob("hwmon*")):
        name = (chip / "name").read_text().strip()
        print(f"{chip.name} · {name}")
        for pwm in sorted(chip.glob("pwm[0-9]*")):
            if re.fullmatch(r"pwm[0-9]+", pwm.name):
                try:
                    print(f"  {pwm.name} {int(pwm.read_text())}/255")
                except (OSError, ValueError):
                    print(f"  {pwm.name} unavailable")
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


def channels():
    """Discover readable channels. Keep distinct chips separate in CSV headers."""
    found = {}
    for chip in sorted(HWMON.glob("hwmon*")):
        for path in sorted(chip.iterdir()):
            if not re.fullmatch(r"(?:(?:fan|temp)[0-9]+_input|pwm[0-9]+)", path.name):
                continue
            key = path.name.split("_")[0]
            is_temp = key.startswith("temp")
            try:
                int(path.read_text())
                label_file = chip / (key + "_label")
                if is_temp and label_file.exists():
                    key = label_file.read_text().strip()
            except (OSError, ValueError):
                print(f"Skipping unavailable {chip.name}/{path.name}", file=sys.stderr)
                continue
            # Keep headers unambiguous and safe for spreadsheet import.
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", key) or key in ("phase", "seconds"):
                key = path.name.split("_")[0]
            if key in found:
                key = f"{chip.name}_{path.name}"
                while key in found:
                    key += "_"
            found[key] = (path, 1000 if is_temp else 1)
    if not found:
        raise RuntimeError("No readable hwmon channels.")
    return found


@contextmanager
def output_file(path):
    if path is None:
        yield None
        return
    # Exclusive creation also rejects existing symlinks. Never truncate a report.
    with open(path, "x", encoding="utf-8", newline="",
              opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        yield csv.writer(stream)


class Recorder:
    """Sample each channel at about 1 Hz, independently of faster CPU checks."""

    def __init__(self, inputs, writer=None, guard=False):
        self.inputs = inputs
        self.writer = writer
        self.guard = guard
        self.active = set()
        self.rows = []
        self.next_at = 0
        if writer:
            writer.writerow(["phase", "seconds", *inputs])

    def sample(self, phase_name, elapsed, final=False, *, sensor=None, limit=STOP):
        if elapsed < self.next_at and not final:
            return
        row = {}
        for key, (path, scale) in self.inputs.items():
            if path == sensor:
                row[key] = measure(path, limit)
                continue
            value = int(path.read_text())
            row[key] = value / scale if scale != 1 else value
        if self.writer:
            self.writer.writerow([phase_name, round(elapsed, 3), *row.values()])
        if self.guard:
            for key, (path, _) in self.inputs.items():
                if path.name.startswith("fan") and row[key] > 0:
                    self.active.add(key)
            for key in sorted(self.active):
                if row[key] <= 0:
                    raise RuntimeError(f"Lost RPM on {key}. Check cooling before retrying.")
        self.rows.append(row)
        self.next_at = int(elapsed) + 1

    def summary(self):
        print(f"  {len(self.rows)} snapshots · min/median/max · °C, RPM, PWM 0-255")
        for key in self.inputs:
            values = [row[key] for row in self.rows]
            print(f"  {key} {min(values):g}/{median(values):g}/{max(values):g}")
        self.rows.clear()
        self.next_at = 0


def watch(recorder, seconds):
    start = time.monotonic()
    print(f"Observing for {seconds} s without generating load.", flush=True)
    while True:
        elapsed = time.monotonic() - start
        final = elapsed >= seconds
        recorder.sample("Watch", elapsed, final)
        if final:
            break
        time.sleep(max(0, start + min(seconds, recorder.next_at) - time.monotonic()))
    recorder.summary()


def measure(sensor, limit=STOP):
    value = int(sensor.read_text()) / 1000
    if not 5 <= value <= 125:
        raise RuntimeError(f"Invalid Tdie reading ({value:.1f} °C).")
    if value >= limit:
        raise RuntimeError(f"Tdie {value:.1f} °C reached the {limit} °C stop threshold.")
    return value


def worker(sensor, parent, deadline, pulse, limit):
    # Every process checks the sensor even if the supervisor stalls or exits.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    os.nice(5)
    x = 1.0
    while time.monotonic() < deadline:
        if os.getppid() != parent or time.monotonic() - pulse.value > 2:
            sys.exit(3)
        try:
            measure(sensor, limit)
        except (ValueError, OSError, RuntimeError) as error:
            print(f"Worker stopped · {error}", file=sys.stderr, flush=True)
            sys.exit(4)
        until = min(deadline, time.monotonic() + 0.20)
        while time.monotonic() < until:
            for _ in range(2500):
                x = 3.91 * x * (1.0 - x) + 0.000001


def phase(sensor, name, seconds, count, *, limit=STOP, recorder=None):
    print(f"\n{name} · {seconds} s · {count} workers", flush=True)
    first = measure(sensor, limit)
    if count and first >= START:
        raise RuntimeError(f"Tdie {first:.1f} °C too high to start a load.")
    samples = [first]
    if recorder:
        recorder.sample(name, 0, sensor=sensor, limit=limit)
    start = time.monotonic()
    deadline = start + seconds
    report_at = start + 10
    children = []
    ctx = mp.get_context("fork")
    pulse = ctx.RawValue("d", start)
    try:
        for _ in range(count):
            child = ctx.Process(target=worker, args=(sensor, os.getpid(), deadline, pulse, limit),
                                daemon=True)
            child.start()
            children.append(child)
        while time.monotonic() < deadline:
            value = measure(sensor, limit)
            now = time.monotonic()
            if count and now - pulse.value > 2:
                raise RuntimeError("Monitoring stalled.")
            pulse.value = now
            samples.append(value)
            if any(child.exitcode not in (None, 0) for child in children):
                raise RuntimeError("A worker stopped early.")
            if recorder and now < deadline:
                recorder.sample(name, now - start, sensor=sensor, limit=limit)
            if now >= report_at:
                print(f"{now-start:5.0f} s · Tdie {value:.1f} °C", flush=True)
                report_at += 10
            time.sleep(min(0.25, max(0, deadline - now)))
        for child in children:
            child.join(0.5)
            if child.exitcode != 0:
                raise RuntimeError("Worker did not finish normally.")
        samples.append(measure(sensor, limit))
        if recorder:
            recorder.sample(name, time.monotonic() - start, final=True, sensor=sensor, limit=limit)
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
    if recorder:
        recorder.summary()
    return max(samples)


def cancel(signum, frame):
    raise KeyboardInterrupt


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--load", choices=PROFILES, help="Supervised CPU load profile")
    modes.add_argument("--watch", type=int, metavar="SECONDS",
                       help="Record without generating CPU load (1 to 3600 seconds)")
    parser.add_argument("--csv", type=Path, help="New private file for --watch or --load")
    options = parser.parse_args(args)
    profile = options.load
    if options.watch is not None and not 1 <= options.watch <= 3600:
        parser.error("--watch must be between 1 and 3600 seconds")
    if options.csv and not (profile or options.watch):
        parser.error("--csv requires --watch or --load")
    candidates = inventory()
    if options.watch:
        inputs = channels()
        with output_file(options.csv) as writer:
            watch(Recorder(inputs, writer), options.watch)
        return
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
    limit = 70 if profile == "four" else STOP
    print(f"Supervise this test. Ctrl+C cancels. Stop at Tdie {limit} °C.")
    inputs = channels() if options.csv or profile == "four" else None
    with output_file(options.csv) as writer:
        recorder = Recorder(inputs, writer, guard=True) if inputs else None
        previous_peak = 0
        for name, seconds, count in plan:
            if count and previous_peak >= ADVANCE:
                raise RuntimeError("Previous load reached the escalation limit.")
            peak = phase(candidates[0], name, seconds, count, limit=limit, recorder=recorder)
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
