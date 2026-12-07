"""签到核心：站点基类、结果结构、HTTP 会话、cookie 解析、日志脱敏。

设计原则
--------
* 一个站点 = 一个 `Site` 子类，实现 `run()` 返回若干 `Line`；
* 站点自己抛异常就代表失败，由 `main.py` 统一捕获，不会因为一个站点崩掉整轮；
* 所有 HTTP 请求都显式设置 timeout，避免 GitHub Actions 里挂死。
"""

from __future__ import annotations

import json
import os
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

import requests

from . import settings

# curl_cffi 是可选依赖：它用 BoringSSL 复刻 Chrome / Safari 的 TLS(JA3) + HTTP/2 指纹。
# 像 NodeSeek、LinuxDo 这种挂了 Cloudflare 的站点，光拼请求头没用 —— Cloudflare 会先看
# TLS 握手长什么样，requests 的握手特征太"像脚本"，直接挑战或 403。
try:  # pragma: no cover - 取决于运行环境是否装了可选依赖
    import curl_cffi as _curl_cffi_pkg  # type: ignore  # __version__ 挂在顶层包
    from curl_cffi import requests as cffi_requests  # type: ignore
except Exception:  # noqa: BLE001
    _curl_cffi_pkg = None
    cffi_requests = None


def has_curl_cffi() -> bool:
    return cffi_requests is not None


def curl_cffi_version() -> tuple[int, ...] | None:
    """返回 curl_cffi 的版本元组（0.17.0 → (0, 17, 0)）；未安装或读不到返回 None。

    只取前三段数字，兼容 0.17.0b1 这类带预发布后缀的版本串。诊断提示用它判断
    firefox153/154/155 指纹是否可用（这三个目标自 0.17 起才被原生支持）。
    """
    if cffi_requests is None:
        return None
    # __version__ 在顶层 curl_cffi 包上，curl_cffi.requests 子模块通常没有；
    # 先读顶层包，再退回子模块（兼容只在子模块挂版本号的环境）。
    raw = str(
        getattr(_curl_cffi_pkg, "__version__", "") or getattr(cffi_requests, "__version__", "") or ""
    )
    parts: list[int] = []
    for chunk in raw.split(".")[:3]:
        match = re.match(r"^(\d+)", chunk)
        if not match:
            break
        parts.append(int(match.group(1)))
    return tuple(parts) if parts else None


DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)

TIMEOUT = 20

# 真实浏览器会带的一组请求头。Cloudflare 之类的风控会看这些字段，
# 只发 User-Agent 的裸请求很容易被判定成脚本，直接 403。
_CH_UA = '"Chromium";v="141", "Google Chrome";v="141", "Not?A_Brand";v="24"'

NAV_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Sec-CH-UA": _CH_UA,
    "Sec-CH-UA-Mobile": "?0",
    "Sec-CH-UA-Platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

XHR_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Sec-CH-UA": _CH_UA,
    "Sec-CH-UA-Mobile": "?0",
    "Sec-CH-UA-Platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}

# Cloudflare / WAF 拦截页的特征串，按特异性分成两组。
# 高特异性：这些词几乎只出现在 CF 的挑战 / 拦截页里，即使 CF 把拦截页的响应码
# 自定义成 404 也能认出来；正常站点的 404 / 200 正文不会命中。
_HIGH_SPECIFIC_BLOCK_MARKERS = (
    "cf-error-details",
    "attention required",
    "just a moment",
    "enable javascript and cookies",
    "cf_chl_opt",
    "cf_clearance",
)
# 弱标记：普通站点的正常 404 页也可能写着 "cloudflare" / "access denied"，
# 因此只在原本就异常的状态码（403/429/503）下才纳入判据，避免误伤。
_WEAK_BLOCK_MARKERS = (
    "cloudflare",
    "access denied",
)
# 保留原名字，含义 = 高特异性 + 弱标记，供其它模块/脚本复用。
_BLOCK_MARKERS = _HIGH_SPECIFIC_BLOCK_MARKERS + _WEAK_BLOCK_MARKERS


# 绑定到「出口 IP + User-Agent」的 Cloudflare 会话 cookie。
# 浏览器里可能有效，但从 NAS / Actions 发出去时用的是另一个 IP 和另一个指纹，
# 带着它们反而更容易被判成"拿着别人票据的请求"，所以默认丢掉。
CF_COOKIES = (
    "cf_clearance",
    "__cf_bm",
    "_cfuvid",
    "cf_chl_2",
    "cf_chl_prog",
    "cf_chl_1",
    "cf_ob_info",
    "cf_use_ob",
)


def looks_blocked(status: int, text: str, headers=None) -> bool:
    """判断这次响应是不是被 WAF / Cloudflare 拦了，而不是站点真的出错。

    `cf-mitigated: challenge` 是 Cloudflare 自己打的标记，比正文关键字可靠得多，
    优先级最高。

    正文标记检测与状态码门控**解耦**：Cloudflare 允许把拦截页的响应码自定义成 404
    （常伴随 cf-ray / server: cloudflare 头）。旧逻辑只在 403/429/503 时查正文，
    404 挑战页会被当成"正常响应"直接放行 —— browser_request 于是不换指纹，
    linuxdo._guard 再误报成 "_t 失效"，用户就会反复重登 cookie。

    因此对 404 这类原本被视为"正常"的状态码，仍用高特异性标记
    （cf-error-details / attention required / just a moment / cf_chl_opt 等）识别拦截；
    弱词 "cloudflare" / "access denied" 只留在 403/429/503 分支，避免误伤普通站点的
    正常 404。Discourse 对未登录的 /session/current.json 回的 404 是 JSON
    （含 current_user / error_type，无任何 CF 标记），不会被判成拦截。
    """
    if headers is not None:
        try:
            if str(headers.get("cf-mitigated") or "").lower() == "challenge":
                return True
        except Exception:  # noqa: BLE001
            pass
    body = (text or "")[:4000].lower()
    # 高特异性标记：任何状态码（含 404）命中即判拦截
    if any(marker in body for marker in _HIGH_SPECIFIC_BLOCK_MARKERS):
        return True
    # 弱标记只在原本就异常的状态码下生效，避免误伤正常 404 / 200 页面
    if status in (403, 429, 503):
        return any(marker in body for marker in _BLOCK_MARKERS)
    return False


TRUE_VALUES = ("1", "true", "yes", "on")


def parse_flag(value) -> bool:
    """把配置里的开关值解析成布尔，容忍「字段名=值」这种填法。

    站点说明里常写成 `keep_cf=1`，用户容易把整句抄进输入框。在这里剥掉
    可选的 `字段名=` 前缀再判断，避免明明想开却被当成关闭、悄无声息地失效。
    合法值仍是 1 / true / yes / on（大小写、首尾空格不敏感），其余一律 False。
    """
    text = str(value or "").strip().lower()
    if "=" in text:
        # 只剥第一段键名：keep_cf=1 → 1；不在白名单的值保持原样 → False
        text = text.split("=", 1)[1].strip().lower()
    return text in TRUE_VALUES


def cookie_string(cookies: dict[str, str]) -> str:
    """把 cookie 字典拼回 `a=1; b=2`，顺序保持原始插入顺序。"""
    return "; ".join(f"{key}={value}" for key, value in cookies.items() if key)


def _fingerprint_headers(headers: dict | None, browser: str) -> dict[str, str]:
    """指纹模式下只保留"业务头"，浏览器特征头交给 curl_cffi 自己发。

    Sec-CH-UA / Sec-CH-UA-Mobile 等客户端提示是 Chromium 独有的：Safari、Firefox、
    Tor 都不发。XHR_HEADERS 里预置了一套 Chrome 的 client hints，若原样发给非 Chromium
    指纹，就会出现 "Firefox/Safari 的 TLS 握手 + Chrome 的客户端提示" 三者打架，反而
    比什么都不塞更可疑。所以 sec-ch-* 对任何指纹都不发（Chromium 指纹由 curl_cffi
    按指纹自带的默认头补上），sec-fetch-* 则对非 Chromium 指纹交给指纹默认头处理。

    注意：curl_cffi 的规则是"指纹默认头不会覆盖用户显式传入的头"，因此这里必须在
    交给 session 之前裁掉，不能指望底层合并时纠正。
    """
    name = str(browser).lower()
    non_chromium = any(family in name for family in ("safari", "firefox", "tor"))
    out: dict[str, str] = {}
    for key, value in (headers or {}).items():
        low = key.lower()
        if low.startswith("sec-ch-"):
            continue
        if non_chromium and low.startswith("sec-fetch-"):
            continue
        out[key] = value
    return out


@dataclass
class Line:
    """一条可读的结果行，最终拼成“名称: 值”。"""

    name: str
    value: Any

    def render(self) -> str:
        text = "" if self.value is None else str(self.value)
        return f"{self.name}: {text}" if text else self.name


@dataclass
class AccountResult:
    site: str
    label: str = ""
    ok: bool = True
    lines: list[Line] = field(default_factory=list)
    error: str = ""
    elapsed: float = 0.0

    def text(self) -> str:
        if not self.ok:
            return f"[失败] {self.error}"
        return "\n".join(line.render() for line in self.lines) or "执行完成"


class VerifyUnsupported(Exception):
    """站点没有实现在线检测，面板显示"暂不支持"。"""


class Site:
    """站点基类。子类需要覆盖 key / name 并实现 run()。"""

    key: str = ""            # config.json 里的 KEY，也是环境变量前缀
    name: str = ""           # 通知里显示的名字
    fields: tuple[str, ...] = ("cookie",)
    required: tuple[str, ...] = ("cookie",)
    doc: str = ""            # 一句话说明凭据怎么拿
    timeout: int = 300       # 单账号执行上限（秒），仅在支持 SIGALRM 的平台生效

    # 挂了 Cloudflare 的站点：依次尝试的浏览器指纹（curl_cffi 的 impersonate 值）。
    # 空元组表示这个站点不需要（普通 requests 就够）。
    cf_impersonates: tuple[str, ...] = ()

    def __init__(self, account: dict, index: int = 0):
        self.account = {
            k: (v.strip() if isinstance(v, str) else v) for k, v in (account or {}).items()
        }
        self.index = index
        missing = [f for f in self.required if not self.account.get(f)]
        if missing:
            raise ValueError(f"缺少必填配置: {' / '.join(missing)}")
        self.label = str(self.account.get("name") or self.account.get("remark") or "")

    # ------------------------------------------------------------------ #
    # 子类实现
    # ------------------------------------------------------------------ #
    def run(self) -> list[Line]:
        raise NotImplementedError

    def verify(self) -> tuple[bool, str]:
        """只读地检查凭据是否还有效，不做任何有副作用的操作。

        返回 (是否有效, 说明文字)。站点没实现就抛 VerifyUnsupported，
        面板会显示"该站点暂不支持在线检测"，不会假装成功或失败。
        """
        raise VerifyUnsupported("该站点暂不支持在线检测，点“立即签到”看结果即可")

    # ------------------------------------------------------------------ #
    # 工具
    # ------------------------------------------------------------------ #
    @property
    def cookie(self) -> str:
        return str(self.account.get("cookie") or "")

    def session(self, headers: dict | None = None, cookie: str | None = None, browser: str | None = None):
        """建一个 HTTP 会话。

        browser 传 curl_cffi 的指纹名（如 `safari15_5`）时，会话会模仿对应浏览器的
        TLS / HTTP2 握手，用来过 Cloudflare 的被动指纹检查；没装 curl_cffi 就自动退回
        requests，不会因为少个可选依赖直接崩掉。
        """
        raw = self.cookie if cookie is None else cookie
        proxy = (
            self.account.get("proxy")
            or settings.site_proxy(self.key)
            or settings.global_proxy()
            or os.environ.get("GLOBAL_PROXY")
            or ""
        )

        if browser and cffi_requests is not None:
            # 各版本 curl_cffi 对"构造后再赋值 proxies"的支持不一致，
            # 构造时传 proxies= 更稳；无代理时不传这个参数。
            proxy_map = {"http": str(proxy), "https": str(proxy)} if proxy else None
            try:
                if proxy_map:
                    sess = cffi_requests.Session(impersonate=browser, proxies=proxy_map)
                else:
                    sess = cffi_requests.Session(impersonate=browser)
            except TypeError:  # 老版本不认构造参数 / proxies=，退回属性设置
                sess = cffi_requests.Session()
                sess.impersonate = browser
                if proxy_map:
                    sess.proxies = proxy_map
            extra: dict[str, str] = _fingerprint_headers(headers, browser)
            if raw:
                # 指纹模式下不用 cookie jar，直接给 Cookie 头：
                # 换域名的场景这里没有，反而省掉 jar 的 API 差异
                extra["Cookie"] = raw
            if extra:
                sess.headers.update(extra)
            if proxy_map:
                # 幂等兜底：构造时已传入再设一次也无害，兼容只认属性赋值的版本。
                sess.proxies = dict(proxy_map)
            return sess

        s = requests.Session()
        base = {"User-Agent": DEFAULT_UA}
        if headers:
            base.update(headers)
        s.headers.update(base)
        if raw:
            s.cookies = requests.utils.cookiejar_from_dict(parse_cookie(raw))
        # 代理优先级：账号级 > 站点级（面板）> 全局（面板）> 环境变量 GLOBAL_PROXY
        if proxy:
            s.proxies.update({"http": str(proxy), "https": str(proxy)})
        return s

    # ------------------------------------------------------------------ #
    # Cloudflare 站点专用
    # ------------------------------------------------------------------ #
    def impersonates(self) -> tuple[str | None, ...]:
        """可用的指纹列表；没装 curl_cffi 时只跑一次（用 requests）。"""
        if cffi_requests is None:
            return (None,)
        return tuple(self.cf_impersonates) or (None,)

    def cf_cookies(self) -> tuple[str, bool]:
        """返回 (给 Cloudflare 站点用的 Cookie 串, 是否保留了 cf_clearance)。

        默认把 cf_clearance / __cf_bm / _cfuvid 这些「和 IP + UA 绑定」的 cookie 去掉：
        它们是从你电脑的浏览器、用你电脑的 IP 换来的，拿到 NAS 上发出去一定对不上，
        留着只会让 Cloudflare 更怀疑。想强行保留就配 `keep_cf=true`，
        此时还要用 `ua` 字段把浏览器 UA 一起写进来，否则同样对不上。
        """
        cookies = parse_cookie(self.cookie)
        keep = parse_flag(self.account.get("keep_cf"))
        if keep:
            return cookie_string(cookies), bool(cookies.get("cf_clearance"))
        kept = {k: v for k, v in cookies.items() if k.lower() not in CF_COOKIES}
        return cookie_string(kept), False

    def cf_headers(self, headers: dict, kept_cf: bool = False) -> dict:
        """保留 cf_clearance 时，UA 必须和当初换这个 cookie 的浏览器一模一样。"""
        out = dict(headers)
        ua = str(self.account.get("ua") or "").strip()
        if ua and kept_cf:
            out["User-Agent"] = ua
        return out

    def is_blocked(self, resp) -> bool:
        """判断响应是否被 WAF 拦截；站点可覆盖以补充自己的判据。

        基类只认 core.looks_blocked() 的通用特征，行为与原样调用它完全一致。
        LinuxDo 这类会把挑战页伪装成 404 的站点覆盖本方法，追加
        「404 + cf-ray/server:cloudflare + body 不是站点 JSON」判据，让 browser_request
        能继续换指纹，而不是把挑战页当正常响应放行后抛泛泛的 CF 提示。
        """
        return looks_blocked(
            getattr(resp, "status_code", 0),
            getattr(resp, "text", "") or "",
            getattr(resp, "headers", None),
        )

    def browser_request(self, request, cookie: str | None = None, headers: dict | None = None):
        """依次换浏览器指纹执行 `request(session)`，直到不再被 Cloudflare 拦。

        返回 (response, session)。全都被拦时抛 RuntimeError，并把每种指纹的结果写进提示里，
        方便判断到底是 IP 的问题还是指纹的问题。
        """
        cookie_str = self.cookie if cookie is None else cookie
        # 第二个元素可以是 HTTP 状态码（int），也可以是 "EXC:异常类名"（str）。
        # 异常指纹（如旧版 curl_cffi 不认 firefox155）也必须出现在 tried 提示里，
        # 否则"换了几种指纹都不行"会漏掉真正失败的那几种，无法定位。
        blocked: list[tuple[str, int | str]] = []
        last_exc: BaseException | None = None
        for imp in self.impersonates():
            try:
                session = self.session(headers=headers, cookie=cookie_str, browser=imp)
                resp = request(session)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                blocked.append((imp or "requests", f"EXC:{type(exc).__name__}"))
                continue
            # is_blocked 默认走 looks_blocked；站点可覆盖它补充 404 挑战页判据
            # （例如 CF 用 404 + cf-ray 拦、正文又没有高特异性标记的情况）。
            # 记进 blocked 后继续换下一个指纹，不再让挑战页直接放行被误读成 "_t 失效"。
            if self.is_blocked(resp):
                blocked.append((imp or "requests", resp.status_code))
                continue
            return resp, session
        # 只有真的收到过 HTTP 响应（至少一条 int 状态码）时才走 cf_hint；
        # 清一色异常仍原样抛出，保持 verify_account 对"连不上 / 代理挂 / 超时"的分类。
        if any(isinstance(code, int) for _, code in blocked):
            raise RuntimeError(self.cf_hint(blocked))
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("请求失败")

    def cf_hint(self, blocked: list[tuple[str, int | str]]) -> str:
        if blocked and all(code == 429 for _, code in blocked):
            return (
                "被限流了（每种浏览器指纹都是 HTTP 429）。这不是 cookie 失效，一般也不是封号：\n"
                "1) 短时间内请求太密 —— 隔 1~2 分钟再跑一次；\n"
                "2) 同一个出口 IP 上还有别的程序在打这个站（NAS 上的旧容器、别的签到脚本），换代理或停掉；\n"
                "3) 登录 / 浏览频率过高同样会触发，把执行时间隔开一点。"
            )
        tried = "、".join(
            f"{name}→HTTP {code}" if isinstance(code, int) else f"{name}→{code}"
            for name, code in blocked
        )
        # keep_cf=1 且确实保留了 cf_clearance 时，"默认已帮你丢掉"那句对当前用户不成立，
        # 会和后追加的说明自相矛盾（用户实测反馈）。这里按实际配置择一措辞。
        keep = parse_flag(self.account.get("keep_cf"))
        has_cf = "cf_clearance" in parse_cookie(self.cookie).keys()
        if keep and has_cf:
            cf_item = (
                "3) UA 与 cf_clearance 绑定：cf_clearance 和当时的出口 IP、UA 绑定，换台机器 / 换出口必然失效；"
                "你开了 keep_cf=1、cf_clearance 实际被保留：请核对 ua 是否为换票那个浏览器的 UA、"
                "容器出口是否和浏览器一致。到底该不该关，用 tools/diagnose_proxy.py --check-login --matrix 的 2x2 定夺："
                "「保留cf」成功而「丢弃cf」全败说明 cf_clearance 有效且必需，保持 keep_cf=1、无需重登；"
                "只有「保留cf」全败而「丢弃cf」成功才把它关掉（keep_cf=0）回到多指纹模式。\n"
            )
        else:
            cf_item = (
                "3) UA 与 cf_clearance 绑定：cf_clearance 和当时的出口 IP、UA 绑定，换台机器 / 换出口必然失效；"
                "别把浏览器里的 cf_clearance 抄进来，本程序默认已经帮你丢掉了。\n"
            )
        missing = (
            "\n当前环境没装 curl_cffi，只能用 requests 的默认 TLS 指纹，Cloudflare 一眼就能认出来；"
            "装上就多一层保障：pip install curl_cffi（Docker 镜像里已经预装）"
            if cffi_requests is None
            else ""
        )
        version = curl_cffi_version()
        version_note = (
            f"\n当前 curl_cffi {'.'.join(str(p) for p in version)} 低于 0.17："
            "firefox153/154/155 指纹不被支持，会抛 ImpersonateError（见上方 EXC 项），"
            "请执行 pip install -U 'curl_cffi>=0.17.0' 升级。"
            if version is not None and version < (0, 17)
            else ""
        )
        return (
            f"被 Cloudflare 拦下来了（换了几种浏览器指纹都不行：{tried}）。\n"
            "单看这个状态码不能断定是哪一环出了问题，按排查成本从低到高试一试：\n"
            "1) Cookie 新鲜度：很多论坛的会话 cookie 每天轮换，浏览器会自动续期，"
            "但脚本用的是你粘贴时的同步快照 —— 今天有没有在浏览器里重新拿一次最新会话 cookie "
            "并重新同步过来？这一步成本最低，值得先做；\n"
            "2) 出口 IP / 节点信誉：机房 IP、云服务器、部分机场节点会被直接挑战，换家宽或换节点；\n"
            + cf_item
            + "4) 还是不行，就在设置页给这个站点单独配代理，走和浏览器同一个出口。"
            f"{missing}{version_note}"
        )


# ---------------------------------------------------------------------- #
# cookie 解析：兼容分号串、多行、JSON、curl 头和 DevTools 表格粘贴
# ---------------------------------------------------------------------- #
def parse_cookie(raw: str) -> dict[str, str]:
    text = str(raw or "").strip()
    if not text:
        return {}
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1]

    # JSON（Cookie-Editor 导出 / 存储式）
    if text.startswith("[") or text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
            return {
                str(item.get("name")): str(item.get("value", ""))
                for item in data
                if isinstance(item, dict) and item.get("name")
            }
        except (ValueError, TypeError):
            pass

    # 表格粘贴：name<TAB>value
    if "\t" in text:
        out = {}
        for row in text.splitlines():
            cells = [c.strip() for c in row.split("\t") if c.strip()]
            if len(cells) >= 2:
                out[cells[0]] = cells[1]
        if out:
            return out

    out: dict[str, str] = {}
    for part in text.replace("\r\n", "\n").replace("\n", ";").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, _, value = part.partition("=")
        key = key.strip()
        if key:
            out[key] = value.strip()
    return out


def with_retry(fn, times: int = 3, base_delay: float = 1.0, label: str = ""):
    """指数退避重试，最后一次仍失败则抛出异常。"""
    last = None
    for i in range(times):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i == times - 1:
                break
            time.sleep(base_delay * (2 ** i) + random.uniform(0, 0.5))
    raise last  # type: ignore[misc]


def mask(value: str, head: int = 4, tail: int = 4) -> str:
    text = str(value or "")
    if len(text) <= head + tail:
        return "*" * len(text)
    return f"{text[:head]}***{text[-tail:]}"


def redact(text: str, secrets: Iterable[str]) -> str:
    """把日志里的 cookie / 密码替换掉，防止 Actions 日志泄漏。"""
    out = str(text)
    for secret in secrets:
        if secret and len(str(secret)) > 6:
            out = out.replace(str(secret), mask(str(secret)))
    return out


def friendly_error(exc: BaseException) -> str:
    """把 requests 的底层异常翻译成能看懂的提示。"""
    from urllib.parse import urlparse

    from requests.exceptions import (
        ConnectionError as ReqConnectionError,
        ProxyError,
        SSLError,
        Timeout,
    )

    def host() -> str:
        request = getattr(exc, "request", None)
        url = getattr(request, "url", "") or ""
        return urlparse(url).hostname or "目标站点"

    if isinstance(exc, ProxyError):
        return f"代理不可用，连不上 {host()}（本地调试请关掉 http_proxy / 代理软件，Actions 环境不需要代理）"
    if isinstance(exc, Timeout):
        return f"请求 {host()} 超时，站点无响应"
    if isinstance(exc, SSLError):
        return f"访问 {host()} 时 TLS 握手失败，可能被代理或防火墙拦截"
    if isinstance(exc, ReqConnectionError):
        return f"无法连接 {host()}"
    if isinstance(exc, TimeoutError):
        return str(exc)
    return str(exc) or exc.__class__.__name__


def verify_account(site_cls, account: dict, index: int = 0) -> tuple[str, str]:
    """检测一个账号的凭据，返回 (状态, 说明)。

    状态取值：ok / bad / unknown / unsupported。
    网络类异常一律算 unknown —— 不能因为本机连不上就告诉用户 cookie 失效了。
    """
    try:
        site = site_cls(account, index)
    except Exception as exc:  # noqa: BLE001
        return "bad", f"配置不完整：{exc}"

    try:
        ok, message = site.verify()
    except VerifyUnsupported as exc:
        return "unsupported", str(exc)
    except Exception as exc:  # noqa: BLE001
        return "unknown", friendly_error(exc)
    return ("ok" if ok else "bad"), message
