# Central RGB - control all your PC's RGB lighting, fans and system monitoring from one app.
# Copyright (C) 2026 steven-t0764
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY; see the
# GNU General Public License for more details: <https://www.gnu.org/licenses/>.
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Turning one device's lights off, and handing a device to another app (the owner's G915 X to Logitech G HUB):
  - the switch on a device card really turns that device dark while the others keep their lighting, and on
    again brings its lighting back
  - "Another app" stops Central RGB writing to the device, puts it back in its own mode once (unless that was
    OpenRGB's Direct mode), and keeps the device's app: no warning about it and Close them leaves it running
  - switching back to Central RGB lets it control the device again and drops the app from the kept list,
    unless another device handed to the same app still needs it
  - devices switched off before this version count as handed to their app (that's what the owner wanted)
  - handing over also makes OpenRGB itself leave the device alone: the detector that finds it is switched off in
    OpenRGB's config and OpenRGB restarts (2.9.1 only stopped writing, so the G915 X kept its last colours,
    dimmed, and G HUB couldn't take it back); taking it back switches the detector on again

Run from the repo root:  python -m unittest discover tests
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("APPDATA", tempfile.mkdtemp())

from openrgb.utils import DeviceType  # noqa: E402

import fake_openrgb  # noqa: E402
import rgb_engine as eng  # noqa: E402

G915X = ("G915 X LS", DeviceType.KEYBOARD, "Logitech", [("Keyboard", 109)], ("Direct", "Static", "Breathing", "Off"))
PC = fake_openrgb.B550_PC[:2] + [G915X]


def engine():
    fake_openrgb.install(eng, devices=PC)
    e = eng.LightingEngine(lambda *a, **k: None)
    assert e.connect()
    e.set_state(effect="Static", color=(150, 0, 255), brightness=100, speed=50)
    return e


def step(e, n=1):
    with mock.patch.object(eng, "find_conflicts", lambda *a, **k: {}):
        for _ in range(n):
            e.step()


def lit(dev):
    return any((c.red, c.green, c.blue) != (0, 0, 0) for c in dev.colors) or dev.modes[dev.active_mode].name != "Static" \
        or any((c.red, c.green, c.blue) != (0, 0, 0) for c in (dev.modes[dev.active_mode].colors or []))


def kb_of(e):
    return next(d for d in e.client.devices if d.name == "G915 X LS")


class LightsOff(unittest.TestCase):
    def tearDown(self):
        fake_openrgb.install(eng)

    def test_switch_turns_only_that_device_dark(self):
        e = engine()
        step(e)
        kb = kb_of(e)
        others = [d for d in e.client.devices if d is not kb]
        e.set_off({eng.device_key(kb)})
        step(e)
        self.assertFalse(lit(kb))
        self.assertTrue(all(lit(d) for d in others))
        e.set_off(set())                                           # on again
        step(e)
        self.assertTrue(lit(kb))

    def test_off_wins_over_a_device_s_own_lighting(self):
        e = engine()
        kb = kb_of(e)
        e.set_overrides({eng.device_key(kb): {"effect": "Static", "color": (255, 0, 0), "brightness": 100, "speed": 50}})
        e.set_off({eng.device_key(kb)})
        step(e)
        self.assertFalse(lit(kb))


class HandOver(unittest.TestCase):
    def tearDown(self):
        fake_openrgb.install(eng)
        eng.ALLOWED_APPS = set()

    def test_not_written_after_handing_over(self):
        e = engine()
        step(e)
        kb = kb_of(e)
        e.set_excluded({eng.device_key(kb)})
        kb.colors = [fake_openrgb.RGBColor(1, 2, 3)] * len(kb.leds)   # what G HUB shows
        kb.active_mode = kb.modes.index(next(m for m in kb.modes if m.name == "Breathing"))
        e.set_state(effect="Static", color=(0, 255, 0))
        step(e, 3)
        self.assertEqual((kb.colors[0].red, kb.colors[0].green, kb.colors[0].blue), (1, 2, 3))
        self.assertEqual(kb.modes[kb.active_mode].name, "Breathing")

    def test_put_back_in_the_mode_it_was_found_in(self):
        fake_openrgb.install(eng, devices=PC)
        e = eng.LightingEngine(lambda *a, **k: None)
        e.connect()
        kb = kb_of(e)
        kb.active_mode = 2                                          # the keyboard was on its own Breathing
        step(e)                                                     # Central RGB takes it over
        self.assertNotEqual(kb.active_mode, 2)
        e.set_excluded({eng.device_key(kb)})
        step(e)
        self.assertEqual(kb.modes[kb.active_mode].name, "Breathing")
        kb.active_mode = 1
        step(e, 2)                                                  # handed back once, not every frame
        self.assertEqual(kb.active_mode, 1)

    def test_direct_mode_is_not_handed_back(self):
        e = engine()                                                # found in Direct (OpenRGB's own)
        step(e)
        kb = kb_of(e)
        before = kb.active_mode
        with mock.patch.object(kb, "set_mode", side_effect=AssertionError("should not set a mode")):
            e.set_excluded({eng.device_key(kb)})
            step(e)
        self.assertEqual(kb.active_mode, before)

    def test_apps_for_brands(self):
        self.assertEqual(eng.apps_for_device("G915 X LS", "Logitech"), ["Logitech G HUB"])
        self.assertEqual(eng.apps_for_device("G915 X LS"), ["Logitech G HUB"])          # name alone
        self.assertEqual(eng.apps_for_device("Razer Huntsman V2", ""), ["Razer Synapse"])
        self.assertIn("SteelSeries GG", eng.apps_for_device("SteelSeries Aerox 3 Wireless"))
        self.assertEqual(eng.apps_for_device("Generic ARGB strip"), [])

    def test_kept_apps_are_not_reported_or_closed(self):
        procs = [SimpleNamespace(pid=11, info={"name": "lghub.exe", "exe": r"C:\Program Files\LGHUB\lghub.exe"}),
                 SimpleNamespace(pid=12, info={"name": "iCUE.exe", "exe": r"C:\Program Files\Corsair\iCUE.exe"})]
        fake_psutil = SimpleNamespace(process_iter=lambda attrs: iter(procs))
        with mock.patch.dict(sys.modules, {"psutil": fake_psutil}):
            eng.ALLOWED_APPS = {"Logitech G HUB"}
            self.assertEqual(sorted(eng.find_conflicts()), ["Corsair iCUE"])
            self.assertEqual(sorted(eng.find_conflicts(allowed=())), ["Corsair iCUE", "Logitech G HUB"])

    def test_close_them_leaves_kept_apps_running(self):
        closed = []

        class Proc:
            def __init__(self, pid, name):
                self.pid, self.info = pid, {"name": name, "exe": ""}

            def terminate(self):
                closed.append(self.info["name"])

            def wait(self, timeout=None):
                return 0
        procs = [Proc(1, "lghub.exe"), Proc(2, "lghub_agent.exe"), Proc(3, "iCUE.exe")]
        fake_psutil = SimpleNamespace(process_iter=lambda attrs: iter(procs), win_service_iter=lambda: iter([]),
                                      NoSuchProcess=ProcessLookupError, TimeoutExpired=TimeoutError)
        with mock.patch.dict(sys.modules, {"psutil": fake_psutil}), mock.patch.object(eng, "IS_WIN", True), \
                mock.patch.object(eng.time, "sleep", lambda s: None):
            eng.close_conflicts(log=lambda *a: None, allowed={"Logitech G HUB"})
        self.assertEqual(closed, ["iCUE.exe"])


class InTheApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import central_rgb as cr
        cls.cr = cr

    def tearDown(self):
        eng.ALLOWED_APPS = set()

    def stand_in(self, excluded=(), off=(), allowed=()):
        cr = self.cr
        saved = {"excluded": list(excluded), "off_devices": list(off), "allowed_apps": list(allowed)}

        class S(dict):
            data = saved

            def __getitem__(s, k):
                return saved[k]

            def __setitem__(s, k, v):
                saved[k] = v
        logs = []
        app = SimpleNamespace(settings=S(), engine=mock.Mock(), device_cards=[], device_rows=[], connected=True,
                              log=lambda m, *a: logs.append(m), _bg=lambda f: None, q=mock.Mock(),
                              dev_summary=mock.Mock())
        app._apply_exclusions = lambda ex: cr.App._apply_exclusions(app, ex)
        app._apply_off = lambda off: cr.App._apply_off(app, off)
        app._update_dev_summary = lambda: None
        app._openrgb_let_go = lambda *a: None          # (OpenRGBLetsGo tests that part)
        app._show_released = lambda: None
        app.engine.device_info.return_value = None
        app._ask_off_or_hand_over = lambda key: cr.App._ask_off_or_hand_over(app, key)
        app.set_device_controller = lambda *a: cr.App.set_device_controller(app, *a)
        return app, saved, logs

    def g915x_app(self, answer):
        """A stand-in with the G915 X LS listed, and the off question answered with answer (True/False/None)."""
        app, saved, logs = self.stand_in()
        key = "G915 X LS|HID: x|2633"
        app.device_rows = [(key, "Keyboard", "G915 X LS", 109)]
        app.engine.device_info.return_value = {"name": "G915 X LS", "vendor": "Logitech"}
        card = mock.Mock(key=key, released=False)
        app.device_cards = [card]
        asked = []
        ask = mock.patch.object(self.cr.messagebox, "askyesnocancel",
                                lambda title, msg, **k: asked.append(msg) or answer)
        return app, saved, logs, key, card, asked, ask

    def test_handing_the_g915x_to_g_hub_and_back(self):
        cr = self.cr
        app, saved, logs = self.stand_in()
        key = "G915 X LS|HID: x|2633"
        cr.App.set_device_controller(app, key, True, "G915 X LS", "Logitech")
        self.assertEqual(saved["excluded"], [key])
        self.assertEqual(saved["allowed_apps"], ["Logitech G HUB"])
        self.assertEqual(eng.ALLOWED_APPS, {"Logitech G HUB"})
        app.engine.set_excluded.assert_called_with({key})
        self.assertIn("G HUB", logs[-1])
        cr.App.set_device_controller(app, key, False, "G915 X LS", "Logitech")
        self.assertEqual(saved["excluded"], [])
        self.assertEqual(saved["allowed_apps"], [])

    def test_app_kept_while_another_device_still_needs_it(self):
        cr = self.cr
        mouse = "Logitech G502 X Plus|HID: m|"
        app, saved, _ = self.stand_in(excluded=[mouse], allowed=["Logitech G HUB"])
        kb = "G915 X LS|HID: x|"
        cr.App.set_device_controller(app, kb, True, "G915 X LS", "Logitech")
        cr.App.set_device_controller(app, kb, False, "G915 X LS", "Logitech")
        self.assertEqual(saved["allowed_apps"], ["Logitech G HUB"])          # the mouse still uses it

    def test_card_switch_turns_lights_off_not_control(self):
        cr = self.cr
        app, saved, _ = self.stand_in()
        cr.App._toggle_device(app, "kb", False)
        self.assertEqual(saved["off_devices"], ["kb"])
        self.assertEqual(saved["excluded"], [])
        app.engine.set_off.assert_called_with({"kb"})
        cr.App._toggle_device(app, "kb", True)
        self.assertEqual(saved["off_devices"], [])

    def test_switching_the_keyboard_off_can_hand_it_to_g_hub(self):
        # the owner pressed the switch to give his G915 X back to G HUB, but it only went dark in Central RGB
        app, saved, logs, key, card, asked, ask = self.g915x_app(True)
        with ask:
            self.cr.App._toggle_device(app, key, False)
        self.assertEqual(len(asked), 1)
        self.assertIn("Logitech G HUB", asked[0])
        self.assertEqual(saved["excluded"], [key])               # handed over: Central RGB lets go
        self.assertEqual(saved["off_devices"], [])               # not just dark
        self.assertEqual(saved["allowed_apps"], ["Logitech G HUB"])
        card.set_state.assert_called_with(True, True)

    def test_switching_the_keyboard_off_can_still_just_turn_it_dark(self):
        app, saved, logs, key, card, asked, ask = self.g915x_app(False)
        with ask:
            self.cr.App._toggle_device(app, key, False)
        self.assertEqual(saved["off_devices"], [key])
        self.assertEqual(saved["excluded"], [])
        self.assertEqual(saved["allowed_apps"], [])

    def test_cancel_leaves_the_keyboard_as_it_was(self):
        app, saved, logs, key, card, asked, ask = self.g915x_app(None)
        with ask:
            self.cr.App._toggle_device(app, key, False)
        self.assertEqual((saved["off_devices"], saved["excluded"]), ([], []))
        card.set_state.assert_called_with(True, False)           # the switch flips back on

    def test_switching_on_never_asks(self):
        app, saved, logs, key, card, asked, ask = self.g915x_app(True)
        saved["off_devices"] = [key]
        with ask:
            self.cr.App._toggle_device(app, key, True)
        self.assertEqual(asked, [])
        self.assertEqual(saved["off_devices"], [])

    def test_card_shows_who_controls_it(self):
        cr = self.cr
        root = cr.ctk.CTk()
        try:
            c = cr.DeviceCard(root, "kb", "Keyboard", "G915 X LS", 109, True, lambda *a: None, lambda *a: None,
                              released=True)
            self.assertEqual(c.sub.cget("text"), "Another app controls it")
            self.assertEqual(c.switch.cget("state"), "disabled")
            c.set_state(False, False)
            self.assertIn("lights off", c.sub.cget("text"))
            self.assertEqual(c.switch.get(), 0)
        finally:
            root.destroy()


class OpenRGBLetsGo(unittest.TestCase):
    KNOWN = ["Logitech HID++ 2.0", "Logitech Lightspeed Receiver", "Razer Huntsman V2", "Razer Huntsman V2 Analog",
             "Corsair Vengeance RGB Pro"]

    def test_which_detector_finds_a_device(self):
        g915x = {"name": "G915 X LS", "description": "Logitech HID++ 2.0 Device", "vendor": "Logitech"}
        self.assertEqual(eng.detectors_for_device(g915x, self.KNOWN), ["Logitech HID++ 2.0"])
        self.assertEqual(eng.detectors_for_device({"name": "Razer Huntsman V2"}, self.KNOWN), ["Razer Huntsman V2"])
        self.assertEqual(eng.detectors_for_device({"name": "Corsair Vengeance"}, self.KNOWN),
                         ["Corsair Vengeance RGB Pro"])
        self.assertEqual(eng.detectors_for_device({"name": "Mystery strip"}, self.KNOWN), [])

    def test_detector_found_when_the_device_name_leaves_out_the_maker(self):
        known = ["Logitech G915TKL Wireless RGB Mechanical Gaming Keyboard", "Razer Huntsman V2"]
        tkl = {"name": "G915TKL Wireless RGB Mechanical Gaming Keyboard", "vendor": "Logitech"}
        self.assertEqual(eng.detectors_for_device(tkl, known), [known[0]])
        self.assertEqual(eng.detectors_for_device({"name": "Mystery", "vendor": "Logitech"}, known), [])

    def test_config_is_edited_not_replaced(self):
        cfg = Path(tempfile.mkdtemp()) / "OpenRGB.json"
        cfg.write_text(json.dumps({"Server": {"port": 6742}, "Detectors": {"detectors": {"Razer Huntsman V2": True}}}))
        self.assertTrue(eng.set_openrgb_detectors(["Logitech HID++ 2.0"], False, cfg))
        data = json.loads(cfg.read_text())
        self.assertEqual(data["Server"], {"port": 6742})
        self.assertEqual(data["Detectors"]["detectors"], {"Razer Huntsman V2": True, "Logitech HID++ 2.0": False})
        self.assertEqual(eng.openrgb_detector_names(cfg), ["Razer Huntsman V2", "Logitech HID++ 2.0"])
        eng.set_openrgb_detectors(["Logitech HID++ 2.0"], True, cfg)
        self.assertTrue(json.loads(cfg.read_text())["Detectors"]["detectors"]["Logitech HID++ 2.0"])

    def test_missing_config_is_created_broken_one_left_alone(self):
        d = Path(tempfile.mkdtemp())
        self.assertTrue(eng.set_openrgb_detectors(["X"], False, d / "new" / "OpenRGB.json"))
        bad = d / "bad.json"
        bad.write_text("{not json")
        self.assertFalse(eng.set_openrgb_detectors(["X"], False, bad))
        self.assertEqual(bad.read_text(), "{not json")

    def app(self, cfg, released=None, excluded=()):
        import central_rgb as cr
        saved = {"excluded": list(excluded), "off_devices": [], "allowed_apps": [],
                 "released_info": dict(released or {})}

        class S(dict):
            data = saved

            def __getitem__(s, k):
                return saved[k]

            def __setitem__(s, k, v):
                saved[k] = v
        rescans, logs = [], []
        kb = SimpleNamespace(name="G915 X LS")
        engine = SimpleNamespace(
            device_info=lambda key: {"name": "G915 X LS", "description": "Logitech HID++ 2.0 Device",
                                     "vendor": "Logitech"} if key.startswith("G915") else None,
            devices=lambda: [], set_excluded=lambda ex: None)
        app = SimpleNamespace(settings=S(), engine=engine, log=lambda m, *a: logs.append(m),
                              _bg=lambda f: f(),
                              _full_rescan=lambda why, wait=False, before_launch=None: (rescans.append(why),
                                                                                          before_launch()))
        return cr, app, saved, rescans, logs

    def test_handing_over_switches_the_detector_off_and_restarts_openrgb(self):
        cfg = Path(tempfile.mkdtemp()) / "OpenRGB.json"
        cfg.write_text("{}")
        cr, app, saved, rescans, logs = self.app(cfg)
        with mock.patch.object(eng, "openrgb_config_path", lambda: cfg):
            cr.App._openrgb_let_go(app, "G915 X LS|x", True, "G915 X LS", "Logitech", ["Logitech G HUB"])
        self.assertEqual(rescans, ["handover"])
        self.assertFalse(json.loads(cfg.read_text())["Detectors"]["detectors"]["Logitech HID++ 2.0"])
        self.assertEqual(saved["released_info"]["G915 X LS|x"]["detectors"], ["Logitech HID++ 2.0"])
        self.assertIn("G HUB has it to itself", logs[-1])

    def test_taking_it_back_switches_the_detector_on_again(self):
        cfg = Path(tempfile.mkdtemp()) / "OpenRGB.json"
        cfg.write_text(json.dumps({"Detectors": {"detectors": {"Logitech HID++ 2.0": False}}}))
        info = {"G915 X LS|x": {"name": "G915 X LS", "apps": ["Logitech G HUB"], "detectors": ["Logitech HID++ 2.0"]}}
        cr, app, saved, rescans, logs = self.app(cfg, released=info)
        with mock.patch.object(eng, "openrgb_config_path", lambda: cfg):
            cr.App._openrgb_let_go(app, "G915 X LS|x", False, "G915 X LS", "Logitech", ["Logitech G HUB"])
        self.assertTrue(json.loads(cfg.read_text())["Detectors"]["detectors"]["Logitech HID++ 2.0"])
        self.assertEqual(saved["released_info"], {})

    def test_detector_stays_off_while_another_handed_device_needs_it(self):
        cfg = Path(tempfile.mkdtemp()) / "OpenRGB.json"
        cfg.write_text(json.dumps({"Detectors": {"detectors": {"Logitech HID++ 2.0": False}}}))
        info = {"G915 X LS|x": {"name": "G915 X LS", "detectors": ["Logitech HID++ 2.0"]},
                "G502 X|m": {"name": "G502 X", "detectors": ["Logitech HID++ 2.0"]}}
        cr, app, saved, rescans, logs = self.app(cfg, released=info)
        with mock.patch.object(eng, "openrgb_config_path", lambda: cfg):
            cr.App._openrgb_let_go(app, "G915 X LS|x", False, "G915 X LS", "Logitech", [])
        self.assertEqual(rescans, [])
        self.assertFalse(json.loads(cfg.read_text())["Detectors"]["detectors"]["Logitech HID++ 2.0"])

    def test_says_how_to_finish_when_no_detector_is_known(self):
        cfg = Path(tempfile.mkdtemp()) / "OpenRGB.json"
        cfg.write_text("{}")
        cr, app, saved, rescans, logs = self.app(cfg)
        app.engine.device_info = lambda key: {"name": "Mystery Board", "vendor": "MSI"}
        with mock.patch.object(eng, "openrgb_config_path", lambda: cfg):
            cr.App._openrgb_let_go(app, "Mystery Board|y", True, "Mystery Board", "MSI", ["MSI Center"])
        self.assertEqual(rescans, [])
        self.assertIn("Supported Devices", logs[-1])            # not silent any more

    def test_openrgb_you_started_is_told_to_restart(self):
        import central_rgb as cr
        logs = []
        mgr = SimpleNamespace(started_by_us=lambda: False, own_copies=lambda: [])
        app = SimpleNamespace(manager=mgr, log=lambda m, *a: logs.append(m), _rescan=lambda **k: None)
        cr.App._full_rescan_locked(app, "handover", lambda: None)
        self.assertIn("open it again", logs[-1])
        logs.clear()
        cr.App._full_rescan_locked(app, "button", None)
        self.assertEqual(logs, [])

    def test_earlier_handover_is_applied_once(self):
        cfg = Path(tempfile.mkdtemp()) / "OpenRGB.json"
        cfg.write_text("{}")
        cr, app, saved, rescans, logs = self.app(cfg, excluded=["G915 X LS|x"])
        app._openrgb_let_go = lambda *a: cr.App._openrgb_let_go(app, *a)
        rows = [("G915 X LS|x", "Keyboard", "G915 X LS", 109), ("ram|1", "RAM", "Vengeance", 10)]
        with mock.patch.object(eng, "openrgb_config_path", lambda: cfg):
            cr.App._let_go_of_earlier_handovers(app, rows)
            cr.App._let_go_of_earlier_handovers(app, rows)
        self.assertEqual(rescans, ["handover"])
        self.assertTrue(saved["handover_v2"])

    def test_restart_writes_the_config_while_openrgb_is_stopped(self):
        import central_rgb as cr
        order = []
        mgr = SimpleNamespace(started_by_us=lambda: True, own_copies=lambda: [1], find_exe=lambda: "x",
                              stop_own_copies=lambda: order.append("stop"), server_running=lambda: False,
                              launch=lambda exe: order.append("launch") or True)
        app = SimpleNamespace(manager=mgr, engine=SimpleNamespace(disconnect=lambda: None, connect=lambda: False),
                              status=lambda *a, **k: None, log=lambda *a, **k: None,
                              _ram_guard_allows_restart=lambda why: True, _wait_for_sensors=lambda: None,
                              _note_hardware_search=lambda: None, _rescan=lambda **k: order.append("rescan"))
        cr.App._full_rescan_locked(app, "handover", lambda: order.append("config"))
        self.assertEqual(order, ["stop", "config", "launch"])
        order.clear()
        app._ram_guard_allows_restart = lambda why: False             # DDR5 and the user said no: next start
        cr.App._full_rescan_locked(app, "handover", lambda: order.append("config"))
        self.assertEqual(order, ["config", "rescan"])


if __name__ == "__main__":
    unittest.main()
