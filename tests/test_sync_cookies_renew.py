"""同步前 Firefox 会话续期的桩测试。

只依赖标准库：不联网、不启动真浏览器、不读真实 cookie / 口令。

运行：
    python -B -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import sync_cookies


def fake_profiles() -> list[dict]:
    """假的 profile 查询结果：路径不存在也没关系，rows_from_firefox 会被打桩。"""
    return [
        {
            "path": Path("/fake/profile"),
            "name": "Fake",
            "db": Path("/fake/profile/cookies.sqlite"),
            "default": True,
        }
    ]


def fake_rows() -> list[dict]:
    """假 cookie：值一律 FAKE，票据齐全，过期时间设在未来一小时。"""
    return [
        {
            "domain": "linux.do",
            "name": name,
            "value": "FAKE",
            "expiry": int(time.time()) + 3600,
        }
        for name in (
            "_t",
            "cf_clearance",
            *sync_cookies.SESSION_TICKETS["LINUXDO"],
        )
    ]


class TestRenewDegradation(unittest.TestCase):
    """续期失败 / dry-run 都不能影响原有同步流程。"""

    def test_renew_failure_still_pushes(self):
        pushed: list[tuple[str, dict]] = []

        def fake_push(url, password, cookies, check, timeout=20):
            pushed.append((url, cookies))
            return {"ok": True, "written": 1}

        with mock.patch.dict(os.environ, {sync_cookies.NO_RENEW_ENV: ""}), \
             mock.patch.object(sync_cookies, "discover_firefox", return_value=fake_profiles()), \
             mock.patch.object(sync_cookies, "rows_from_firefox", return_value=fake_rows()), \
             mock.patch.object(sync_cookies, "renew_sessions", side_effect=RuntimeError("boom")), \
             mock.patch.object(sync_cookies, "push", side_effect=fake_push):
            code = sync_cookies.main(
                ["--nas", "http://nas.invalid:8181", "--password", "FAKE", "--sites", "linuxdo"]
            )

        self.assertEqual(code, 0)
        self.assertEqual(len(pushed), 1)
        self.assertIn("LINUXDO", pushed[0][1])

    def test_dry_run_never_renews(self):
        calls: list[dict] = []

        def record(**kwargs):
            calls.append(kwargs)

        with mock.patch.dict(os.environ, {sync_cookies.NO_RENEW_ENV: ""}), \
             mock.patch.object(sync_cookies, "discover_firefox", return_value=fake_profiles()), \
             mock.patch.object(sync_cookies, "rows_from_firefox", return_value=fake_rows()), \
             mock.patch.object(sync_cookies, "renew_sessions", side_effect=record), \
             mock.patch.object(sync_cookies, "push", side_effect=AssertionError("dry-run 不应推送")):
            code = sync_cookies.main(["--dry-run", "--sites", "linuxdo"])

        self.assertEqual(code, 0)
        self.assertEqual(calls, [])


class TestRenewSessions(unittest.TestCase):
    """续期函数自身的跳过 / 超时边界。"""

    def test_non_linuxdo_site_skips_browser(self):
        with mock.patch.object(sync_cookies, "discover_firefox_exe") as exe, \
             mock.patch.object(sync_cookies.subprocess, "Popen") as popen, \
             mock.patch.object(sync_cookies.time, "sleep") as sleep:
            self.assertFalse(sync_cookies.renew_sessions({"KAFAN"}))
        exe.assert_not_called()
        popen.assert_not_called()
        sleep.assert_not_called()

    def test_exe_not_found_skips_without_error(self):
        with mock.patch.object(sync_cookies, "discover_firefox_exe", return_value=None), \
             mock.patch.object(sync_cookies.subprocess, "Popen") as popen, \
             mock.patch.object(sync_cookies.time, "sleep") as sleep:
            self.assertFalse(sync_cookies.renew_sessions({"LINUXDO"}))
        popen.assert_not_called()
        sleep.assert_not_called()

    def test_popen_failure_returns_false(self):
        with mock.patch.object(
            sync_cookies, "discover_firefox_exe",
            return_value=Path("/fake/firefox.exe"),
        ), mock.patch.object(
            sync_cookies.subprocess, "Popen", side_effect=OSError("cannot start")
        ), mock.patch.object(sync_cookies.time, "sleep") as sleep:
            self.assertFalse(sync_cookies.renew_sessions({"LINUXDO"}, wait_seconds=3))
        sleep.assert_not_called()

    def test_success_opens_public_url_and_waits(self):
        with mock.patch.object(
            sync_cookies, "discover_firefox_exe",
            return_value=Path("/fake/firefox.exe"),
        ), mock.patch.object(sync_cookies.subprocess, "Popen") as popen, \
             mock.patch.object(sync_cookies.time, "sleep") as sleep:
            self.assertTrue(sync_cookies.renew_sessions({"LINUXDO"}, wait_seconds=7))
        argv = popen.call_args.args[0]
        self.assertIn("--new-tab", argv)
        self.assertIn("https://linux.do/", argv)
        sleep.assert_called_once_with(7)

    def test_wait_clamped_to_max(self):
        with mock.patch.object(
            sync_cookies, "discover_firefox_exe",
            return_value=Path("/fake/firefox.exe"),
        ), mock.patch.object(sync_cookies.subprocess, "Popen"), \
             mock.patch.object(sync_cookies.time, "sleep") as sleep:
            sync_cookies.renew_sessions({"LINUXDO"}, wait_seconds=9999)
        sleep.assert_called_once_with(sync_cookies.MAX_RENEW_WAIT)


class TestExeDiscovery(unittest.TestCase):
    """便携版 exe 路径反推。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "Profiles" / "Default").mkdir(parents=True)
        self.exe = root / "Firefox" / "firefox.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"")
        self.profile = root / "Profiles" / "Default"

    def tearDown(self):
        self.tmp.cleanup()

    def test_exe_discovered_from_portable_profile(self):
        with mock.patch.object(
            sync_cookies, "load_config", return_value={"profile": str(self.profile)}
        ):
            self.assertEqual(sync_cookies.discover_firefox_exe(), self.exe)


class TestSessionTicketIntegrity(unittest.TestCase):
    """事故复盘：过期票据被 expiry 过滤丢掉，且过去只是静默推送。"""

    # 真机 12-05 cookie 库里的原始值（Firefox 存毫秒；只放元数据，不含票据值）。
    CDK_EXPIRY_MS = 1796434307197   # 2026-12-05 09:31:47，同步时已过期
    CREDIT_EXPIRY_MS = 1796442476872  # 2026-12-05 11:47:56，同步时已过期

    def test_firefox_millisecond_expiry_normalised_to_seconds(self):
        self.assertEqual(
            sync_cookies.normalise_expiry(self.CDK_EXPIRY_MS),
            self.CDK_EXPIRY_MS // 1000,
        )
        self.assertEqual(sync_cookies.normalise_expiry(0), 0)

    def test_expired_tickets_dropped_but_fresh_cookies_kept(self):
        rows = [
            {"domain": ".linux.do", "name": "cf_clearance", "value": "FAKE",
             "expiry": sync_cookies.normalise_expiry(1828058593815)},
            {"domain": ".linux.do", "name": "_t", "value": "FAKE",
             "expiry": sync_cookies.normalise_expiry(1801706273354)},
            {"domain": ".linux.do", "name": "linux_do_cdk_session_id", "value": "FAKE",
             "expiry": sync_cookies.normalise_expiry(self.CDK_EXPIRY_MS)},
            {"domain": ".linux.do", "name": "linux_do_credit_session_id", "value": "FAKE",
             "expiry": sync_cookies.normalise_expiry(self.CREDIT_EXPIRY_MS)},
        ]
        payload, _ = sync_cookies.build_cookies(rows, {"LINUXDO"})
        text = payload["LINUXDO"]["cookie"]
        self.assertIn("cf_clearance", text)
        self.assertIn("_t", text)
        self.assertNotIn("linux_do_cdk_session_id", text)
        self.assertNotIn("linux_do_credit_session_id", text)

    def test_gaps_detected_and_logged_without_values(self):
        payload = {
            "LINUXDO": {
                "cookie": "cf_clearance=FAKE; _t=FAKE; _ga=FAKE",
                "expires": None,
            }
        }
        gaps = sync_cookies.session_ticket_gaps(payload)
        self.assertEqual(gaps["LINUXDO"], list(sync_cookies.SESSION_TICKETS["LINUXDO"]))

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(sync_cookies, "store_dir", return_value=Path(tmp)):
                sync_cookies.warn_to_log("测试告警，不含任何 cookie 值")
            log = (Path(tmp) / sync_cookies.WARNING_LOG).read_text(encoding="utf-8")
            self.assertIn("测试告警", log)
            self.assertNotIn("FAKE", log)

    def test_complete_payload_has_no_gaps(self):
        cookie = "; ".join(f"{name}=FAKE" for name in sync_cookies.SESSION_TICKETS["LINUXDO"])
        self.assertEqual(sync_cookies.session_ticket_gaps({"LINUXDO": {"cookie": cookie}}), {})


if __name__ == "__main__":
    unittest.main()
