"""站点级「彻底停用」开关的回归测试。

覆盖三条硬约束：
1. 默认没有停用项时行为完全等同现状（全部站点照常跑）；
2. 停用是硬开关：定时、面板「立即签到」、开机脚本三条路径都在 main.py 一处过滤，
   显式 --site enshan 也必须被拦下；
3. disabled_sites 与 auto_run_exclude 完全独立，互不覆盖。

不联网、不真签到、不碰真实 data/：DATA_DIR 全部指向临时目录。

运行：
    python -B -m unittest discover -s tests -q
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as main_mod  # noqa: E402
from checkin import schedule, settings, store  # noqa: E402
from checkin.sites import BY_KEY  # noqa: E402
from panel import server  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="checkin-disabled-test-"))
_ALL_KEYS = sorted(key.lower() for key in BY_KEY)


class _FakeHandler(server.Handler):
    """不用真实 socket 的 Handler，用来直接验证 API 的 400 / 回显。"""

    def __init__(self, method: str, path: str, raw: bytes = b"") -> None:
        self.headers = {"Content-Length": str(len(raw))}
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.client_address = ("127.0.0.1", 12345)
        self.path = path
        self.request_version = "HTTP/1.1"
        self.requestline = f"{method} {path} HTTP/1.1"
        self.code = 200

    def send_response(self, code, message=None) -> None:  # noqa: N802
        super().send_response(code, message)
        self.code = code

    def response(self) -> tuple[int, dict]:
        body = self.wfile.getvalue().split(b"\r\n\r\n", 1)[-1]
        return self.code, json.loads(body.decode("utf-8"))


class TestDisabledSites(unittest.TestCase):
    """存储 + main.py 过滤 + API / GET 回显。"""

    def setUp(self) -> None:
        self._patcher = mock.patch.object(store, "DATA_DIR", _TMP)
        self._patcher.start()
        path = settings.path()
        if path.exists():
            path.unlink()

    def tearDown(self) -> None:
        self._patcher.stop()

    # ---------- 存储 ----------
    def test_default_is_empty(self) -> None:
        self.assertEqual([], settings.disabled_sites())

    def test_save_normalizes_and_dedupes(self) -> None:
        settings.set_disabled_sites([" ENSHAN ", "v2ex", "enshan"])
        self.assertEqual(["enshan", "v2ex"], settings.disabled_sites())

    def test_empty_set_removes_key(self) -> None:
        settings.set_disabled_sites(["enshan"])
        settings.set_disabled_sites([])
        self.assertEqual([], settings.disabled_sites())
        self.assertNotIn(settings.DISABLED_SITES_KEY, settings.load())

    def test_non_list_is_tolerated(self) -> None:
        """settings.json 被手工改坏时不能让 main.py 崩掉。"""
        store.ensure_dir()
        settings.path().write_text(
            json.dumps({"disabled_sites": "enshan"}), encoding="utf-8"
        )
        self.assertEqual([], settings.disabled_sites())

    def test_raw_duplicates_uppercase_and_blank_normalized(self) -> None:
        store.ensure_dir()
        settings.path().write_text(
            json.dumps({"disabled_sites": [" ENSHAN ", "enshan", "", "V2EX", None]}),
            encoding="utf-8",
        )
        self.assertEqual(["enshan", "v2ex"], settings.disabled_sites())

    def test_schedule_save_does_not_clobber_disabled(self) -> None:
        """两个开关都在顶层，保存时间表不能抹掉任何一个。"""
        settings.set_auto_run_excluded(["v2ex"])
        settings.set_disabled_sites(["enshan"])
        schedule.save(True, "09:10")
        self.assertEqual(["v2ex"], settings.auto_run_excluded())
        self.assertEqual(["enshan"], settings.disabled_sites())

    def test_independent_from_auto_run_exclude(self) -> None:
        settings.set_auto_run_excluded(["v2ex"])
        settings.set_disabled_sites(["enshan"])
        settings.set_auto_run_excluded([])
        self.assertEqual([], settings.auto_run_excluded())
        self.assertEqual(["enshan"], settings.disabled_sites())

    # ---------- main.py 站点选择 ----------
    def _run_main(self, argv: list[str]) -> tuple[int, list[str], str]:
        seen: list[str] = []
        buf = io.StringIO()

        def fake_collect(site_cls, cfg):
            seen.append(site_cls.key.lower())
            return []

        with mock.patch.object(main_mod, "load_env_file"), \
             mock.patch.object(main_mod, "load_file_config", return_value={}), \
             mock.patch.object(main_mod, "enabled_sites", return_value=None), \
             mock.patch.object(main_mod, "collect_accounts", side_effect=fake_collect), \
             mock.patch.object(main_mod.store, "save_results"), \
             mock.patch.object(main_mod, "send"), \
             contextlib.redirect_stdout(buf):
            code = main_mod.main(argv)
        return code, seen, buf.getvalue()

    def test_default_runs_all_sites(self) -> None:
        code, seen, out = self._run_main([])
        self.assertEqual(0, code)
        self.assertEqual(_ALL_KEYS, sorted(seen))
        self.assertNotIn("已停用站点跳过", out)

    def test_no_args_filters_disabled_site(self) -> None:
        settings.set_disabled_sites(["enshan"])
        code, seen, out = self._run_main([])
        self.assertEqual(0, code)
        self.assertNotIn("enshan", seen)
        self.assertIn("enshan", out)
        self.assertIn("已停用", out)

    def test_explicit_site_is_also_filtered(self) -> None:
        """硬语义：显式 --site enshan 也必须被停用开关拦下。"""
        settings.set_disabled_sites(["enshan"])
        code, seen, out = self._run_main(["--site", "enshan"])
        self.assertEqual(0, code)
        self.assertEqual([], seen)
        self.assertIn("enshan", out)
        self.assertIn("请在设置页重新启用", out)

    def test_disabling_other_site_does_not_affect_target(self) -> None:
        settings.set_disabled_sites(["v2ex"])
        code, seen, out = self._run_main(["--site", "enshan"])
        self.assertEqual(0, code)
        self.assertEqual(["enshan"], seen)
        self.assertNotIn("已停用站点跳过", out)

    def test_all_sites_disabled_exits_cleanly(self) -> None:
        settings.set_disabled_sites(_ALL_KEYS)
        code, seen, out = self._run_main([])
        self.assertEqual(0, code)
        self.assertEqual([], seen)
        self.assertIn("全部已停用", out)

    # ---------- 三条路径汇聚 ----------
    def test_trigger_path_uses_plain_main_and_is_filtered(self) -> None:
        """面板「立即签到」和开机脚本共用 trigger_run()，命令无站点参数，靠 main.py 过滤。"""
        settings.set_disabled_sites(["enshan"])
        captured: dict = {}

        class FakeProc:
            def wait(self, timeout=None) -> int:
                return 0

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            return FakeProc()

        with mock.patch.object(server, "_acquire_lock", return_value=True), \
             mock.patch.object(server, "_release_lock"), \
             mock.patch.object(store, "set_run_state"), \
             mock.patch.object(store, "clear_run_state"), \
             mock.patch.object(server.subprocess, "Popen", side_effect=fake_popen):
            ok, message = server.trigger_run()

        self.assertTrue(ok, message)
        cmd = list(captured.get("cmd", []))
        self.assertNotIn("--site", cmd)
        self.assertNotIn("--exclude-site", cmd)
        self.assertEqual("main.py", cmd[-1])
        # trigger 启动的正是无参数 main.py，下面这条等价于它实际跑起来的路径。
        code, seen, out = self._run_main([])
        self.assertEqual(0, code)
        self.assertNotIn("enshan", seen)

    # ---------- API 校验 / GET 回显 ----------
    def _post(self, payload: dict) -> tuple[int, dict]:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        handler = _FakeHandler("POST", "/api/settings", raw)
        with mock.patch.object(server.Handler, "_authed", return_value=True):
            handler.do_POST()
        return handler.response()

    def _get(self, path: str) -> tuple[int, dict]:
        handler = _FakeHandler("GET", path)
        with mock.patch.object(server.Handler, "_authed", return_value=True):
            handler.do_GET()
        return handler.response()

    def test_api_rejects_non_list(self) -> None:
        settings.set_disabled_sites(["enshan"])
        code, data = self._post({"disabled_sites": "enshan"})
        self.assertEqual(400, code)
        self.assertFalse(data.get("ok"))
        self.assertEqual(["enshan"], settings.disabled_sites())

    def test_api_ignores_unknown_keys(self) -> None:
        code, data = self._post(
            {"disabled_sites": [" ENSHAN ", "not-a-site", "<script>alert(1)</script>", ""]}
        )
        self.assertEqual(200, code)
        self.assertTrue(data.get("ok"))
        self.assertEqual(["enshan"], settings.disabled_sites())

    def test_api_does_not_touch_auto_run_exclude(self) -> None:
        settings.set_auto_run_excluded(["v2ex"])
        code, _ = self._post({"disabled_sites": ["enshan"]})
        self.assertEqual(200, code)
        self.assertEqual(["v2ex"], settings.auto_run_excluded())
        self.assertEqual(["enshan"], settings.disabled_sites())

    def test_get_settings_echoes_disabled(self) -> None:
        settings.set_disabled_sites(["enshan"])
        code, data = self._get("/api/settings")
        self.assertEqual(200, code)
        self.assertEqual(["enshan"], data["schedule"]["disabled"])
        self.assertEqual([], data["schedule"]["exclude"])
        code, status = self._get("/api/status")
        self.assertEqual(200, code)
        self.assertEqual(["enshan"], status["schedule"]["disabled"])

    def test_schedule_payload_exposes_disabled(self) -> None:
        settings.set_disabled_sites(["enshan"])
        self.assertEqual(["enshan"], server.schedule_payload()["disabled"])


if __name__ == "__main__":
    unittest.main()
