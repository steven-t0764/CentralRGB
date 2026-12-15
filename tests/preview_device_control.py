# Central RGB - control all your PC's RGB lighting, fans and system monitoring from one app.
# Copyright (C) 2026 steven-t0764
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY; see the
# GNU General Public License for more details: <https://www.gnu.org/licenses/>.
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Preview turning a device off and handing one to another app, on the simulated demo PC:

    xvfb-run -a -s "-screen 0 1300x840x24" python3 tests/preview_device_control.py [out]

Saves devices-off-question.png (the question the switch asks when a device with its own app is switched off),
devices.png (one device's lights off, the keyboard handed to its app), device-who.png (the keyboard's
page with "Who controls it" set to Another app) and devices-left.png (a G915 X that OpenRGB was told to leave
alone, listed under "Left to other apps" so it can be taken back).
"""
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if not a.startswith("--")]
import preview  # noqa: E402


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "preview_out")
    out.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="centralrgb-devctl-"))
    app_mod, app = preview.start_app(tmp)

    def grab(name):
        from PIL import ImageGrab
        app.update()
        x, y = app.winfo_rootx(), app.winfo_rooty()
        # the whole screen, cut to the window, so a dialog on top of it is in the picture too
        ImageGrab.grab().crop((x, y, x + app.winfo_width(), y + app.winfo_height())).save(out / f"{name}.png")
        print("  " + name + ".png")

    def key_of(kind):
        return next(r for r in app.device_rows if r[1] == kind)

    def setup():
        from unittest import mock
        app.show_page("Devices")
        mouse = key_of("Mouse")
        with mock.patch.object(app_mod.messagebox, "askyesnocancel", lambda *a, **k: False):
            app._toggle_device(mouse[0], False)                 # mouse: "No" = keep it, lights off

    def ask_keyboard():
        # the keyboard's switch, answered "Yes": hand it to its own app (the real Tk dialog is shown and captured)
        app.after(1200, lambda: grab("devices-off-question"))
        app.after(1700, lambda: app.tk.eval(".__tk__messagebox.yes invoke"))
        app._toggle_device(key_of("Keyboard")[0], False)

    def left():
        app._close_device()
        app.show_page("Devices")
        key = "G915 X LS|HID: receiver|2633"
        app.settings["excluded"] = sorted(set(app.settings["excluded"]) | {key})
        info = dict(app.settings.data.get("released_info") or {})
        info[key] = {"name": "G915 X LS", "vendor": "Logitech", "apps": ["Logitech G HUB"],
                     "detectors": ["Logitech HID++ 2.0"]}
        app.settings["released_info"] = info
        app._show_released()

    def finish():
        try:
            app.engine.stop()
            app.monitor.stop()
        finally:
            app.destroy()

    steps = [(9000, setup), (500, ask_keyboard), (2500, lambda: grab("devices")),
             (300, lambda: app._open_device(key_of("Keyboard")[0])), (1500, lambda: grab("device-who")),
             (300, left), (1500, lambda: grab("devices-left")), (300, finish)]
    t = 0
    for delay, fn in steps:
        t += delay
        app.after(t, fn)
    app.mainloop()
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"Saved to {out}")


if __name__ == "__main__":
    main()
