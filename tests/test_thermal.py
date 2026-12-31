"""Fixture-only tests for scripts/audit-thermal.py."""
import contextlib
import csv
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit-thermal.py"
spec = importlib.util.spec_from_file_location("thermal", SCRIPT)
thermal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(thermal)


class ThermalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.chip = root / "hwmon0"
        self.chip.mkdir()
        (self.chip / "name").write_text("k10temp")
        (self.chip / "temp1_label").write_text("Tctl")
        (self.chip / "temp1_input").write_text("52000")
        (self.chip / "temp2_label").write_text("Tdie")
        self.sensor = self.chip / "temp2_input"
        self.sensor.write_text("32000")
        self.output = io.StringIO()
        for ctx in (patch.object(thermal, "HWMON", root),
                    patch.object(thermal.os, "geteuid", return_value=1000),
                    patch.object(thermal.os, "sched_getaffinity", return_value=set(range(8))),
                    contextlib.redirect_stdout(self.output)):
            ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)

    def test_default_reads_fans_without_load(self):
        (self.chip / "fan1_input").write_text("920")
        with patch.object(thermal, "phase") as phase:
            thermal.main([])
            phase.assert_not_called()
        self.assertIn("920 RPM", self.output.getvalue())
        self.assertEqual(thermal.inventory(), [self.sensor])

    def test_no_tctl_fallback(self):
        self.sensor.unlink()
        with self.assertRaises(RuntimeError):
            thermal.main(["--load", "short"])

    def test_multiple_inputs(self):
        (self.chip / "temp1_label").write_text("Tdie")
        with self.assertRaises(RuntimeError):
            thermal.main(["--load", "short"])

    def test_high_or_invalid_temperature(self):
        for value in ("75000", "0", "bad"):
            self.sensor.write_text(value)
            with self.assertRaises((ValueError, RuntimeError)):
                thermal.measure(self.sensor)

    def test_missing_sensor(self):
        self.sensor.unlink()
        with self.assertRaises(OSError):
            thermal.measure(self.sensor)

    def test_root_refused(self):
        with patch.object(thermal.os, "geteuid", return_value=0), self.assertRaises(RuntimeError):
            thermal.main(["--load", "short"])

    def test_insufficient_cpus(self):
        with patch.object(thermal.os, "sched_getaffinity", return_value={0}), self.assertRaises(RuntimeError):
            thermal.main(["--load", "eight"])

    def test_warm_start(self):
        self.sensor.write_text("50000")
        with self.assertRaises(RuntimeError):
            thermal.phase(self.sensor, "Load", 1, 1)

    def test_skip_escalation(self):
        with patch.object(thermal, "phase", side_effect=[30, 65, 34]) as phase:
            with self.assertRaises(RuntimeError):
                thermal.main(["--load", "short"])
            self.assertEqual([call.args[-1] for call in phase.call_args_list], [0, 1, 0])

    def test_eight_profile(self):
        with patch.object(thermal, "phase", side_effect=[32, 54, 35]) as phase:
            thermal.main(["--load", "eight"])
            self.assertEqual([call.args[-1] for call in phase.call_args_list], [0, 8, 0])

    def test_watch_is_passive_and_exclusive(self):
        target = self.chip.parent / "watch.csv"
        (self.chip / "pwm1").write_text("123")
        (self.chip / "pwm1_enable").write_text("5")
        (self.chip / "fan2_input").write_text("0")
        with patch.object(thermal, "phase") as phase, patch.object(
            thermal.time, "monotonic", side_effect=[0, 0, 0, 1]
        ), patch.object(thermal.time, "sleep"):
            thermal.main(["--watch", "1", "--csv", str(target)])
            phase.assert_not_called()
        with target.open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["pwm1"], "123")
        self.assertEqual(rows[1]["fan2"], "0")
        self.assertEqual(rows[0]["Tdie"], "32.0")
        self.assertNotIn("pwm1_enable", rows[0])
        self.assertEqual(target.stat().st_mode & 0o077, 0)
        before = target.read_bytes()
        with self.assertRaises(FileExistsError):
            thermal.main(["--watch", "1", "--csv", str(target)])
        self.assertEqual(target.read_bytes(), before)

    def test_new_profile(self):
        with patch.object(thermal, "phase", side_effect=[32, 54, 35]) as phase:
            thermal.main(["--load", "four"])
            calls = phase.call_args_list
            self.assertEqual([c.args[2:] for c in calls], [(30, 0), (90, 4), (120, 0)])
            self.assertTrue(all(c.kwargs["limit"] == 70 for c in calls))
            self.assertTrue(all(c.kwargs["recorder"].guard for c in calls))

    def test_duplicate_channels_and_safe_headers(self):
        other = self.chip.parent / "hwmon1"
        other.mkdir()
        (other / "name").write_text("other")
        for dev in [other, self.chip]:
            (dev / "fan1_input").write_text("1100")
        (other / "temp3_label").write_text("=unsafe")
        (other / "temp3_input").write_text("44000")
        channels = thermal.channels()
        self.assertEqual(len(channels), 5)
        self.assertEqual(channels["temp3"][1], 1000)
        self.assertIn("hwmon1_fan1_input", channels)

    def test_loss_of_previously_active_rpm(self):
        fan = self.chip / "fan4_input"
        fan.write_text("0")
        rec = thermal.Recorder(thermal.channels(), guard=True)
        rec.sample("Idle", 0)
        fan.write_text("1400")
        rec.sample("Idle", 1)
        rec.summary()
        fan.write_text("0")
        with self.assertRaisesRegex(RuntimeError, "Lost RPM"):
            rec.sample("Load-4", 0)

    def test_temperature_and_sensor_loss(self):
        rec = thermal.Recorder(thermal.channels(), guard=True)
        self.sensor.write_text("70000")
        with self.assertRaises(RuntimeError):
            rec.sample("Load-4", 0, sensor=self.sensor, limit=70)
        self.sensor.unlink()
        with self.assertRaises(OSError):
            rec.sample("Load-4", 1)

    def test_csv_cli_requires_explicit_mode(self):
        for args in (["--csv", "x"], ["--watch", "0"], ["--watch", "1", "--load", "four"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                thermal.main(args)

    def test_csv_does_not_follow_symlink(self):
        link = self.chip.parent / "capture"
        link.symlink_to(self.sensor)
        with self.assertRaises(FileExistsError):
            with thermal.output_file(link):
                self.fail("unexpected overwrite")
        self.assertEqual(self.sensor.read_text(), "32000")

    def test_idle_limit_before_workers(self):
        self.sensor.write_text("50000")
        with patch.dict(thermal.PROFILES, {"four": (("Idle", 0, 0), ("Load-4", 1, 4))}):
            with self.assertRaisesRegex(RuntimeError, "Idle temperature"):
                thermal.main(["--load", "four"])
