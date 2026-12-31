"""Fixture-only tests for scripts/audit-thermal.py."""
import contextlib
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
