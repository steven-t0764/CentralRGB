# Central RGB - control all your PC's RGB lighting, fans and system monitoring from one app.
# Copyright (C) 2026 steven-t0764
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY; see the
# GNU General Public License for more details: <https://www.gnu.org/licenses/>.
# SPDX-License-Identifier: GPL-3.0-or-later
"""One-click updater (updater.py) against a fake GitHub API: no network is used."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import updater as upd  # noqa: E402
from fake_github import FakeGitHub  # noqa: E402


class VersionOrder(unittest.TestCase):
    def test_numeric_not_text_order(self):
        self.assertTrue(upd.is_newer("v2.10.0", "2.9.9"))
        self.assertTrue(upd.is_newer("2.3.10", "2.3.9"))
        self.assertFalse(upd.is_newer("v2.3.2", "2.3.2"))
        self.assertFalse(upd.is_newer("v2.3.1", "2.3.2"))
        self.assertFalse(upd.is_newer("2.3", "2.3.0"))
        self.assertTrue(upd.is_newer("3", "2.99.99"))

    def test_suffix_sorts_before_release(self):
        self.assertLess(upd.parse_version("2.4.0-beta"), upd.parse_version("2.4.0"))
        self.assertTrue(upd.is_newer("2.4.0-beta", "2.3.2"))

    def test_garbage_is_never_newer(self):
        self.assertFalse(upd.is_newer("test-build", "2.3.2"))
        self.assertFalse(upd.is_newer("", "2.3.2"))


class LatestRelease(unittest.TestCase):
    def test_skips_drafts_prereleases_and_test_builds(self):
        gh = FakeGitHub()
        rel = upd.latest_release(gh)
        self.assertEqual(rel.tag, "v2.9.0")          # not v4.0.0 (draft), v3.0.0-beta or test-build

    def test_check_reports_newer(self):
        res = upd.check("2.3.2", opener=FakeGitHub())
        self.assertTrue(res.newer)
        self.assertIn("2.9.0", res.message)
        self.assertFalse(upd.check("2.9.0", opener=FakeGitHub()).newer)
        self.assertFalse(upd.check("3.1.0", opener=FakeGitHub()).newer)

    def test_only_prereleases_means_nothing_new(self):
        gh = FakeGitHub()
        gh.releases = [r for r in gh.releases if r["prerelease"] or r["draft"]]
        res = upd.check("2.3.2", opener=gh)
        self.assertIsNone(res.latest)
        self.assertFalse(res.newer)

    def test_offline_is_a_clear_message(self):
        gh = FakeGitHub()
        gh.offline = True
        with self.assertRaises(upd.UpdateError) as cm:
            upd.check("2.3.2", opener=gh)
        self.assertIn("offline", str(cm.exception))

    def test_rate_limit_is_a_clear_message(self):
        gh = FakeGitHub()
        gh.rate_limited = True
        with self.assertRaises(upd.UpdateError) as cm:
            upd.check("2.3.2", opener=gh)
        self.assertIn("limit", str(cm.exception))


class PickAsset(unittest.TestCase):
    def setUp(self):
        self.rel = upd.latest_release(FakeGitHub())

    def test_installed_gets_installer_portable_gets_exe(self):
        self.assertEqual(upd.pick_asset(self.rel, "installed")[0], "CentralRGB-Setup.exe")
        self.assertEqual(upd.pick_asset(self.rel, "portable")[0], "Central.RGB.exe")

    def test_source_cannot_self_update(self):
        with self.assertRaises(upd.UpdateError):
            upd.pick_asset(self.rel, "source")

    def test_install_kind(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "Central RGB.exe"
            exe.write_bytes(b"")
            self.assertEqual(upd.install_kind(str(exe), frozen=False), "source")
            self.assertEqual(upd.install_kind(str(exe), frozen=True, meipass=str(Path(d) / "_MEI12345")), "portable")
            self.assertEqual(upd.install_kind(str(exe), frozen=True, meipass=str(Path(d) / "_internal"),
                                              registry_dir=None), "portable")
            self.assertEqual(upd.install_kind(str(exe), frozen=True, meipass=str(Path(d) / "_internal"),
                                              registry_dir=Path(d)), "installed")
            (Path(d) / "unins000.exe").write_bytes(b"")
            self.assertEqual(upd.install_kind(str(exe), frozen=True, meipass=str(Path(d) / "_internal"),
                                              registry_dir=None), "installed")


class Download(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_verified_download_with_progress(self):
        gh = FakeGitHub()
        rel = upd.latest_release(gh)
        seen = []
        path = upd.download(rel, "installed", self.dir, lambda d, t: seen.append((d, t)), opener=gh)
        self.assertEqual(path.read_bytes(), gh.files["CentralRGB-Setup.exe"])
        self.assertTrue(seen and seen[-1][0] == seen[-1][1] == len(gh.files["CentralRGB-Setup.exe"]))
        path = upd.download(rel, "portable", self.dir, opener=gh)
        self.assertEqual(path.name, "Central RGB.exe.new")

    def test_checksum_mismatch_is_refused_and_deleted(self):
        gh = FakeGitHub()
        rel = upd.latest_release(gh)
        gh.files["CentralRGB-Setup.exe"] = b"tampered" * 10
        gh.sums_override = "0" * 64 + "  CentralRGB-Setup.exe\n"
        with self.assertRaises(upd.UpdateError) as cm:
            upd.download(rel, "installed", self.dir, opener=gh)
        self.assertIn("doesn't match", str(cm.exception))
        self.assertEqual(list(self.dir.iterdir()), [])            # nothing left behind to run

    def test_missing_checksum_is_refused(self):
        gh = FakeGitHub()
        rel = upd.latest_release(gh)
        rel.assets.pop("SHA256SUMS.txt")
        with self.assertRaises(upd.UpdateError) as cm:
            upd.download(rel, "portable", self.dir, opener=gh)
        self.assertIn("checksum", str(cm.exception))
        gh.sums_override = ""
        rel = upd.latest_release(gh)
        with self.assertRaises(upd.UpdateError):
            upd.download(rel, "portable", self.dir, opener=gh)

    def test_offline_during_download(self):
        gh = FakeGitHub()
        rel = upd.latest_release(gh)
        gh.offline = True
        with self.assertRaises(upd.UpdateError):
            upd.download(rel, "installed", self.dir, opener=gh)

    def test_connection_drop_while_reading_checksums(self):
        """A timeout or cut-off connection while reading SHA256SUMS.txt is a message, never a raw exception."""
        import http.client
        for exc in (TimeoutError("timed out"), http.client.IncompleteRead(b"ab")):
            gh = FakeGitHub()
            rel = upd.latest_release(gh)

            def opener(req, timeout=None, exc=exc):
                resp = gh(req, timeout)
                if req.full_url.endswith("SHA256SUMS.txt"):
                    def broken(*a):
                        raise exc
                    resp.read = broken
                return resp
            with self.assertRaises(upd.UpdateError) as cm:
                upd.download(rel, "installed", self.dir, opener=opener)
            self.assertIn("checksum", str(cm.exception))
            self.assertEqual(list(self.dir.iterdir()), [])

    def test_checksum_file_formats(self):
        h = "ab" * 32
        sums = upd.parse_checksums(f"{h}  Central RGB.exe\n{h.upper()} *CentralRGB-Setup.exe\nnot a line\n")
        self.assertEqual(sums["central.rgb.exe"], h)
        self.assertEqual(sums["centralrgb-setup.exe"], h)


class Apply(unittest.TestCase):
    def test_helper_waits_for_app_then_runs_installer_silently(self):
        script = upd.helper_script("installed", 4321, Path("C:/Temp/CentralRGB-Setup-update.exe"), "C:/x/Central RGB.exe")
        self.assertTrue(script.startswith("Wait-Process -Id 4321"))
        for flag in ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/RELAUNCH=1"):
            self.assertIn(flag, script)

    def test_portable_swap_and_relaunch(self):
        script = upd.helper_script("portable", 99, Path("C:/x/Central RGB.exe.new"), "C:/x/it's/Central RGB.exe")
        self.assertTrue(script.startswith("Wait-Process -Id 99"))
        self.assertIn("it''s", script)                           # quotes in paths are escaped
        self.assertIn("Move-Item", script)
        self.assertIn("Start-Process", script)

    @unittest.skipIf(os.name == "nt", "checks the non-Windows behaviour")
    def test_apply_fails_quietly_off_windows(self):
        with self.assertRaises(upd.UpdateError):
            upd.start_apply("installed", Path("x.exe"))

    def test_installer_supports_relaunch(self):
        iss = (HERE.parent / "central_rgb.iss").read_text(encoding="utf-8")
        self.assertIn("RelaunchAfterUpdate", iss)
        self.assertIn("{param:RELAUNCH|0}", iss)

    def test_release_workflow_publishes_checksums(self):
        wf = (HERE.parent / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        self.assertIn("SHA256SUMS.txt", wf)
        self.assertIn("installer/*.exe", wf)                     # the stable latest-download names stay


class HelperSaysWhatHappened(unittest.TestCase):
    """'Update now' could close the app and come back on the old version with nothing to say why. The helper now
    notes each step in helper.log (app closed, setup started, setup's exit code), and the next start uses it."""

    def script(self, kind="installed"):
        new = "C:/Temp/CentralRGB-Setup-update.exe" if kind == "installed" else "C:/x/Central RGB.exe.new"
        return upd.helper_script(kind, 4321, Path(new), "C:/Program Files/Central RGB/Central RGB.exe")

    def test_installer_steps_are_logged_in_order(self):
        s = self.script()
        self.assertTrue(s.startswith("Wait-Process -Id 4321"))
        self.assertIn(str(upd.helper_log_path()), s)
        closed, start, code = s.index("'app closed'"), s.index("'starting setup'"), s.index("'setup exit code: '")
        self.assertLess(closed, start)
        self.assertLess(start, s.index("Start-Process -FilePath"))
        self.assertLess(s.index("Start-Process -FilePath"), code)
        self.assertIn("-Wait -PassThru", s)
        self.assertIn("$p.ExitCode", s)
        self.assertIn("catch {", s)                                       # setup that can't start is noted too
        self.assertLess(s.index("Remove-Item -LiteralPath " + "'" + str(upd.install_log_path())),
                        start)                                             # an old setup log is never read as new

    def test_portable_swap_is_logged(self):
        s = self.script("portable")
        self.assertIn("'swapped'", s)
        self.assertIn("'swap failed'", s)

    def test_no_double_quoted_powershell_strings_from_the_log_lines(self):
        s = self.script()
        self.assertNotIn('"setup', s)
        self.assertNotIn('"error', s)

    def test_setup_exit_codes_in_words(self):
        self.assertEqual(upd.setup_exit_reason(0), "")
        self.assertIn("couldn't replace", upd.setup_exit_reason(7))
        self.assertIn("restart", upd.setup_exit_reason(8))
        self.assertIn("error code 42", upd.setup_exit_reason(42))
        self.assertEqual(upd.setup_exit_reason("nonsense"), "")

    def test_helper_log_reasons(self):
        p = upd.helper_log_problem
        self.assertEqual(p(""), "")
        self.assertIn("before it could start setup", p("helper started\n"))
        self.assertIn("setup never started", p("helper started\napp closed\n"))
        self.assertIn("didn't report back", p("helper started\napp closed\nstarting setup\n"))
        self.assertIn("couldn't replace", p("app closed\nstarting setup\nsetup exit code: 7\n"))
        self.assertEqual(p("app closed\nstarting setup\nsetup exit code: 0\n"), "")
        self.assertIn("Access denied", p("app closed\nstarting setup\nerror: setup could not be started: Access denied\n"))
        self.assertIn("couldn't replace the old one", p("app closed\nswap failed\n"))
        self.assertEqual(p("app closed\nswapped\n"), "")

    @unittest.skipIf(os.name == "nt", "checks the non-Windows behaviour")
    def test_helper_leaves_a_job_when_it_can_and_still_starts_when_it_cant(self):
        calls = []

        def popen(cmd, **kw):
            calls.append(kw["creationflags"])
            if kw["creationflags"] & upd.CREATE_BREAKAWAY_FROM_JOB:
                raise PermissionError("Access is denied")             # the job doesn't allow breakaway
            return mock.Mock()
        log = Path(tempfile.mkdtemp()) / "helper.log"
        with mock.patch.object(upd, "IS_WIN", True), mock.patch.object(upd.subprocess, "Popen", popen), \
                mock.patch.object(upd, "helper_log_path", lambda: log):
            upd.start_apply("installed", Path("C:/t/setup.exe"), exe="C:/P/Central RGB.exe", env={})
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0] & upd.CREATE_BREAKAWAY_FROM_JOB)
        self.assertFalse(calls[1] & upd.CREATE_BREAKAWAY_FROM_JOB)
        self.assertEqual(log.read_text(encoding="utf-8").strip(), "helper started")   # fresh log per attempt

    def test_release_date_is_read(self):
        gh = FakeGitHub()
        for r in gh.releases:
            r["published_at"] = "2026-12-03T04:26:36Z"
        self.assertEqual(upd.latest_release(opener=gh).published, "2026-12-03")


class AutoCheckSetting(unittest.TestCase):
    def test_default_on_and_once_a_day(self):
        now = time.time()
        self.assertTrue(upd.should_auto_check({}, now))                         # older settings: on
        self.assertFalse(upd.should_auto_check({upd.AUTO_KEY: False}, now))
        self.assertFalse(upd.should_auto_check({upd.LAST_KEY: now - 3600}, now))
        self.assertTrue(upd.should_auto_check({upd.LAST_KEY: now - 25 * 3600}, now))
        self.assertTrue(upd.should_auto_check({upd.LAST_KEY: "garbage"}, now))

    def test_old_settings_file_still_loads_and_toggle_saves(self):
        import rgb_engine as eng
        with tempfile.TemporaryDirectory() as d:
            old_env = os.environ.get("APPDATA")
            os.environ["APPDATA"] = d
            try:
                (Path(d) / "CentralRGB").mkdir()
                (Path(d) / "CentralRGB" / "settings.json").write_text(json.dumps(
                    {"state": {"effect": "Static", "color": [1, 2, 3], "brightness": 50, "speed": 50}}))
                s = eng.Settings()
                self.assertEqual(s["state"]["brightness"], 50)
                self.assertTrue(upd.auto_check_enabled(s.data))
                s[upd.AUTO_KEY] = False
                self.assertFalse(upd.auto_check_enabled(eng.Settings().data))
            finally:
                if old_env is None:
                    os.environ.pop("APPDATA", None)
                else:
                    os.environ["APPDATA"] = old_env


class InstallReallyHappens(unittest.TestCase):
    """The owner's update to 2.8.1 downloaded, closed the app and reopened it, still on 2.8.0: setup had left
    the old files in place without saying why. Now setup gets its way cleared and keeps a log, and the next
    start checks the version and explains a failed install."""

    def script(self):
        return upd.helper_script("installed", 4321, Path("C:/Temp/CentralRGB-Setup-update.exe"),
                                 "C:/Program Files/Central RGB/Central RGB.exe")

    def test_setup_keeps_a_log_and_doesnt_restart_old_copies(self):
        s = self.script()
        self.assertIn("/LOG=", s)
        self.assertIn(str(upd.install_log_path()), s)
        self.assertIn("/NORESTARTAPPLICATIONS", s)

    def test_the_old_copy_is_really_closed_first(self):
        s = self.script()
        wait, force = s.index("Wait-Process -Id 4321"), s.index("Stop-Process -Id 4321 -Force")
        self.assertLess(wait, force)
        self.assertLess(force, s.index("Start-Process -FilePath"))
        self.assertIn("-ieq", s)                                     # other copies: matched on this exact exe only
        self.assertNotIn("StartsWith", s)                            # never everything in the install folder

    def test_reason_found_in_the_setup_log(self):
        log = ("2026-11-29 23:11:40.123   Setup version: Inno Setup version 6.4.3\n"
               "2026-11-29 23:11:41.000   -- File entry --\n"
               "2026-11-29 23:11:41.500   DeleteFile failed; code 5.\n"
               "2026-11-29 23:11:41.501   Access is denied.\n"
               "2026-11-29 23:11:42.000   Need to restart Windows? No\n")
        self.assertEqual(upd.install_log_problem(log).split("   ")[-1], "Access is denied.")
        self.assertEqual(upd.install_log_problem("Installation process succeeded.\nNeed to restart Windows? No"), "")


class VerifyAfterUpdate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import central_rgb as cr
        cls.cr = cr

    def stand_in(self, attempt):
        data = {"update_attempt": attempt}

        class S(dict):
            def __setitem__(s, k, v):
                data[k] = v
        st = S()
        st.data = data
        logs, shown = [], []
        app = types.SimpleNamespace(settings=st, log=lambda m, *a: logs.append(m),
                                    _show_update_failed_notice=lambda *a: shown.append(a))
        return app, data, logs, shown

    def test_still_old_version_says_so_and_offers_the_installer(self):
        cr = self.cr
        app, data, logs, shown = self.stand_in({"from": cr.APP_VERSION, "to": "99.0.0", "page": "https://x/r"})
        with mock.patch.object(upd, "install_log_path", lambda: Path("/nonexistent/install.log")):
            cr.App._verify_last_update(app)
        self.assertIn("didn't install", logs[-1])
        self.assertEqual(shown[0][0], "99.0.0")
        self.assertEqual(shown[0][1], "https://x/r")
        self.assertIsNone(data["update_attempt"])                     # only reported once

    def test_reason_from_the_setup_log_is_passed_on(self):
        cr = self.cr
        log = Path(tempfile.mkdtemp()) / "install.log"
        log.write_text("x   DeleteFile failed; code 5.\nx   Access is denied.\n", encoding="utf-8")
        app, data, logs, shown = self.stand_in({"from": cr.APP_VERSION, "to": "99.0.0"})
        with mock.patch.object(upd, "install_log_path", lambda: log):
            cr.App._verify_last_update(app)
        self.assertIn("Access is denied", logs[-1])
        self.assertIn("Access is denied", shown[0][2])

    def test_successful_update_is_just_logged(self):
        cr = self.cr
        app, data, logs, shown = self.stand_in({"from": "0.0.1", "to": cr.APP_VERSION})
        cr.App._verify_last_update(app)
        self.assertEqual(shown, [])
        self.assertIn("Updated from 0.0.1", logs[-1])

    def test_nothing_to_check(self):
        cr = self.cr
        app, data, logs, shown = self.stand_in(None)
        cr.App._verify_last_update(app)
        self.assertEqual((logs, shown), ([], []))


    def test_helper_log_reason_comes_first(self):
        cr = self.cr
        d = Path(tempfile.mkdtemp())
        (d / "helper.log").write_text("helper started\napp closed\nstarting setup\nsetup exit code: 7\n", encoding="utf-8")
        (d / "install.log").write_text("x   Access is denied.\n", encoding="utf-8")
        app, data, logs, shown = self.stand_in({"from": cr.APP_VERSION, "to": "99.0.0"})
        with mock.patch.object(upd, "helper_log_path", lambda: d / "helper.log"), \
                mock.patch.object(upd, "install_log_path", lambda: d / "install.log"):
            cr.App._verify_last_update(app)
        self.assertIn("couldn't replace", shown[0][2])


class CheckNowAlwaysAnswers(unittest.TestCase):
    """Pressing 'Check now' used to change only a small grey label when there was nothing new, so it looked like
    the button did nothing. Up to date and failed checks now get the same corner card as an update."""

    @classmethod
    def setUpClass(cls):
        import central_rgb as cr
        cls.cr = cr

    def run_check(self, opener, manual=True):
        cr = self.cr
        calls, statuses = [], []
        app = types.SimpleNamespace(
            log=lambda *a: None, q=types.SimpleNamespace(put=lambda item: item[1]()),
            _set_update_status=statuses.append,
            _show_check_result=lambda *a, **k: calls.append(("result", a, k)),
            _show_update_notice=lambda *a: calls.append(("update", a, {})),
            _up_to_date_text=cr.App._up_to_date_text)
        real_check = upd.check
        with mock.patch.object(upd, "check", lambda cur: real_check(cur, opener=opener)), \
                mock.patch.object(cr.threading, "Thread", lambda target, daemon, **kw: types.SimpleNamespace(start=target)):
            cr.App._check_updates(app, manual=manual)
        return calls, statuses

    def test_up_to_date_is_said_out_loud(self):
        gh = FakeGitHub(latest="v" + self.cr.APP_VERSION)
        calls, statuses = self.run_check(gh)
        self.assertEqual(statuses[-1], "Up to date")
        kind, (title, text), _ = calls[-1]
        self.assertEqual(kind, "result")
        self.assertIn("up to date", title)
        self.assertIn(self.cr.APP_VERSION, text)
        self.assertIn("aren't offered here until they're released", text)

    def test_release_date_reads_like_a_date(self):
        rel = upd.Release(tag="v2.9.2", version=(2, 9, 2, 1), published="2026-12-03")
        title, text = self.cr.App._up_to_date_text(upd.CheckResult(current="2.9.2", latest=rel, newer=False))
        self.assertIn("released Dec 3, 2026", text)
        rel.published = ""
        self.assertNotIn("released Dec", self.cr.App._up_to_date_text(
            upd.CheckResult(current="2.9.2", latest=rel, newer=False))[1])

    def test_failed_check_says_why_and_offers_try_again(self):
        gh = FakeGitHub()
        gh.offline = True
        calls, statuses = self.run_check(gh)
        self.assertEqual(statuses[-1], "Couldn't check")
        kind, (title, text), kw = calls[-1]
        self.assertEqual(kind, "result")
        self.assertIn("offline", text)
        self.assertTrue(kw.get("retry"))

    def test_newer_version_still_offers_update_now(self):
        calls, statuses = self.run_check(FakeGitHub(latest="v99.0.0"))
        self.assertEqual(calls[-1][0], "update")
        self.assertEqual(statuses[-1], "99.0.0 available")

    def test_automatic_check_stays_quiet_when_nothing_is_new(self):
        calls, _ = self.run_check(FakeGitHub(latest="v" + self.cr.APP_VERSION), manual=False)
        self.assertEqual(calls, [])

if __name__ == "__main__":
    unittest.main()
