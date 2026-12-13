"""站点级「参与定时」开关的回归测试。

覆盖三条硬约束：
1. 默认没有排除项时行为完全等同现状（全部站点参与）；
2. scheduler 定时链路把排除集合通过 --exclude-site 传给 main.py；
3. 面板「立即签到」/ 开机脚本走的 trigger_run() 永远不传 --exclude-site，跑全站点。

不联网、不真签到、不碰真实 data/：DATA_DIR 全部指向临时目录。

运行：
    python -B -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as main_mod  # noqa: E402
from checkin import schedule, scheduler, settings, store  # noqa: E402
from checkin.sites import BY_KEY  # noqa: E402
from panel import server  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="checkin-auto-run-test-"))
_ALL_KEYS = sorted(key.lower() for key in BY_KEY)


class TestAutoRunExclude(unittest.TestCase):
    """存储 + 定时链路 + 手动链路的隔离。"""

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
        """没有任何配置时，全部站点参与定时（现状行为不变）。"""
        self.assertEqual([], settings.auto_run_excluded())

    def test_save_normalizes_and_dedupes(self) -> None:
        settings.set_auto_run_excluded([" LINUXDO ", "V2EX", "linuxdo"])
        self.assertEqual(["linuxdo", "v2ex"], settings.auto_run_excluded())

    def test_empty_set_removes_key(self) -> None:
        settings.set_auto_run_excluded(["linuxdo"])
        settings.set_auto_run_excluded([])
        self.assertEqual([], settings.auto_run_excluded())
        self.assertNotIn(settings.AUTO_RUN_EXCLUDE_KEY, settings.load())

    def test_schedule_save_does_not_clobber_exclude(self) -> None:
        """排除集合存在顶层，保存时间表不能把它抹掉。"""
        settings.set_auto_run_excluded(["linuxdo"])
        schedule.save(True, "09:10")
        self.assertEqual(["linuxdo"], settings.auto_run_excluded())

    # ---------- main.py 站点选择 ----------
    def _run_main(self, argv: list[str]) -> tuple[int, list[str]]:
        seen: list[str] = []

        def fake_collect(site_cls, cfg):
            seen.append(site_cls.key.lower())
            return []

        with mock.patch.object(main_mod, "load_env_file"), \
             mock.patch.object(main_mod, "load_file_config", return_value={}), \
             mock.patch.object(main_mod, "enabled_sites", return_value=None), \
             mock.patch.object(main_mod, "collect_accounts", side_effect=fake_collect), \
             mock.patch.object(main_mod.store, "save_results"), \
             mock.patch.object(main_mod, "send"), \
             contextlib.redirect_stdout(io.StringIO()):
            code = main_mod.main(argv)
        return code, seen

    def test_no_exclude_runs_all_sites(self) -> None:
        code, seen = self._run_main([])
        self.assertEqual(0, code)
        self.assertEqual(_ALL_KEYS, sorted(seen))

    def test_exclude_skips_only_named_sites(self) -> None:
        code, seen = self._run_main(["--exclude-site", "linuxdo,V2EX"])
        self.assertEqual(0, code)
        self.assertEqual(
            [key for key in _ALL_KEYS if key not in ("linuxdo", "v2ex")],
            sorted(seen),
        )

    def test_explicit_site_wins_over_exclude(self) -> None:
        """手动 --site 是硬约束：即使被排除也照跑。"""
        code, seen = self._run_main(["--site", "linuxdo", "--exclude-site", "linuxdo,v2ex"])
        self.assertEqual(0, code)
        self.assertEqual(["linuxdo"], seen)

    def test_excluding_every_site_does_not_fall_back_to_all(self) -> None:
        """picked=[] 不能被真值判断退化成「跑全部」。"""
        code, seen = self._run_main(["--exclude-site", ",".join(_ALL_KEYS)])
        self.assertEqual(0, code)
        self.assertEqual([], seen)

    # ---------- scheduler 定时链路 ----------
    def _scheduled_cmd(self, excluded: list[str]) -> list[str]:
        settings.set_auto_run_excluded(excluded)
        captured: dict = {}

        def fake_call(cmd, **kwargs):
            captured["cmd"] = cmd
            return 0

        with mock.patch.object(store, "acquire_run_lock", return_value=True), \
             mock.patch.object(store, "release_run_lock"), \
             mock.patch.object(store, "set_run_state"), \
             mock.patch.object(store, "clear_run_state"), \
             mock.patch.object(scheduler.subprocess, "call", side_effect=fake_call):
            self.assertEqual(0, scheduler.run_checkin("scheduler"))
        return list(captured.get("cmd", []))

    def test_scheduler_without_exclude_matches_current_behavior(self) -> None:
        cmd = self._scheduled_cmd([])
        self.assertNotIn("--exclude-site", cmd)
        self.assertEqual("main.py", cmd[-1])

    def test_scheduler_passes_exclude_to_main(self) -> None:
        cmd = self._scheduled_cmd(["linuxdo"])
        self.assertIn("--exclude-site", cmd)
        self.assertEqual("linuxdo", cmd[cmd.index("--exclude-site") + 1])

    # ---------- 手动 / API 链路 ----------
    def test_manual_trigger_never_passes_exclude(self) -> None:
        """面板「立即签到」和开机脚本共用 trigger_run()，必须跑全站点。"""
        settings.set_auto_run_excluded(["linuxdo"])
        captured: dict = {}

        class FakeProc:
            def wait(self, timeout=None) -> int:
                return 0

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            return FakeProc()

        # server.py 在导入时把 store 的两个锁函数绑定成模块别名，trigger_run() 调的是别名；
        # 必须 mock 别名，否则真实锁会落在 data/.run.lock 并残留。
        with mock.patch.object(server, "_acquire_lock", return_value=True), \
             mock.patch.object(server, "_release_lock"), \
             mock.patch.object(store, "set_run_state"), \
             mock.patch.object(store, "clear_run_state"), \
             mock.patch.object(server.subprocess, "Popen", side_effect=fake_popen):
            ok, message = server.trigger_run()

        self.assertTrue(ok, message)
        cmd = list(captured.get("cmd", []))
        self.assertNotIn("--exclude-site", cmd)
        self.assertEqual("main.py", cmd[-1])

    def test_api_ignores_unknown_site_keys(self) -> None:
        saved = server.save_auto_run_excluded([" LINUXDO ", "not-a-site", "<script>alert(1)</script>"])
        self.assertEqual(["linuxdo"], saved)
        self.assertEqual(["linuxdo"], settings.auto_run_excluded())

    def test_settings_payload_exposes_exclude(self) -> None:
        settings.set_auto_run_excluded(["linuxdo"])
        self.assertEqual(["linuxdo"], server.schedule_payload()["exclude"])


if __name__ == "__main__":
    unittest.main()
