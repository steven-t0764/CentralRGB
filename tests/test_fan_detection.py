# Central RGB - control all your PC's RGB lighting, fans and system monitoring from one app.
# Copyright (C) 2026 steven-t0764
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY; see the
# GNU General Public License for more details: <https://www.gnu.org/licenses/>.
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Finding CPU and case fans, and saying why when they aren't found:
  - each speed control gets its own header's RPM (LHM's header number, then the name), never a neighbour's
  - fans LHM can read but not set are listed read-only and never driven (safety rules untouched)
  - the fan check names the cause: no administrator, no PawnIO, fan chip not found (with other fan
    programs running), chip with no fan speeds, read-only headers; nothing when the fans are controllable
  - an old (or unknown-age) downloaded LibreHardwareMonitor is replaced, but not again for a day after a
    failed try
  - the helper process passes LHM's version and hardware list through

Run from the repo root:  python -m unittest discover tests
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hw_monitor as hwm  # noqa: E402
from fake_lhm import FakeLHM  # noqa: E402

OWNER_BOARD, OWNER_CHIP = "MSI B550-A PRO (MS-7C56)", "Nuvoton NCT6687D"
_patches = []


def setUpModule():
    # The monitor's fan check asks Windows about admin rights, PawnIO and running programs. Pin the answers
    # so the tests mean the same on a CI runner (no PawnIO there) as anywhere else.
    from unittest import mock
    _patches[:] = [mock.patch.object(hwm.eng, "is_admin", lambda: True),
                   mock.patch.object(hwm.eng, "pawnio_installed", lambda: True),
                   mock.patch.object(hwm, "running_fan_apps", lambda: [])]
    for p in _patches:
        p.start()


def tearDownModule():
    for p in _patches:
        p.stop()


class _Settings:
    def __init__(self):
        self.data = {}

    def __setitem__(self, k, v):
        self.data[k] = v


def _monitor(board="control", profile="Balanced", log=None):
    backend = FakeLHM(board=board, board_name=OWNER_BOARD, chip_name=OWNER_CHIP)
    m = hwm.HardwareMonitor(log or (lambda *a, **k: None), _Settings(), backend=backend)
    m.backend.open()
    m.profile = profile
    m.backend.cpu_temp, m.backend.gpu_temp = 60.0, 55.0
    return m


def _sensor(sid, stype, name, value=1000.0):
    return {"id": sid, "hw": OWNER_BOARD, "sub": OWNER_CHIP, "hw_type": "SuperIO", "type": stype,
            "name": name, "value": value, "min": None, "max": None}


class Pairing(unittest.TestCase):
    def test_header_number_beats_order(self):
        # LHM only lists a fan's RPM once it spins: fan #1 is missing, so going by order would give
        # control #1 the RPM of fan #2.
        base = "/lpc/nct6687d/0"
        rpms = [_sensor(f"{base}/fan/2", "Fan", "System Fan #1", 900), _sensor(f"{base}/fan/3", "Fan", "System Fan #2", 950)]
        ctrls = [_sensor(f"{base}/control/{i}", "Control", n, 50) for i, n in
                 ((1, "CPU Fan"), (2, "System Fan #1"), (3, "System Fan #2"))]
        pairs, left = hwm.pair_fans(rpms, ctrls)
        self.assertIsNone(pairs[f"{base}/control/1"])
        self.assertEqual(pairs[f"{base}/control/2"]["value"], 900)
        self.assertEqual(pairs[f"{base}/control/3"]["value"], 950)
        self.assertEqual(left, [])

    def test_generic_names_match(self):
        rpms = [_sensor("/x/fan-a", "Fan", "Fan #1"), _sensor("/x/fan-b", "Fan", "Fan #2", 700)]
        ctrls = [_sensor("/x/ctl-b", "Control", "Fan Control #2")]
        pairs, left = hwm.pair_fans(rpms, ctrls)
        self.assertEqual(pairs["/x/ctl-b"]["value"], 700)
        self.assertEqual([r["name"] for r in left], ["Fan #1"])

    def test_fan_without_control_is_left_over(self):
        base = "/lpc/nct6687d/0"
        rpms = [_sensor(f"{base}/fan/1", "Fan", "CPU Fan"), _sensor(f"{base}/fan/4", "Fan", "Pump Fan")]
        ctrls = [_sensor(f"{base}/control/1", "Control", "CPU Fan")]
        pairs, left = hwm.pair_fans(rpms, ctrls)
        self.assertEqual(pairs[f"{base}/control/1"]["name"], "CPU Fan")
        self.assertEqual([r["name"] for r in left], ["Pump Fan"])


class ReadOnlyFans(unittest.TestCase):
    def test_board_fans_listed_read_only(self):
        m = _monitor("readonly")
        m._tick()
        names = {f["name"]: f for f in m.fans.values()}
        for n in ("CPU Fan", "AIO Pump", "Chassis Fan 1", "Chassis Fan 2"):
            self.assertIn(n, names)
            self.assertTrue(names[n]["readonly"], n)
            self.assertIsNotNone(names[n]["rpm"], n)
        self.assertFalse(names["GPU Fan 1"].get("readonly"))

    def test_read_only_fans_are_never_driven(self):
        m = _monitor("readonly", profile="Max")
        m._tick()
        ro = [fid for fid, f in m.fans.items() if f.get("readonly")]
        m.manual = {fid: 30.0 for fid in ro}
        m.backend.cpu_temp = hwm.EMERGENCY_TEMP + 5
        for _ in range(3):
            m._tick()
        self.assertTrue(ro)
        self.assertFalse(set(ro) & m.backend.software)
        self.assertTrue(m.fans[next(f for f in m.fans if not m.fans[f].get("readonly"))]["controlled"])
        m._restore_all()
        self.assertFalse(m.backend.software)

    def test_snapshot_carries_the_report(self):
        m = _monitor("readonly")
        m._tick()
        rep = m.snapshot()["fan_report"]
        self.assertEqual(rep["chips"], [OWNER_CHIP])
        self.assertEqual(rep["board_controls"], 0)
        self.assertEqual(rep["readonly"], 4)
        self.assertIn("read-only", " ".join(rep["reasons"]))


class FanCheck(unittest.TestCase):
    def _report(self, board, **kw):
        m = _monitor(board)
        m._tick()
        kw.setdefault("lhm_version", "v0.9.6")
        return hwm.fan_report(m.sensors, m.fans, m.backend.hardware(), **kw)

    def test_all_good_has_no_reasons(self):
        rep = self._report("control")
        self.assertEqual(rep["reasons"], [])
        self.assertEqual(rep["board"], OWNER_BOARD)
        self.assertEqual(rep["board_controls"], 4)

    def test_chip_not_found(self):
        rep = self._report("nochip", fan_apps=["MSI Center"])
        self.assertEqual(rep["chips"], [])
        text = " ".join(rep["reasons"])
        self.assertIn(OWNER_BOARD, text)
        self.assertIn("v0.9.6", text)
        self.assertIn("MSI Center", text)
        self.assertIn("fan chip not found", rep["summary"])

    def test_no_admin_and_no_pawnio_come_first(self):
        rep = self._report("nochip", admin=False, pawnio=False)
        self.assertIn("administrator", rep["reasons"][0])
        self.assertIn("PawnIO", rep["reasons"][1])
        self.assertEqual(len(rep["reasons"]), 2)     # the chip message would only repeat the cause

    def test_chip_without_fan_speeds(self):
        rep = self._report("nofans")
        self.assertIn("reports no fan speeds", " ".join(rep["reasons"]))
        self.assertIn(OWNER_CHIP, " ".join(rep["reasons"]))

    def test_check_logged_once_per_fan_list(self):
        lines = []
        m = _monitor("nochip", log=lines.append)
        for _ in range(3):
            m._tick()
        checks = [ln for ln in lines if ln.startswith("Fan check:")]
        self.assertEqual(len(checks), 1)
        self.assertIn("not the chip", checks[0])


class LhmUpdate(unittest.TestCase):
    def test_rules(self):
        now = 1_000_000.0
        self.assertTrue(hwm.lhm_needs_update(None, now=now))                   # downloaded before the note
        self.assertTrue(hwm.lhm_needs_update("v0.9.4\nurl", now=now))
        self.assertFalse(hwm.lhm_needs_update("v0.9.6\nurl", now=now))
        self.assertFalse(hwm.lhm_needs_update("v0.10.0", now=now))
        self.assertFalse(hwm.lhm_needs_update(None, failed_at=now - 3600, now=now))   # tried an hour ago
        self.assertTrue(hwm.lhm_needs_update(None, failed_at=now - 2 * 86400, now=now))

    def test_old_copy_replaced_and_noted(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        lhm = tmp / "LHM"
        lhm.mkdir()
        (lhm / "LibreHardwareMonitorLib.dll").write_text("old")
        b = hwm.LHMBackend(lambda *a: None)
        b.lhm_dir = lambda: lhm
        b._find_dll = lambda: next(lhm.rglob("LibreHardwareMonitorLib.dll"), None)

        def download():
            (lhm / "LibreHardwareMonitorLib.dll").write_text("new")
            (lhm / hwm.LHM_MARKER).write_text("v0.9.6\nurl\n")
        b._download = download
        dll = b._update_if_old(lhm / "LibreHardwareMonitorLib.dll")
        self.assertEqual(dll.read_text(), "new")
        self.assertEqual(b._read_marker().split()[0], "v0.9.6")

        def offline():
            raise OSError("offline")
        b._download = offline
        (lhm / hwm.LHM_MARKER).write_text("v0.9.4\n")
        dll = b._update_if_old(lhm / "LibreHardwareMonitorLib.dll")
        self.assertEqual(dll.read_text(), "new")                              # kept the copy it had
        self.assertTrue((tmp / hwm.LHM_RETRY_FILE).is_file())


WORKER = """
import sys
sys.path[:0] = [{root!r}, {tests!r}]
import hw_monitor
from fake_lhm import FakeLHM
hw_monitor.sensor_worker(FakeLHM(board="nochip"))
"""


class HelperProcess(unittest.TestCase):
    def test_version_and_hardware_pass_through(self):
        code = WORKER.format(root=str(ROOT), tests=str(ROOT / "tests"))
        b = hwm.ProcBackend(lambda *a: None, cmd=[sys.executable, "-c", code])
        b.open()
        try:
            self.assertEqual(b.version, "v0.9.6")
            b.read()
            board = next(h for h in b.hardware() if h["type"] == "Motherboard")
            self.assertEqual(board["subs"], [])
        finally:
            b.close()


if __name__ == "__main__":
    unittest.main()
