"""LinuxDo CF 挑战修复的桩测试（只依赖标准库，不联网、不读真实凭据）。

运行：
    python -B -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from checkin import core
from checkin.sites.linuxdo import LinuxDo

FF_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:160.0) "
    "Gecko/20100101 Firefox/160.0"
)


class StubResponse:
    """最小响应桩：只需要 status_code / text / headers 三个属性。"""

    def __init__(self, status_code: int = 200, text: str = "", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


def make_site(ua: str = FF_UA, keep_cf: str = "1") -> LinuxDo:
    """用假 cookie 构造站点实例，绝不接触真实凭据。"""
    return LinuxDo({"cookie": "_t=FAKE; cf_clearance=FAKE", "ua": ua, "keep_cf": keep_cf})


class TestCfChallenge404(unittest.TestCase):
    """今天失败的直接原因：404 + cf-ray + 空 body 必须判为挑战并触发轮换。"""

    def test_404_cf_ray_empty_body_is_blocked(self):
        site = make_site()
        resp = StubResponse(404, "", {"cf-ray": "abc-def", "server": "cloudflare"})
        self.assertTrue(site.is_blocked(resp))

    def test_404_server_cloudflare_only_is_blocked(self):
        site = make_site()
        resp = StubResponse(404, "", {"server": "cloudflare"})
        self.assertTrue(site.is_blocked(resp))

    def test_discourse_404_json_is_not_blocked(self):
        site = make_site()
        body = '{"current_user": null, "error_type": "not_logged_in"}'
        resp = StubResponse(404, body, {"cf-ray": "x", "server": "cloudflare"})
        self.assertFalse(site.is_blocked(resp))

    def test_plain_404_without_cf_headers_is_not_blocked(self):
        site = make_site()
        self.assertFalse(site.is_blocked(StubResponse(404, "not found", {})))

    def test_core_predicate_unchanged_for_other_sites(self):
        """core.looks_blocked 判据未改：404+cf-ray 在基类仍不算拦截。"""
        resp = StubResponse(404, "", {"cf-ray": "x", "server": "cloudflare"})
        self.assertFalse(core.looks_blocked(404, "", resp.headers))
        base = core.Site({"cookie": "a=b"})
        self.assertFalse(base.is_blocked(resp))

    def test_browser_request_rotates_on_cf_404(self):
        """404 挑战必须换下一个指纹，而不是第一个指纹失败就抛错。"""
        saved = core.cffi_requests
        core.cffi_requests = object()
        try:
            site = make_site()
            calls: list[str | None] = []

            class First:
                def get(self, url, **kwargs):
                    return StubResponse(404, "", {"cf-ray": "x", "server": "cloudflare"})

            class Second:
                def get(self, url, **kwargs):
                    return StubResponse(200, "{}")

            def fake_session(headers=None, cookie=None, browser=None):
                calls.append(browser)
                return First() if browser == "firefox155" else Second()

            site.session = fake_session
            resp, _ = site.browser_request(lambda sess: sess.get("https://example.test"))
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(calls, ["firefox155", "firefox154"])
        finally:
            core.cffi_requests = saved


class TestFingerprints(unittest.TestCase):
    """Firefox 家族纯净化 + client hints 裁剪。"""

    def setUp(self):
        self._saved = core.cffi_requests
        core.cffi_requests = object()  # 模拟已安装 curl_cffi，impersonates() 走指纹分支

    def tearDown(self):
        core.cffi_requests = self._saved

    def test_firefox_branch_has_no_chrome(self):
        actual = make_site().impersonates()
        self.assertEqual(
            actual,
            ("firefox155", "firefox154", "firefox153", "firefox144", "firefox133"),
        )
        self.assertFalse(any("chrome" in name for name in actual))

    def test_chrome_branch_unchanged(self):
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/141.0.0.0 Safari/537.36"
        self.assertEqual(
            make_site(ua=ua).impersonates(),
            ("chrome120", "chrome110", "firefox155"),
        )

    def test_no_ua_keeps_original_rotation(self):
        self.assertEqual(
            make_site(ua="").impersonates(),
            ("safari15_5", "chrome120", "chrome110"),
        )

    def test_sec_ch_dropped_for_non_chromium(self):
        headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Sec-CH-UA": '"Chromium";v="141"',
            "Sec-CH-UA-Mobile": "?0",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
        }
        for browser in ("firefox155", "safari15_5", "tor145"):
            with self.subTest(browser=browser):
                out = core._fingerprint_headers(headers, browser)
                self.assertFalse(any(k.lower().startswith("sec-ch-") for k in out))
                self.assertFalse(any(k.lower().startswith("sec-fetch-") for k in out))
                self.assertEqual(out["X-Requested-With"], "XMLHttpRequest")
        out_chrome = core._fingerprint_headers(headers, "chrome120")
        self.assertIn("Sec-Fetch-Dest", out_chrome)

    def test_curl_cffi_version_parsing(self):
        # curl_cffi_version() 优先读顶层 _curl_cffi_pkg 的 __version__；本机装了
        # curl_cffi 时它真实的 0.15.0 会盖住下面对 requests 子模块的桩，导致这条
        # 与环境无关的解析测试在装了依赖的机器上必挂。清空顶层包再测解析逻辑，
        # 退出时恢复，不影响同目录 test_version_read_from_top_level_package。
        saved_pkg, saved_req = core._curl_cffi_pkg, core.cffi_requests
        core._curl_cffi_pkg = None
        try:
            class Fake:
                __version__ = "0.17.0b1"

            core.cffi_requests = Fake
            self.assertEqual(core.curl_cffi_version(), (0, 17, 0))

            class Old:
                __version__ = "0.15.0"

            core.cffi_requests = Old
            self.assertEqual(core.curl_cffi_version(), (0, 15, 0))
        finally:
            core._curl_cffi_pkg, core.cffi_requests = saved_pkg, saved_req


class TestExceptionVisibility(unittest.TestCase):
    """抛异常的指纹必须出现在 tried 提示里；旧版本要给升级提示。"""

    def test_exception_fingerprint_shown_in_hint(self):
        saved = core.cffi_requests
        core.cffi_requests = object()
        try:
            class StubSession:
                def get(self, url, **kwargs):
                    return StubResponse(404, "Attention Required! Cloudflare", {"cf-ray": "x"})

            class Boom(core.Site):
                key = "BOOM"
                cf_impersonates = ("firefox155", "chrome120")

                def session(self, headers=None, cookie=None, browser=None):
                    if browser == "firefox155":
                        raise ValueError("unsupported fingerprint")
                    return StubSession()

            with self.assertRaises(RuntimeError) as ctx:
                Boom({"cookie": "a=b"}).browser_request(
                    lambda sess: sess.get("https://example.test")
                )
            message = str(ctx.exception)
            self.assertIn("firefox155→EXC:ValueError", message)
            self.assertIn("chrome120→HTTP 404", message)
        finally:
            core.cffi_requests = saved

    def test_old_version_note_in_hint(self):
        saved = core.cffi_requests

        class Old:
            __version__ = "0.15.0"

        core.cffi_requests = Old
        try:
            hint = core.Site({"cookie": "a=b"}).cf_hint([("firefox155", 404)])
            self.assertIn("curl_cffi 0.15.0 低于 0.17", hint)
        finally:
            core.cffi_requests = saved


class TestCfHintWording(unittest.TestCase):
    """CF 提示文案不得把用户引离 cookie 新鲜度（只改文案，不改判据）。"""

    def test_non_429_hint_does_not_rule_out_cookie(self):
        hint = core.Site({"cookie": "a=b"}).cf_hint(
            [("firefox155", 404), ("firefox154", 404)]
        )
        lowered = hint.lower()
        # 两句武断断言必须消失
        self.assertNotIn("这不是 cookie 的问题", lowered)
        self.assertNotIn("请求根本没到站点服务器", lowered)
        # 必须把低成本的 cookie 新鲜度 / 重新同步列进排查项
        self.assertIn("cookie 新鲜度", lowered)
        self.assertIn("重新同步", lowered)
        # 原有几条可能仍在，且 tried 明细照常回显
        self.assertIn("出口 ip", lowered)
        self.assertIn("cf_clearance", lowered)
        self.assertIn("配代理", hint)
        self.assertIn("firefox155→HTTP 404", hint)
        self.assertIn("firefox154→HTTP 404", hint)

    def test_core_hint_keep_cf_no_contradiction(self):
        """keep_cf=1 且含 cf_clearance 时，core 通用提示不能再写"默认已丢掉"（用户实测反馈的措辞矛盾）。"""
        kept = core.Site({"cookie": "_t=FAKE; cf_clearance=FAKE", "keep_cf": "1"}).cf_hint(
            [("firefox155", 403), ("firefox154", 403)]
        )
        self.assertNotIn("默认已经帮你丢掉", kept)
        self.assertIn("keep_cf=1", kept)
        self.assertIn("keep_cf=0", kept)

    def test_core_hint_default_still_says_dropped(self):
        """默认（keep_cf 关）时仍保留"默认丢掉"那句，避免改变其它站点的既有提示。"""
        default = core.Site({"cookie": "_t=FAKE; cf_clearance=FAKE"}).cf_hint(
            [("firefox155", 403)]
        )
        self.assertIn("默认已经帮你丢掉", default)

    def test_429_hint_wording_unchanged(self):
        expected = (
            "被限流了（每种浏览器指纹都是 HTTP 429）。这不是 cookie 失效，一般也不是封号：\n"
            "1) 短时间内请求太密 —— 隔 1~2 分钟再跑一次；\n"
            "2) 同一个出口 IP 上还有别的程序在打这个站（NAS 上的旧容器、别的签到脚本），换代理或停掉；\n"
            "3) 登录 / 浏览频率过高同样会触发，把执行时间隔开一点。"
        )
        hint = core.Site({"cookie": "a=b"}).cf_hint(
            [("firefox155", 429), ("firefox154", 429)]
        )
        self.assertEqual(hint, expected)

    def test_linuxdo_cf_block_message_mentions_cookie_freshness(self):
        from checkin.sites import linuxdo

        for kept_cf in (False, True):
            with self.subTest(kept_cf=kept_cf):
                msg = linuxdo._cf_block_message(404, kept_cf=kept_cf).lower()
                self.assertNotIn("这不是登录令牌失效", msg)
                self.assertNotIn("别反复重登 cookie", msg)
                self.assertIn("cookie 新鲜度", msg)
                self.assertIn("重新同步", msg)

    def test_linuxdo_cf_hint_keeps_keep_cf_note(self):
        hint = make_site().cf_hint([("firefox155", 404), ("firefox154", 404)])
        self.assertIn("[keep_cf=1 注意]", hint)
        self.assertIn("cf_clearance", hint)
        self.assertNotIn("这不是 cookie 的问题", hint.lower())

    def test_linuxdo_guard_message_mentions_cookie_freshness(self):
        site = make_site()
        # 站点正常拒绝（非 CF 挑战）：Discourse 未登录 JSON
        resp = StubResponse(
            404,
            '{"current_user": null, "error_type": "not_logged_in"}',
            {"cf-ray": "x", "server": "cloudflare"},
        )
        with self.assertRaises(RuntimeError) as ctx:
            site._guard(resp, kept_cf=True)
        msg = str(ctx.exception).lower()
        self.assertIn("cookie 新鲜度", msg)
        self.assertIn("重新同步", msg)
        self.assertNotIn("这不是登录令牌失效", msg)


class TestDiagnoseScript(unittest.TestCase):
    """诊断脚本的参数与脱敏边界（不联网）。"""

    def test_new_args_are_parsed(self):
        from tools import diagnose_proxy

        saved = sys.argv
        sys.argv = [
            "diagnose_proxy.py", "--check-login",
            "--impersonate", "firefox155", "--ua", "UA-TEST",
        ]
        try:
            args = diagnose_proxy._parse_args()
            self.assertTrue(args.check_login)
            self.assertEqual(args.impersonate, "firefox155")
            self.assertEqual(args.ua, "UA-TEST")
            self.assertEqual(diagnose_proxy.MATRIX_IMPERSONATES, ("firefox155", "chrome120"))
        finally:
            sys.argv = saved

    def test_safe_error_never_leaks_proxy_credentials(self):
        from tools import diagnose_proxy

        secret_url = "socks5://user:SECRET_VALUE@proxy.example.invalid:1080"
        self.assertEqual(
            diagnose_proxy._safe_error(RuntimeError(secret_url)), "RuntimeError"
        )

    def test_version_read_from_top_level_package(self):
        """__version__ 挂在顶层 curl_cffi 包，不能只读 requests 子模块。"""
        saved_pkg, saved_req = core._curl_cffi_pkg, core.cffi_requests

        class TopWithVersion:
            __version__ = "0.17.0"

        class ReqNoVersion:
            pass  # 子模块没有 __version__（真实环境的样子）

        try:
            core._curl_cffi_pkg = TopWithVersion
            core.cffi_requests = ReqNoVersion
            self.assertEqual(core.curl_cffi_version(), (0, 17, 0))
            # 顶层没有时仍能退回子模块（兼容只在子模块挂版本号的环境）
            class ReqWithVersion:
                __version__ = "0.17.0b1"

            core._curl_cffi_pkg = None
            core.cffi_requests = ReqWithVersion
            self.assertEqual(core.curl_cffi_version(), (0, 17, 0))
        finally:
            core._curl_cffi_pkg, core.cffi_requests = saved_pkg, saved_req

    def test_proxy_from_args_reads_account_level_proxy(self):
        """面板账号卡片里的代理（account.proxy）必须被诊断脚本读到，否则复现不了。"""
        from tools import diagnose_proxy

        class Args:
            proxy = ""

        saved = os.environ.get("DIAG_PROXY"), os.environ.get("GLOBAL_PROXY")
        os.environ.pop("DIAG_PROXY", None)
        os.environ.pop("GLOBAL_PROXY", None)
        try:
            from checkin import settings

            orig = settings.site_accounts
            settings.site_accounts = lambda key: [
                {"proxy": "socks5h://proxy.example.invalid:1080"}
            ]
            try:
                got = diagnose_proxy._proxy_from_args(Args())
                self.assertEqual(got, "socks5h://proxy.example.invalid:1080")
            finally:
                settings.site_accounts = orig
        finally:
            for name, value in zip(("DIAG_PROXY", "GLOBAL_PROXY"), saved):
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_proxy_from_args_cli_overrides_panel(self):
        """命令行代理优先级最高。"""
        from tools import diagnose_proxy

        class Args:
            proxy = "http://cli.example.invalid:8080"

        self.assertEqual(
            diagnose_proxy._proxy_from_args(Args()), "http://cli.example.invalid:8080"
        )


class TestSigninFullHeaders(unittest.TestCase):
    """诊断必须复用真正签到的完整请求头，不能再发裸 Cookie+UA。"""

    def test_headers_match_real_signin_business_headers(self):
        """完整头必须含签到那套业务头，且不含已裁剪的客户端提示。"""
        from tools import diagnose_proxy

        headers = diagnose_proxy._signin_headers("firefox155", FF_UA, kept_cf=True)
        # 签收 _headers() 注入的业务头一个都不能少
        self.assertEqual(headers.get("X-Requested-With"), "XMLHttpRequest")
        self.assertEqual(headers.get("Referer"), "https://linux.do/")
        self.assertEqual(headers.get("Origin"), "https://linux.do")
        self.assertEqual(
            headers.get("Accept"), "application/json, text/javascript, */*; q=0.01"
        )
        self.assertEqual(headers.get("Accept-Language"), "zh-CN,zh;q=0.9,en;q=0.8")
        # 指纹模式下这些特征头交给 curl_cffi 自己发
        self.assertFalse(any(k.lower().startswith("sec-ch-") for k in headers))
        self.assertFalse(any(k.lower().startswith("sec-fetch-") for k in headers))

    def test_ua_injected_only_when_kept_cf(self):
        """UA 注入规则与 core.cf_headers 一致：仅 kept_cf 且 ua 非空。"""
        from tools import diagnose_proxy

        headers_kept = diagnose_proxy._signin_headers("firefox155", FF_UA, kept_cf=True)
        self.assertEqual(headers_kept.get("User-Agent"), FF_UA)
        headers_dropped = diagnose_proxy._signin_headers("firefox155", FF_UA, kept_cf=False)
        self.assertNotIn("User-Agent", headers_dropped)
        headers_no_ua = diagnose_proxy._signin_headers("firefox155", "", kept_cf=True)
        self.assertNotIn("User-Agent", headers_no_ua)

    def test_full_headers_equal_real_site_headers_after_fingerprint(self):
        """诊断头应与真正站点 _headers() 经指纹裁剪后的结果逐项相等。"""
        from tools import diagnose_proxy

        site = make_site()  # keep_cf=1, ua=FF_UA
        real = site._headers(kept_cf=True)  # cf_headers 已注入 ua
        real = core._fingerprint_headers(real, "firefox155")
        diag = diagnose_proxy._signin_headers("firefox155", FF_UA, kept_cf=True)
        self.assertEqual(diag, real)

    def test_field_presence_whitelist_covers_tickets_and_token(self):
        """--check-login 的字段白名单必须覆盖 _t 与两张会话票据，且不回显值。"""
        from tools import diagnose_proxy

        for name in ("_t", "_forum_session", "cf_clearance",
                     "linux_do_credit_session_id", "linux_do_cdk_session_id"):
            self.assertIn(name, diagnose_proxy.FIELD_PRESENCE)
        # 白名单里只有字段名，不含任何值型占位符
        self.assertTrue(all("=" not in name for name in diagnose_proxy.FIELD_PRESENCE))

    def test_matrix_is_opt_in(self):
        """--matrix 默认关闭；显式给出才开启。"""
        from tools import diagnose_proxy

        argv = sys.argv
        try:
            sys.argv = ["diagnose_proxy.py", "--check-login"]
            self.assertFalse(diagnose_proxy._parse_args().matrix)
            sys.argv = ["diagnose_proxy.py", "--check-login", "--matrix"]
            self.assertTrue(diagnose_proxy._parse_args().matrix)
        finally:
            sys.argv = argv


if __name__ == "__main__":
    unittest.main()
