# Central RGB - control all your PC's RGB lighting, fans and system monitoring from one app.
# Copyright (C) 2026 steven-t0764
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY; see the
# GNU General Public License for more details: <https://www.gnu.org/licenses/>.
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Measure Central RGB's own CPU use, state by state, on the simulated hardware.

    xvfb-run -a -s "-screen 0 1300x840x24" python3 tests/cpu_profile.py --wm [--seconds 20] [--effect "Rainbow Wave"]
        [--states Home,Lighting,minimized,tray] [--json out.json] [--hold]

For every state (each page with the window open, minimized, closed to the tray, the FPS overlay on, animations
off) it waits a few seconds, then samples for --seconds and prints:
  * the process's CPU use, as % of one core (Task Manager shows this divided by the number of logical CPUs),
  * the same split per thread, by name, so the busy thread is obvious,
  * the slowest gap between two UI-thread ticks (the stall watchdog's "UI paused" threshold is 150 ms).
Child processes (OpenRGB, PresentMon, the sensor helper) don't exist on the fake hardware, so they aren't in
these numbers. --hold keeps the last state running afterwards (for py-spy: `py-spy record -p <pid> --threads`).
Uses a temporary settings folder; nothing touches real hardware.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT), str(HERE)]

PAGES = ["Home", "Lighting", "Devices", "Fans", "Monitor", "Overlay", "Profiles", "Settings"]
EXTRA = ["minimized", "tray", "overlay-on", "animations-off"]


def thread_names() -> dict[int, str]:
    return {t.native_id: t.name for t in threading.enumerate() if t.native_id is not None}


def cpu_by_thread(proc) -> dict[int, float]:
    try:
        return {t.id: t.user_time + t.system_time for t in proc.threads()}
    except Exception:
        return {}


def apply_state(app, state: str):
    """Put the app into `state`. Every state starts from the window open on Home, overlay off, animations on."""
    if state not in ("overlay-on",) and app.overlay_cfg.get("enabled"):
        app.overlay_cfg["enabled"] = False
        app.fps.stop_async()
    if state != "animations-off":
        app.settings.data["animations"] = True
    if state in ("minimized", "tray"):
        app.show_page("Home", animate=False)
        app.update()
        app.iconify() if state == "minimized" else app.withdraw()
        return
    if app.state() != "normal":
        app.deiconify()
    if state in PAGES:
        app.show_page(state, animate=False)
    elif state == "overlay-on":                 # the overlay switched on, window on Home
        app.overlay_cfg["enabled"] = True
        app.fps.start()
        app._overlay_wake()
        app.show_page("Home", animate=False)
    elif state == "animations-off":
        app.settings.data["animations"] = False
        app.show_page("Lighting", animate=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=20.0, help="sample length per state")
    ap.add_argument("--settle", type=float, default=3.0, help="seconds to let each state settle first")
    ap.add_argument("--warmup", type=float, default=8.0, help="seconds after start before the first state")
    ap.add_argument("--effect", default="Rainbow Wave", help="lighting effect to run (Static, Breathing, ...)")
    ap.add_argument("--states", help="comma-separated states (default: every page, then " + ", ".join(EXTRA) + ")")
    ap.add_argument("--json", help="also write the results here")
    ap.add_argument("--hold", action="store_true", help="keep the last state running until killed")
    ap.add_argument("--no-probe", action="store_true",
                    help="don't time the UI thread (the 100 Hz probe itself costs a little CPU; use for idle numbers)")
    ap.add_argument("--wm", action="store_true",
                    help="start openbox first: Xvfb alone has no window manager, so minimizing does nothing there")
    args = ap.parse_args()
    if args.wm and shutil.which("openbox"):
        import subprocess
        subprocess.Popen(["openbox"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.0)

    import psutil
    from preview import start_app

    states = [s.strip() for s in args.states.split(",")] if args.states else PAGES + EXTRA
    tmp = Path(tempfile.mkdtemp(prefix="centralrgb-cpu-"))
    app_mod, app = start_app(tmp, args.effect)
    proc = psutil.Process()
    results = []
    ticks: list[float] = []

    def tick_probe():                     # 10 ms probe of how late the UI thread runs (cheap: a timestamp)
        ticks.append(time.perf_counter())
        app.after(10, tick_probe)

    def run(i=0):
        if i >= len(states):
            report()
            if args.hold:
                print(f"holding '{states[-1]}' - pid {os.getpid()}", flush=True)
                apply_state(app, states[-1])
                return
            app.after(100, finish)
            return
        st = states[i]
        apply_state(app, st)

        def start():
            ticks.clear()
            t0, c0, th0 = time.perf_counter(), proc.cpu_times(), cpu_by_thread(proc)

            def stop():
                t1, c1, th1 = time.perf_counter(), proc.cpu_times(), cpu_by_thread(proc)
                wall = t1 - t0
                names = thread_names()
                per = {}
                for tid, v in th1.items():
                    used = v - th0.get(tid, 0.0)
                    name = names.get(tid, f"native-{tid}")
                    if name == "MainThread":
                        name = "MainThread (UI)"
                    per[name] = per.get(name, 0.0) + used / wall * 100
                total = ((c1.user - c0.user) + (c1.system - c0.system)) / wall * 100
                gaps = [b - a for a, b in zip(ticks, ticks[1:])]
                results.append({"state": st, "cpu_pct_one_core": round(total, 2),
                                "taskmgr_pct": round(total / (psutil.cpu_count() or 1), 2),
                                "max_ui_gap_ms": round(max(gaps, default=0) * 1000, 1),
                                "threads": {k: round(v, 2) for k, v in sorted(per.items(), key=lambda kv: -kv[1])
                                            if v >= 0.05}})
                r = results[-1]
                print(f"{st:15s} {r['cpu_pct_one_core']:6.2f} % of a core   max UI gap {r['max_ui_gap_ms']:6.1f} ms   "
                      + ", ".join(f"{k} {v}" for k, v in r["threads"].items()), flush=True)
                run(i + 1)
            app.after(int(args.seconds * 1000), stop)
        app.after(int(args.settle * 1000), start)

    def report():
        if args.json:
            Path(args.json).write_text(json.dumps({"effect": args.effect, "cpus": psutil.cpu_count(),
                                                   "results": results}, indent=1))

    def finish():
        try:
            app.engine.stop()
            app.monitor.stop()
        finally:
            app.destroy()

    print(f"effect: {args.effect}; {args.seconds:.0f} s per state; {psutil.cpu_count()} logical CPUs here", flush=True)
    if not args.no_probe:
        app.after(10, tick_probe)
    app.after(int(args.warmup * 1000), run)
    app.mainloop()
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
