"""同步层 cookie 新鲜度自检的桩测试：不联网、不启动浏览器、不读真实凭据。

运行：
    python -B -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from checkin import cookiesync, store  # noqa: E402
from checkin.sites import linuxdo  # noqa: E402

# 假 cookie：值一律 FAKE，字段名与真站点一致，但没有任何真实凭据。
# 12-08 实证：缺 credit/cdk 功能票据但有 _t 时签到照样 200 成功，
# 自检必须静默——这条形态固化成下面的回归用例。
_WITH_LOGIN = "_t=FAKE; cf_clearance=FAKE; _ga=FAKE"
_WITH_FORUM_SESSION = "_forum_session=FAKE; cf_clearance=FAKE"
_NO_LOGIN = "cf_clearance=FAKE; _ga=FAKE; linux_do_credit_session_id=FAKE; linux_do_cdk_session_id=FAKE"
_TMP = Path(tempfile.mkdtemp(prefix="checkin-freshness-test-"))


def _put(cookie: str, hours_ago: float) -> None:
    """往临时 DATA_DIR 写一条同步记录；stamp 用相对时间，避免用例跨天失效。"""
    stamp = (datetime.now() - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    cookiesync.save({"sites": {"LINUXDO": {"cookie": cookie, "at": stamp}}})


class TestFreshnessNote(unittest.TestCase):
    """自检只体现在失败提示里；同步层正常时必须是空串（行为逐字不变）。"""

    def setUp(self) -> None:
        # 按调用时读取 store.DATA_DIR，patch 掉它就不会碰到真实 data/，
        # 也不受 unittest 导入顺序影响（不用改环境变量）。
        self._patcher = mock.patch.object(store, "DATA_DIR", _TMP)
        self._patcher.start()
        cookiesync.clear()

    def tearDown(self) -> None:
        self._patcher.stop()

    def test_fresh_with_login_token_is_silent(self) -> None:
        _put(_WITH_LOGIN, 2)
        self.assertEqual(cookiesync.freshness_note("LINUXDO"), "")
        self.assertEqual(linuxdo._freshness_tail(), "")

    def test_missing_feature_tickets_with_login_token_is_silent(self) -> None:
        """12-08 误报回归：缺 credit/cdk 但有 _t，签到成功，自检必须静默。"""
        self.assertNotIn("linux_do_credit_session_id", _WITH_LOGIN)
        self.assertNotIn("linux_do_cdk_session_id", _WITH_LOGIN)
        _put(_WITH_LOGIN, 1)
        self.assertEqual(cookiesync.freshness_note("LINUXDO"), "")
        self.assertEqual(linuxdo._freshness_tail(), "")

    def test_forum_session_alone_counts_as_login(self) -> None:
        """判据是「_t 或 _forum_session 二选一」，只有会话 cookie 也算有登录态。"""
        _put(_WITH_FORUM_SESSION, 1)
        self.assertEqual(cookiesync.freshness_note("LINUXDO"), "")

    def test_missing_login_credentials_reported_even_when_fresh(self) -> None:
        """新判据：_t 与 _forum_session 都不在，即使刚同步过也要提示。"""
        _put(_NO_LOGIN, 1)
        note = cookiesync.freshness_note("LINUXDO")
        self.assertIn("登录凭据缺失", note)
        self.assertIn("_forum_session", note)
        self.assertIn("同步层 cookie 自检", linuxdo._freshness_tail())
        # 已被实证推翻的确定性断言不得再出现
        self.assertNotIn("票据缺失", note)
        self.assertNotIn("签到必被拒", note)
        self.assertNotIn("救不回来", note)

    def test_overnight_snapshot_is_reported(self) -> None:
        """登录凭据齐全但快照隔夜，也要提示；隔夜信号保留，措辞不再武断。"""
        _put(_WITH_LOGIN, 23)
        note = cookiesync.freshness_note("LINUXDO")
        self.assertIn("隔夜", note)
        self.assertIn("23", note)
        self.assertNotIn("救不回来", note)

    def test_no_sync_entry_is_silent(self) -> None:
        self.assertEqual(cookiesync.freshness_note("LINUXDO"), "")

    def test_note_never_echoes_cookie_values(self) -> None:
        """自检只说结论，任何 cookie 值都不能进入日志 / 通知。"""
        _put(_WITH_LOGIN, 23)
        self.assertNotIn("FAKE", cookiesync.freshness_note("LINUXDO"))

    def test_timezone_aware_stamp_does_not_raise(self) -> None:
        """外部工具/手工写入带时区的 at 时，不能被 TypeError 顶掉可操作的失败提示。"""
        aware = datetime.now(timezone.utc) - timedelta(hours=23)
        cookiesync.save(
            {
                "sites": {
                    "LINUXDO": {
                        "cookie": _WITH_LOGIN,
                        "at": aware.isoformat(timespec="seconds"),
                    }
                }
            }
        )
        note = cookiesync.freshness_note("LINUXDO")
        tail = linuxdo._freshness_tail()
        self.assertIsInstance(note, str)
        self.assertIsInstance(tail, str)
        self.assertNotIn("TypeError", note)
        self.assertNotIn("TypeError", tail)


if __name__ == "__main__":
    unittest.main()
