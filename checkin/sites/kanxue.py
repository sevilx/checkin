"""看雪论坛（bbs.kanxue.com）：自定义 JSON 签到接口，不是 Discuz 的 k_misign 插件。

为什么不能照抄福利吧 / 卡饭
----------------------------
看雪底层确实是 Discuz X，但签到没走 plugin.php，也没有
`<div id="messagetext">` 提示块，而是两个独立的 AJAX 接口：

* 签到 ``POST https://bbs.kanxue.com/user-signin.htm``
  - ``{"code": "0", "message": "5"}`` → 成功，message 是本次获得的雪币数；
  - ``{"code": "-1", "message": "您今日已签到成功"}`` → 今日已签到。
* 状态 ``GET https://bbs.kanxue.com/user-is_signin.htm``
  - ``code == "0"`` 且 message 含"已签到" → 今日已签；``code == "1"`` → 未签。

所以判据**只看 JSON 的 code/message**，绝不能套用福利吧那种"只认 messagetext
块、不扫全文"的逻辑 —— 看雪根本没有这个块，扫它只会永远判不出来。

csrf_token：早期（2021）脚本 POST `csrf_token=xxx`；近两年（2024—2025）多个
脚本证实可直接 POST 空参数。本实现从首页尽量抠出 csrf_token 带上，抠不到就空 POST，
两种版本都能工作。

老域名 bbs.pediy.com 与 bbs.kanxue.com 指向同一个站。
"""

from __future__ import annotations

import re

from .. import discuz
from ..core import Line, NAV_HEADERS, Site, XHR_HEADERS, looks_blocked

BASE = "https://bbs.kanxue.com"
HOME = f"{BASE}/"
SIGN_URL = f"{BASE}/user-signin.htm"
STATUS_URL = f"{BASE}/user-is_signin.htm"
SITE_NAME = "看雪"

# 签到接口要带 AJAX 头，否则可能被当成普通请求跳去登录页
SIGN_HEADERS = {
    **XHR_HEADERS,
    "Accept": "application/json, text/plain, */*",
    "Origin": BASE,
    "Referer": HOME,
    "X-Requested-With": "XMLHttpRequest",
}

# 首页里的 csrf_token（有就带上；近两年的看雪已不需要）
CSRF_PATTERNS = (
    re.compile(r'name=["\']csrf_token["\'][^>]*?value=["\']([^"\']+)["\']', re.I),
    re.compile(r'value=["\']([^"\']+)["\'][^>]*?name=["\']csrf_token["\']', re.I),
    re.compile(r'["\']csrf_token["\']\s*[:=]\s*["\']([^"\']+)["\']', re.I),
)

LOGIN_HINTS = discuz.GUEST_HINTS
DONE_HINTS = ("已签到", "已经签到", "重复签到", "无需重复", "今日已签")
OK_HINTS = ("签到成功", "签到完成", "签到获得", "获得雪币")

CONSEC = re.compile(r"连续签到[^0-9]{0,6}(\d+)[^0-9]{0,4}天")
TOTAL = re.compile(r"累计签到[^0-9]{0,6}(\d+)[^0-9]{0,4}天")

# 看雪专用登录判据 —— 实测「登录页独有、游客页不出现」的两个 DOM 标记。
# 1) <a class="... logout ..."> 退出入口；logout 必须是独立单词，避免命中 logoutxx 之类。
#    用反向引用 \1 保证 class 属性引号成对，兼容单引号 / 双引号。
KX_LOGOUT_LINK = re.compile(
    r"<a\b[^>]*\bclass\s*=\s*([\"'])[^\"']*\blogout\b[^\"']*\1[^>]*>",
    re.I,
)
# 2) passport 个人中心链接。
KX_USER_CENTER = re.compile(r"passport\.kanxue\.com/user-center\.htm", re.I)

# 下面两个只用于「取昵称」，**不是**登录判据（游客页同样有 nav_user_item 区块）。
KX_NAV_USER_ITEM = re.compile(
    r"\bclass\s*=\s*([\"'])[^\"']*\bnav_user_item\b[^\"']*\1", re.I
)
KX_ANCHOR_TEXT = re.compile(r"<a\b[^>]*>\s*([^<]{1,60})\s*</a>", re.I)

# 不能当昵称的占位词（参考 discuz._BAD_NICKS，此处不改 discuz.py）。
_BAD_NICKS = {
    "登录", "注册", "退出", "设置", "消息", "提醒", "积分", "用户", "会员",
    "游客", "匿名", "login", "logout", "register",
}
_PLACEHOLDER_WORDS = ("登录", "注册", "退出", "个人中心", "签到")


class Kanxue(Site):
    """看雪论坛每日签到：POST user-signin.htm，解析 JSON 的 code/message。"""

    key = "KANXUE"
    name = "看雪论坛"
    fields = ("cookie",)
    doc = (
        "登录 bbs.kanxue.com → F12 → 网络 → 点一次「签到赚雪币」（或任意请求）"
        "→ 请求标头里的 Cookie 整行复制（含以 _auth 和 _saltkey 结尾的两条）"
    )

    # ------------------------------------------------------------------ #
    @staticmethod
    def _guard(resp, what: str) -> None:
        """对 HTTP 层做硬校验：拦截 / 403 / 5xx 都要给可行动的提示。"""
        if looks_blocked(resp.status_code, resp.text, resp.headers):
            raise RuntimeError(
                f"{what}时被防火墙拦截（HTTP {resp.status_code}），"
                "换个网络或给本站点单独配代理再试"
            )
        if resp.status_code == 403:
            raise RuntimeError(
                f"{what}返回 HTTP 403 —— 看雪对请求头 / IP 敏感，"
                "确认 Cookie 是从浏览器整行复制的，且没有在别处高频请求"
            )
        if resp.status_code >= 500:
            raise RuntimeError(f"{what}返回 HTTP {resp.status_code}，站点可能在维护")
        if resp.status_code != 200:
            raise RuntimeError(f"{what}失败 HTTP {resp.status_code}")

    @staticmethod
    def _json(resp):
        """解析 JSON 对象；非 JSON / 非 dict 返回 None，由调用方给信息量报错。"""
        try:
            data = resp.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _csrf(html: str) -> str:
        """从首页抠 csrf_token，抠不到返回空串（近两年看雪不需要它）。"""
        for pattern in CSRF_PATTERNS:
            found = pattern.search(html)
            if found:
                return found.group(1).strip()
        return ""

    @staticmethod
    def _brief(data: dict) -> str:
        """把 JSON 拍平成一行短文本，供日志与附加信息正则使用。"""
        return " ".join(
            f"{key}={value}"
            for key, value in data.items()
            if isinstance(value, (str, int, float))
        )[:300]

    # ------------------------------------------------------------------ #
    @classmethod
    def _classify(cls, data: dict) -> tuple[str, str]:
        """判签到结果，返回 (状态, 提示语)；状态：ok / done / login / unknown。"""
        code = str(data.get("code", "")).strip()
        message = str(data.get("message", "") or "").strip()

        # 掉登录：明确的游客提示优先，别把它误报成签到成功
        if any(hint in message for hint in LOGIN_HINTS):
            return "login", message
        if "登录" in message and not any(hint in message for hint in DONE_HINTS):
            return "login", message

        # 已签到：以文案为准（-1 是看雪的"重复签到"码，文案通常是"您今日已签到成功"）
        if any(hint in message for hint in DONE_HINTS):
            return "done", message or "今日已签到"

        # 成功：code=0，message 通常是雪币数（纯数字）
        if code == "0" and (message.isdigit() or any(hint in message for hint in OK_HINTS)):
            return "ok", message

        # -1 但文案为空 / 不认识：如实报 unknown，不静默当成"已签到"掩盖真实失败
        return "unknown", message or f"code={code}"

    # ------------------------------------------------------------------ #
    def _logged_in(self, session, html: str) -> tuple[bool, str]:
        """登录态判据（看雪专用，失败一律 fail-closed）。

        主判据 —— 看雪已改成 passport 单点登录，首页不再渲染标准 Discuz 退出
        链接（`member.php?mod=logging&action=logout`），所以绝不能用
        `discuz.login_verdict()` 判它。实测「登录页独有、游客页不出现」的标记有两个：

        1. `<a ... class="... logout ...">` 退出入口（logout 是独立单词）；
        2. `passport.kanxue.com/user-center.htm` 个人中心链接。

        任一命中即认登录；两个都命中时证据最强。反之
        `/user-logout.htm`（JS 模板静态存在）、`nav_user_item`（两边都有）、
        `"username":"..."`（站点示例值）都**不能**当判据。

        次判据 —— DOM 标记都没命中时才走只读状态接口兜底，且必须是强证据：
        只有 `GET user-is_signin.htm` 返回 code=0 且 message 明确含"已签到"才算。
        游客请求同一接口会得到 `{"code":"1","message":"未签到"}`，code=1 /
        "未签到" 对游客也成立，绝不能当登录证据，否则空 cookie 会被误判为有效。
        探针被拦截 / 超时 / 未知 code 都不给"Cookie 已失效"的定论，而是明确报
        "探测失败 / 无法确认"，避免偶发网络抖动被误报成票据失效。
        """
        logout_hit = bool(KX_LOGOUT_LINK.search(html))
        center_hit = bool(KX_USER_CENTER.search(html))
        if logout_hit or center_hit:
            if logout_hit and center_hit:
                why = "Cookie 有效（看雪首页同时有退出入口与个人中心链接）"
            elif logout_hit:
                why = "Cookie 有效（看雪首页有退出登录入口）"
            else:
                why = "Cookie 有效（看雪首页有个人中心链接）"
            return True, why

        try:
            probe = session.get(STATUS_URL, timeout=20, headers=SIGN_HEADERS)
        except Exception as exc:  # noqa: BLE001
            return False, f"登录态探测失败（状态接口连不上：{exc}），无法确认 Cookie 是否有效"
        if looks_blocked(probe.status_code, probe.text, probe.headers):
            return False, f"登录态探测被防火墙拦截（HTTP {probe.status_code}），无法确认 Cookie 是否有效"
        if probe.status_code != 200:
            return False, f"登录态探测失败（状态接口 HTTP {probe.status_code}），无法确认 Cookie 是否有效"
        data = self._json(probe)
        if data is not None:
            code = str(data.get("code", "")).strip()
            message = str(data.get("message", "") or "")
            # 只有 code=0 且明确"已签到"是登录证据；code=1 / "未签到" 游客也返回
            if code == "0" and "已签到" in message:
                return True, "Cookie 有效（签到状态接口显示今日已签到）"
        return False, (
            f"Cookie 已失效或不全：看雪首页既没有退出登录入口，也没有个人中心链接，"
            f"且签到状态接口未显示已签到。{discuz.cookie_hint(SITE_NAME)}"
        )

    @staticmethod
    def _nickname(html: str) -> str:
        """从看雪首页用户区块取真实昵称；取不到返回空串（不影响签到）。

        只在 `_logged_in()` 确认登录之后才调用 —— 游客页同样渲染
        `nav_user_item` 区块和 `"username":"lihuakx"`（站点示例值），所以
        必须先确认登录，再排除「登录 / 注册 / 退出」等占位词。
        """
        windows: list[str] = []
        # 优先：nav_user_item 用户区块，从标记处向后取一段
        for found in KX_NAV_USER_ITEM.finditer(html):
            windows.append(html[found.start(): found.start() + 800])
        # 其次：退出入口附近的 DOM（昵称通常与退出入口在同一用户区块）
        for found in KX_LOGOUT_LINK.finditer(html):
            start = max(0, found.start() - 400)
            windows.append(html[start: min(len(html), found.end() + 120)])

        for window in windows:
            for link in KX_ANCHOR_TEXT.finditer(window):
                name = re.sub(r"\s+", " ", link.group(1)).strip()
                if not name or len(name) > 40:
                    continue
                if name.lower() in _BAD_NICKS:
                    continue
                if any(word in name for word in _PLACEHOLDER_WORDS):
                    continue
                return name
        return ""

    def run(self) -> list[Line]:
        session = self.session(headers={**NAV_HEADERS, "Referer": HOME})

        # 先看首页确认登录态。看雪没有 messagetext 块，登录态靠看雪专用 DOM 标记 + 状态接口兜底
        home = session.get(HOME, timeout=25)
        self._guard(home, "打开论坛首页")
        html = home.text or ""
        ok, why = self._logged_in(session, html)
        if not ok:
            raise RuntimeError(why)

        lines: list[Line] = []
        who = self._nickname(html)
        if who:
            lines.append(Line("账号", who))

        # csrf_token 有就带上，没有就空 POST（近两年的看雪已不需要）
        token = self._csrf(html)
        payload = {"csrf_token": token} if token else {}
        resp = session.post(SIGN_URL, data=payload, timeout=25, headers=SIGN_HEADERS)
        self._guard(resp, "提交签到")

        data = self._json(resp)
        if data is None:
            snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", resp.text or "")).strip()[:160]
            # cookie 失效时接口可能 302 到登录页，requests 跟随后拿到 HTML 而非 JSON
            if any(hint in snippet for hint in LOGIN_HINTS) or "登录" in snippet:
                raise RuntimeError(
                    f"签到被拒：需要登录 —— Cookie 已失效，{discuz.cookie_hint(SITE_NAME)}"
                )
            raise RuntimeError(
                "签到结果无法判断：接口返回的不是 JSON。"
                f"内容：{snippet or '（空）'} —— 可能是接口改版或被拦截，请手动去站点确认"
            )

        state, message = self._classify(data)
        if state == "login":
            raise RuntimeError(
                f"签到被拒：{message or '需要登录'} —— Cookie 已失效，{discuz.cookie_hint(SITE_NAME)}"
            )
        if state == "unknown":
            raise RuntimeError(
                "签到结果无法判断（既没看到成功也没看到已签到）。"
                f"接口返回：{self._brief(data) or '（空）'} —— 请手动去站点确认"
            )

        if state == "done":
            lines.append(Line("签到", message or "今日已签到"))
        else:
            coin = message.strip()
            lines.append(
                Line("签到", f"签到成功，获得 {coin} 雪币" if coin.isdigit() else (message or "签到成功"))
            )

        # 附加信息：看雪主要返回雪币，连续 / 累计天数能解析到就显示，解析不到不报错
        brief = self._brief(data)
        for name, pattern, unit in (("连续签到", CONSEC, "天"), ("累计签到", TOTAL, "天")):
            found = pattern.search(message) or pattern.search(brief)
            if found:
                lines.append(Line(name, f"{found.group(1)} {unit}"))
        return lines

    # ------------------------------------------------------------------ #
    def verify(self) -> tuple[bool, str]:
        """只读检测：拉首页用看雪专用 DOM 标记判登录，不触发签到。"""
        session = self.session(headers={**NAV_HEADERS, "Referer": HOME})
        try:
            resp = session.get(HOME, timeout=20)
        except Exception as exc:  # noqa: BLE001
            return False, f"连不上站点：{exc}"
        if looks_blocked(resp.status_code, resp.text, resp.headers):
            return False, f"被防火墙拦截（HTTP {resp.status_code}）"
        if resp.status_code != 200:
            return False, f"检测失败：HTTP {resp.status_code}"
        return self._logged_in(session, resp.text or "")
