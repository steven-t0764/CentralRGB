# Central RGB - control all your PC's RGB lighting, fans and system monitoring from one app.
# Copyright (C) 2026 steven-t0764
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY; see the
# GNU General Public License for more details: <https://www.gnu.org/licenses/>.
# SPDX-License-Identifier: GPL-3.0-or-later
"""
RGB RAM that OpenRGB can't stream to (Corsair Vengeance RGB PRO and other Corsair sticks on older firmware).

OpenRGB 1.x gives Corsair RAM a "Direct" mode only when the stick's firmware speaks protocol 4 or newer.
Without it, the only per-LED mode is "Custom", and every colour write there reprograms the stick's saved
lighting (reset, upload, checksum, commit), which restarts it: streaming an animation into it flickers.
The lighting loop must:
  - never stream frames into such a stick: run the effect in the stick's own mode where it has one
    (Breathing -> Color Pulse, Rainbow Wave, Color Cycle -> Rainbow), else hold one still frame
  - write that still frame once per change, not every tick
  - keep streaming (smoothly) to sticks that do have Direct
  - not rewrite or restart any RAM stick when only something else changed (another device switched off
    or handed to its own app), since each rewrite can blink the stick

Run from the repo root:  python -m unittest discover tests
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from openrgb.utils import DeviceType, ModeColors, ModeFlags  # noqa: E402

import rgb_engine as eng  # noqa: E402

SPEED = int(ModeFlags.HAS_SPEED)
BRIGHT = int(ModeFlags.HAS_BRIGHTNESS)

# (name, colour mode, flags, colours) as OpenRGB 1.x's Corsair DRAM controller reports them
CORSAIR_MODES = [
    ("Custom", ModeColors.PER_LED, 0, 0),
    ("Color Shift", ModeColors.MODE_SPECIFIC, SPEED | BRIGHT, 2),
    ("Color Pulse", ModeColors.MODE_SPECIFIC, SPEED | BRIGHT, 2),
    ("Rainbow Wave", ModeColors.NONE, SPEED, 0),
    ("Color Wave", ModeColors.MODE_SPECIFIC, SPEED | BRIGHT, 2),
    ("Rainbow", ModeColors.NONE, SPEED, 0),
    ("Sequential", ModeColors.MODE_SPECIFIC, SPEED | BRIGHT, 2),
]
DIRECT = ("Direct", ModeColors.PER_LED, 0, 0)


class CorsairStick:
    """A Corsair RGB RAM stick as OpenRGB shows it. Counts colour writes and mode writes."""

    def __init__(self, i, direct=False, dtype=DeviceType.DRAM):
        self.name = f"Corsair Vengeance Pro RGB (DIMM {i})"
        self.type = dtype
        self.metadata = SimpleNamespace(vendor="Corsair", description="", version="", serial="",
                                        location=f"I2C: 0x5{i}")
        self.leds = [SimpleNamespace(name=f"LED {n}") for n in range(10)]
        self.zones = [SimpleNamespace(name="Corsair DRAM", leds=self.leds)]
        specs = ([DIRECT] if direct else []) + CORSAIR_MODES
        self.modes = [SimpleNamespace(name=n, color_mode=cm, flags=fl, colors=[], colors_max=nc, colors_min=nc,
                                      speed_min=0, speed_max=2, speed=0, brightness_min=0, brightness_max=100,
                                      brightness=100) for n, cm, fl, nc in specs]
        self.active_mode = 0
        self.writes = 0          # colour writes (UPDATELEDS / single colour)
        self.mode_sets = 0       # mode writes (UPDATEMODE)

    def set_mode(self, m, save=False):
        name = m if isinstance(m, str) else m.name
        self.active_mode = next(i for i, x in enumerate(self.modes) if x.name.lower() == name.lower())
        self.mode_sets += 1

    def set_custom_mode(self):
        self.set_mode("Custom")

    def _set_device_colors(self, cols, fast=False):
        self.writes += 1

    def set_color(self, c, fast=False):
        self.writes += 1

    @property
    def custom_writes(self):
        """Writes that reprogram the stick: any colour write while it is in Custom."""
        return self.writes if self.modes[self.active_mode].name == "Custom" else 0


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class RamCustomModeTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.logs = []
        for p in (mock.patch.object(eng.time, "time", self.clock),
                  mock.patch.object(eng, "find_conflicts", lambda: {})):
            p.start()
            self.addCleanup(p.stop)

    def engine(self, devices, **state):
        e = eng.LightingEngine(self.logs.append)
        e.client = mock.Mock(devices=devices)
        e.set_state(**state)
        return e

    def run_seconds(self, e, seconds):
        for _ in range(int(seconds * e.FPS)):
            e.step()
            e.frame += 1
            self.clock.t += 1 / e.FPS

    def test_animation_is_not_streamed_into_custom(self):
        sticks = [CorsairStick(i) for i in range(1, 5)]
        e = self.engine(sticks, effect="Tide", speed=100, brightness=100)   # no hardware mode for Tide
        self.run_seconds(e, 4)
        for d in sticks:
            self.assertEqual(d.modes[d.active_mode].name, "Custom")
            self.assertEqual(d.writes, 1, "a stick without Direct was written more than once")
        notes = [m for m in self.logs if "no Direct mode" in m]
        self.assertEqual(len(notes), 4)                # explained once per stick, not every frame
        self.run_seconds(e, 2)
        self.assertEqual(len([m for m in self.logs if "no Direct mode" in m]), 4)

    def test_breathing_and_waves_use_the_sticks_own_modes(self):
        for effect, mode in (("Breathing", "Color Pulse"), ("Rainbow Wave", "Rainbow Wave"),
                             ("Color Cycle", "Rainbow")):
            with self.subTest(effect=effect):
                sticks = [CorsairStick(i) for i in (1, 2)]
                e = self.engine(sticks, effect=effect, color=[255, 0, 80], brightness=100)
                self.run_seconds(e, 3)
                for d in sticks:
                    self.assertEqual(d.modes[d.active_mode].name, mode)
                    self.assertEqual(d.mode_sets, 1)
                    self.assertEqual(d.writes, 0)
                if effect == "Breathing":                     # both pulse colours are the one you picked
                    m = sticks[0].modes[sticks[0].active_mode]
                    self.assertEqual(m.colors, [eng.RGBColor(255, 0, 80)] * 2)

    def test_sticks_with_direct_still_animate_smoothly(self):
        sticks = [CorsairStick(i, direct=True) for i in (1, 2)]
        e = self.engine(sticks, effect="Tide", speed=100, brightness=100)
        self.run_seconds(e, 1)
        before = [d.writes for d in sticks]
        self.run_seconds(e, 3)
        for d, b in zip(sticks, before):
            self.assertEqual(d.modes[d.active_mode].name, "Direct")
            self.assertGreater((d.writes - b) / 3, eng.DRAM_FPS / 2)
            self.assertEqual(d.custom_writes, 0)
        self.assertFalse([m for m in self.logs if "no Direct mode" in m])
        # Color Pulse is only a stand-in for sticks that can't stream: Breathing still streams here
        e.set_state(effect="Breathing")
        self.run_seconds(e, 1)
        self.assertEqual(sticks[0].modes[sticks[0].active_mode].name, "Direct")

    def test_changing_the_colour_rewrites_a_held_stick_once(self):
        stick = CorsairStick(1)
        e = self.engine([stick], effect="Static", color=[255, 0, 0])
        self.run_seconds(e, 1)
        self.assertEqual(stick.writes, 1)
        e.set_state(color=[0, 255, 0])
        self.run_seconds(e, 2)
        self.assertEqual(stick.writes, 2)

    def test_other_changes_dont_touch_the_ram(self):
        """Switching another device off, or handing it to its own app, marks everything for an update.
        RAM that already shows the right thing is left alone: no rewrite, no restarted hardware effect."""
        for direct in (False, True):
            for effect in ("Static", "Breathing", "Tide"):
                if direct and effect != "Static":
                    continue                         # streams anyway; covered above
                with self.subTest(direct=direct, effect=effect):
                    sticks = [CorsairStick(i, direct=direct) for i in (1, 2)]
                    kb = CorsairStick(9, direct=True, dtype=DeviceType.KEYBOARD)
                    kb.name = "Keyboard"
                    e = self.engine(sticks + [kb], effect=effect, color=[0, 120, 255])
                    self.run_seconds(e, 1)
                    before = [(d.writes, d.mode_sets) for d in sticks]
                    e.set_off({eng.device_key(kb)})              # the keyboard switched off
                    self.run_seconds(e, 1)
                    e.set_excluded({eng.device_key(kb)})         # ...then handed to its own app
                    self.run_seconds(e, 1)
                    self.assertEqual([(d.writes, d.mode_sets) for d in sticks], before)

    def test_reapply_still_rewrites_the_ram_once(self):
        stick = CorsairStick(1)
        e = self.engine([stick], effect="Static", color=[255, 0, 0])
        self.run_seconds(e, 1)
        e.force_reapply()                              # Apply / reconnect: put our colours back
        self.run_seconds(e, 1)
        self.assertEqual(stick.writes, 2)


if __name__ == "__main__":
    unittest.main()
