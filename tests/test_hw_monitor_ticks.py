# Central RGB - control all your PC's RGB lighting, fans and system monitoring from one app.
# Copyright (C) 2026 steven-t0764
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY; see the
# GNU General Public License for more details: <https://www.gnu.org/licenses/>.
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Monitor tick cost: slow extras (process count, CPU clock, disk usage) refresh on a slower cadence,
while the live readings stay per tick, and snapshot() keeps its shape.

LibreHardwareMonitor reads: drives, network, PSU and RAM are asked for new readings only every
SLOW_HW_INTERVAL seconds (their last readings are reused in between), while CPU, GPU, motherboard / fan chips
and anything with a fan control in it are read fresh every time, so the fan rules see every new temperature.

Run from the repo root:  python -m unittest discover tests
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hw_monitor as hwm  # noqa: E402


class FakeSettings(dict):
    def __init__(self):
        super().__init__()
        self.data = {}


def fake_psutil(clock):
    p = mock.MagicMock()
    p.cpu_percent.side_effect = lambda interval=None, percpu=False: [10.0, 20.0] if percpu else 15.0
    p.virtual_memory.return_value = SimpleNamespace(used=4 * 2**30, total=16 * 2**30, percent=25.0)
    p.cpu_freq.return_value = SimpleNamespace(current=3600.0)
    p.net_io_counters.return_value = SimpleNamespace(bytes_recv=1000, bytes_sent=500)
    p.disk_io_counters.return_value = SimpleNamespace(read_bytes=10, write_bytes=20)
    p.disk_partitions.return_value = [SimpleNamespace(mountpoint="C:\\", opts="rw", fstype="NTFS")]
    p.disk_usage.return_value = SimpleNamespace(total=100 * 2**30, used=40 * 2**30, percent=40.0)
    p.boot_time.return_value = 0.0
    p.pids.return_value = list(range(123))
    return p


class TickCostTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.ps = fake_psutil(self.now)
        for patcher in (mock.patch.object(hwm, "psutil", self.ps),
                        mock.patch.object(hwm.time, "time", lambda: self.now[0])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.mon = hwm.HardwareMonitor(lambda *_: None, FakeSettings(), backend=None)

    def tick(self, n, step=1.0):
        for _ in range(n):
            self.mon._tick()
            self.now[0] += step

    def test_pids_only_once_per_slow_interval(self):
        self.tick(5)                       # t = 0..4 s
        self.assertEqual(self.ps.pids.call_count, 1)
        self.tick(5)                       # t = 5..9 s
        self.assertEqual(self.ps.pids.call_count, 2)
        self.assertLessEqual(self.ps.cpu_freq.call_count, 2)
        self.assertLessEqual(self.ps.disk_usage.call_count, 2)

    def test_last_slow_value_is_reused_between_refreshes(self):
        self.tick(1)
        self.ps.pids.return_value = list(range(500))
        self.tick(2)
        self.assertEqual(self.mon.snapshot()["metrics"]["procs"], 123)
        self.tick(3)                       # crosses the slow interval
        self.assertEqual(self.mon.snapshot()["metrics"]["procs"], 500)

    def test_live_readings_still_update_every_tick(self):
        self.ps.cpu_percent.side_effect = None
        self.ps.cpu_percent.return_value = 11.0
        self.tick(1)
        self.ps.cpu_percent.return_value = 77.0
        self.tick(1)
        snap = self.mon.snapshot()
        self.assertEqual(snap["metrics"]["cpu_load"], 77.0)
        self.assertEqual(list(snap["hist"]["cpu_load"]), [11.0, 77.0])

    def test_snapshot_shape(self):
        self.tick(3)
        snap = self.mon.snapshot()
        self.assertEqual(set(snap), {"status", "msg", "sensors", "fans", "metrics", "hist",
                                     "profile", "curve", "manual", "fan_report"})
        m = snap["metrics"]
        for key in ("cpu_load", "cores", "ram_used", "ram_total", "ram_pct", "cpu_clock", "net_down",
                    "net_up", "disks", "uptime", "procs"):
            self.assertIn(key, m)
        self.assertEqual(m["cpu_clock"], 3600.0)
        self.assertEqual(m["disks"], [("C:\\", 40.0, 100.0, 40.0)])
        self.assertEqual(snap["profile"], "Auto")
        self.assertEqual(snap["sensors"], [])
        self.assertEqual(snap["fans"], {})
        self.assertEqual(len(snap["hist"]["cpu_load"]), 3)

    def test_snapshot_is_a_copy(self):
        self.tick(2)
        snap = self.mon.snapshot()
        snap["hist"]["cpu_load"].append(-1)
        snap["metrics"]["procs"] = -1
        again = self.mon.snapshot()
        self.assertNotIn(-1, again["hist"]["cpu_load"])
        self.assertEqual(again["metrics"]["procs"], 123)


class FakeSensor:
    def __init__(self, ident, stype, name, value, control=None):
        self.Identifier, self.SensorType, self.Name, self.Value = ident, stype, name, value
        self.Min = self.Max = value
        self.Control = control


class FakeHardware:
    """Stands in for a LibreHardwareMonitor IHardware: counts Update() calls and bumps its readings."""

    def __init__(self, ident, hw_type, name, sensors, sub=()):
        self.Identifier, self.HardwareType, self.Name = ident, hw_type, name
        self.Sensors, self.SubHardware = sensors, list(sub)
        self.updates = 0

    def Update(self):
        self.updates += 1
        for s in self.Sensors:
            if s.Value is not None and s.SensorType != "Control":
                s.Value += 1.0


class LhmSlowHardware(unittest.TestCase):
    def setUp(self):
        self.cpu = FakeHardware("/cpu/0", "Cpu", "CPU", [FakeSensor("/cpu/0/t/0", "Temperature", "CPU Package", 50.0)])
        self.gpu = FakeHardware("/gpu/0", "GpuNvidia", "GPU", [FakeSensor("/gpu/0/t/0", "Temperature", "GPU Core", 40.0)])
        chip = FakeHardware("/lpc/0", "SuperIO", "Fan chip",
                            [FakeSensor("/lpc/0/fan/0", "Fan", "Fan #1", 900.0),
                             FakeSensor("/lpc/0/control/0", "Control", "Fan #1", 50.0, control=object())])
        self.board = FakeHardware("/mb", "Motherboard", "Board", [], sub=[chip])
        self.chip = chip
        self.disk = FakeHardware("/nvme/0", "Storage", "SSD", [FakeSensor("/nvme/0/t/0", "Temperature", "Temp", 30.0)])
        self.net = FakeHardware("/nic/0", "Network", "Ethernet", [FakeSensor("/nic/0/l/0", "Load", "Use", 1.0)])
        self.psu_fan = FakeHardware("/psu/0", "Psu", "PSU",
                                    [FakeSensor("/psu/0/control/0", "Control", "PSU fan", 40.0, control=object())])
        self.b = hwm.LHMBackend(log=lambda *a: None)
        self.b.computer = SimpleNamespace(Hardware=[self.cpu, self.gpu, self.board, self.disk, self.net, self.psu_fan])
        self.clock = [1000.0]

    def read(self):
        with mock.patch.object(hwm.time, "monotonic", lambda: self.clock[0]):
            return self.b.read()

    def value(self, rows, sid):
        return next(r["value"] for r in rows if r["id"] == sid)

    def test_fan_hardware_is_read_every_time(self):
        for _ in range(5):
            self.read()
            self.clock[0] += 1.0
        self.assertEqual((self.cpu.updates, self.gpu.updates, self.board.updates, self.chip.updates), (5, 5, 5, 5))

    def test_new_cpu_temperature_every_read(self):
        temps = []
        for _ in range(3):
            temps.append(self.value(self.read(), "/cpu/0/t/0"))
            self.clock[0] += 1.0
        self.assertEqual(temps, [51.0, 52.0, 53.0])

    def test_drives_and_network_only_every_slow_interval(self):
        for _ in range(int(hwm.SLOW_HW_INTERVAL) * 2):           # 10 reads, one a second
            rows = self.read()
            self.clock[0] += 1.0
        self.assertEqual(self.disk.updates, 2)
        self.assertEqual(self.net.updates, 2)
        self.assertIn("/nvme/0/t/0", {r["id"] for r in rows})       # still listed between refreshes

    def test_reused_readings_keep_their_values_and_shape(self):
        first = self.read()
        self.clock[0] += 1.0
        second = self.read()
        self.assertEqual([r["id"] for r in first], [r["id"] for r in second])
        self.assertEqual(self.value(second, "/nvme/0/t/0"), self.value(first, "/nvme/0/t/0"))
        second[[r["id"] for r in second].index("/nvme/0/t/0")]["value"] = -1   # a caller changing its copy
        self.clock[0] += 1.0
        self.assertEqual(self.value(self.read(), "/nvme/0/t/0"), 31.0)

    def test_hardware_with_a_fan_control_is_never_left_stale(self):
        for _ in range(4):
            self.read()
            self.clock[0] += 1.0
        self.assertEqual(self.psu_fan.updates, 4)
        self.assertIn("/psu/0/control/0", self.b.controls)
        self.assertIn("/lpc/0/control/0", self.b.controls)

    def test_fan_check_hardware_list_keeps_reused_hardware(self):
        first = self.read()
        self.clock[0] += 1.0
        self.read()                                                  # drives and network come from the cache here
        names = [h["name"] for h in self.b.hardware()]
        self.assertEqual(names, ["CPU", "GPU", "Board", "SSD", "Ethernet", "PSU"])
        board = next(h for h in self.b.hardware() if h["name"] == "Board")
        self.assertEqual(board["subs"], [{"name": "Fan chip", "type": "SuperIO"}])
        self.assertTrue(first)


    def test_hardware_list_keeps_cached_hardware(self):
        """The fan check's hardware list stays the same between slow refreshes, cached drives included."""
        self.read()
        first = self.b.hardware()
        self.clock[0] += 1.0
        self.read()
        second = self.b.hardware()
        self.assertEqual(first, second)
        self.assertIn("SSD", [h["name"] for h in second])
        self.assertEqual([s["name"] for h in second if h["name"] == "Board" for s in h["subs"]], ["Fan chip"])

if __name__ == "__main__":
    unittest.main()
