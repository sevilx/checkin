#!/usr/bin/env python3
"""容器内只读代理诊断：代理是否生效、出口 IP、LinuxDo 404 的性质。

只输出布尔值 / 状态码 / 长度 / 出口 IP，绝不打印 Cookie、请求体、站点正文内容。
代理地址只从 --proxy 参数或 DIAG_PROXY 环境变量读取，脚本内不含任何真实 IP / 端口 / 口令。

用法（在 NAS 的 checkin 容器里执行）：

    docker exec -it checkin python3 tools/diagnose_proxy.py \
        --proxy '<scheme>://<host>:<port>'

    # 用环境变量传，避免命令行里出现代理串
    docker exec -e DIAG_PROXY='<scheme>://<host>:<port>' checkin \
        python3 tools/diagnose_proxy.py

    # <scheme> 可为 socks5h://（域名交给代理解析）/ socks5:// / http:// / https://
    # 未传 --proxy 时依次读 DIAG_PROXY、GLOBAL_PROXY；两者都空则按直连诊断。

    # 带登录态只读探测（一条命令区分出口 / UA / cookie 的问题）：
    docker exec -it checkin python3 tools/diagnose_proxy.py --check-login

    # 指定指纹 / UA（两者都不是私密值），探测用与签到一致的完整请求头：
    docker exec -it checkin python3 tools/diagnose_proxy.py --check-login \
        --impersonate firefox155 --ua '<浏览器 UA>'

    # 需要对比指纹 × cf_clearance 时再显式加 --matrix（会连发多个请求，可能触发 CF 风控）：
    docker exec -it checkin python3 tools/diagnose_proxy.py --check-login \
        --impersonate firefox155 --ua '<浏览器 UA>' --matrix

脚本只读：不写文件、不改配置。默认不携带任何登录态（不构造 Cookie 头）；
仅显式传 --check-login 时，才用容器内同步层的 LinuxDo Cookie 发一次只读 GET，
且**复用与真正签到完全相同的请求头**（XHR_HEADERS + Accept/X-Requested-With/
Referer/Origin + 按指纹裁剪）——之前只发 Cookie+UA 的裸请求必被 CF 挑战，其 403
不代表签到结果。指纹 × cf_clearance 的 2x2 对比默认关闭，需 --matrix 显式开启，
且请求间加 1 秒间隔。全程只打印状态码 / 是否 200 / 是否含 current_user / CF 特征，
绝不打印 Cookie 值、请求体或站点正文内容。
"""

from __future__ import annotations

import argparse
import os
import re
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

# 允许从任意工作目录执行时都能 import 到项目自己的 CF 标记定义
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:  # pragma: no cover - 容器里预装，本地可能没有
    import curl_cffi as _curl_cffi_pkg  # type: ignore  # __version__ 挂在顶层包
    from curl_cffi import requests as cffi_requests  # type: ignore
except Exception:  # noqa: BLE001
    _curl_cffi_pkg = None
    cffi_requests = None

try:  # 与主程序共用同一套高特异性标记，避免诊断结论和拦截判定不一致
    from checkin.core import (
        CF_COOKIES,
        _HIGH_SPECIFIC_BLOCK_MARKERS as CF_MARKERS,
        cookie_string,
        parse_cookie,
    )
except Exception:  # noqa: BLE001
    CF_MARKERS = (
        "cf-error-details",
        "attention required",
        "just a moment",
        "enable javascript and cookies",
        "cf_chl_opt",
        "cf_clearance",
    )
    CF_COOKIES = (
        "cf_clearance", "__cf_bm", "_cfuvid", "cf_chl_2",
        "cf_chl_prog", "cf_chl_1", "cf_ob_info", "cf_use_ob",
    )

    def parse_cookie(raw: str) -> dict[str, str]:
        """core.parse_cookie 的最小兜底，只读诊断不依赖它也要能跑。"""
        out: dict[str, str] = {}
        for part in str(raw or "").replace("\n", ";").split(";"):
            key, sep, value = part.strip().partition("=")
            if sep and key:
                out[key.strip()] = value.strip()
        return out

    def cookie_string(cookies: dict[str, str]) -> str:
        return "; ".join(f"{key}={value}" for key, value in cookies.items() if key)

# 只回显这些字段名的"有/无"，绝不回显任何 cookie 值；字段名本身不是私密信息。
# 覆盖：Discourse 登录令牌、CF 会话票据、linux.do 自定义功能票据（积分商城 / CDK）。
# 这样一条 --check-login 就能同时回答"关键字段在不在 / _t 在不在"，无需打印任何值。
# 注意：积分商城 / CDK 票据与论坛签到登录态无关，缺它们不算没有登录态。
FIELD_PRESENCE = (
    "_t",
    "_forum_session",
    "cf_clearance",
    "linux_do_credit_session_id",
    "linux_do_cdk_session_id",
)

IP_URL = "https://api.ipify.org?format=json"
LINUXDO_SESSION_URL = "https://linux.do/session/current.json"
IMPERSONATE = "chrome120"
# 2x2 对比固定用这两个指纹：Firefox 家族 vs 站点默认 Chrome，覆盖"家族矛盾"假设。
MATRIX_IMPERSONATES = ("firefox155", "chrome120")
TIMEOUT = 12


def _yes(value: bool) -> str:
    return "YES" if value else "NO"


def _safe_error(exc: BaseException) -> str:
    """异常文本可能带完整代理 URL（含口令），只回异常类名。"""
    return type(exc).__name__


def _parse_args():
    """解析命令行参数；--check-login 默认关闭，老用法行为完全不变。"""
    parser = argparse.ArgumentParser(
        description="只读诊断代理连通性、出口 IP 与 LinuxDo 404 性质（不打印凭据 / 正文）。"
    )
    parser.add_argument(
        "--proxy",
        default="",
        help="代理地址，如 <scheme>://<host>:<port>（请写出端口）；缺省时读 DIAG_PROXY / GLOBAL_PROXY 环境变量",
    )
    parser.add_argument(
        "--check-login",
        action="store_true",
        help="额外用容器内同步层的 LinuxDo Cookie 只读 GET /session/current.json（不打印 Cookie / 正文）",
    )
    parser.add_argument(
        "--impersonate",
        default=IMPERSONATE,
        help=f"单次带登录态探测用的 curl_cffi 指纹（非私密值，默认 {IMPERSONATE}）",
    )
    parser.add_argument(
        "--ua",
        default="",
        help="单次探测注入的 User-Agent（非私密值；与站点 ua 字段一致才复现真实请求）",
    )
    parser.add_argument(
        "--matrix",
        action="store_true",
        help="额外跑指纹×cf_clearance 的 2x2 对比；会连发多个请求，可能触发 CF 风控，默认关闭",
    )
    return parser.parse_args()


def _proxy_from_args(args=None) -> str:
    """取代理串，优先级与主程序一致：
    --proxy > DIAG_PROXY > GLOBAL_PROXY > 面板站点代理(LINUXDO) > 面板全局代理。

    诊断必须复现签到真正用的网络路径。之前只读命令行和环境变量，漏掉了面板里
    保存的站点代理（签到用 settings.site_proxy() 读它），导致用户在面板配了代理、
    诊断却走直连、全部 ConnectionError 的假象。面板值只用于连接，绝不回显（打印时
    走 _describe_proxy，只有 scheme/host/port，不含 userinfo/口令）。
    """
    args = args if args is not None else _parse_args()
    raw = str(
        getattr(args, "proxy", "")
        or os.environ.get("DIAG_PROXY")
        or os.environ.get("GLOBAL_PROXY")
        or ""
    ).strip()
    if raw:
        return raw
    # 命令行和环境变量都没给时，退回面板/配置里保存的代理，顺序与 core.session() 完全一致：
    # 账号级 proxy（填在账号卡片里）> 站点级 > 全局。之前漏了账号级，导致面板账号卡片里
    # 配的 socks5h 代理被当成直连，诊断全是 ConnectionError 的假象。
    try:
        from checkin import settings

        account_proxy = ""
        accounts = settings.site_accounts("LINUXDO")
        if accounts and isinstance(accounts[0], dict):
            account_proxy = str(accounts[0].get("proxy") or "").strip()
        return str(
            account_proxy or settings.site_proxy("LINUXDO") or settings.global_proxy() or ""
        ).strip()
    except Exception:  # noqa: BLE001 - 诊断只读工具，读不到配置就当没配，不要崩
        return ""


def _endpoint(proxy: str) -> tuple[str, int]:
    """从代理串里取 host/port，绝不返回 userinfo；端口必须显式给出。"""
    parsed = urlparse(proxy if "://" in proxy else "http://" + proxy)
    host = parsed.hostname or ""
    try:
        port = int(parsed.port or 0)
    except ValueError:
        port = 0
    return host, port


def _describe_proxy(proxy: str) -> str:
    parsed = urlparse(proxy if "://" in proxy else "http://" + proxy)
    host, port = _endpoint(proxy)
    return (
        f"scheme={parsed.scheme or '-'} host={host or '-'} port={port or '-'}"
    )


def _check_env() -> None:
    print("== 环境变量 ==")
    for name in ("DIAG_PROXY", "GLOBAL_PROXY", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        print(f"  {name}: {_yes(bool(os.environ.get(name)))}")
    try:
        import socks  # noqa: F401  # PySocks
        print("  PySocks: INSTALLED")
    except Exception:  # noqa: BLE001
        print("  PySocks: MISSING (requests 分支的 socks5h:// 代理会静默失效)")


def _check_tcp(proxy: str) -> None:
    host, port = _endpoint(proxy)
    if not host or not port:
        print("  TCP 连通: SKIP (代理地址缺 host 或 port)")
        return
    try:
        with socket.create_connection((host, port), timeout=5):
            print(f"  TCP 连通: YES (host={host}, port={port})")
    except Exception as exc:  # noqa: BLE001
        print(f"  TCP 连通: NO (host={host}, port={port}, {_safe_error(exc)})")


def _new_session(proxy_map: dict[str, str] | None, mode: str, impersonate: str = IMPERSONATE):
    """mode: direct / ctor / post；与 core.session() 的三种 curl_cffi 模式对齐。"""
    if cffi_requests is None:
        raise RuntimeError("curl_cffi missing")
    if proxy_map and mode == "ctor":
        try:
            return cffi_requests.Session(impersonate=impersonate, proxies=proxy_map)
        except TypeError:  # 老版本不认构造参数，退回属性赋值
            sess = cffi_requests.Session()
            sess.impersonate = impersonate
            sess.proxies = dict(proxy_map)
            return sess
    sess = cffi_requests.Session(impersonate=impersonate)
    if proxy_map and mode == "post":
        sess.proxies = dict(proxy_map)
    return sess


def _signin_headers(impersonate: str, ua: str, kept_cf: bool) -> dict[str, str]:
    """复刻真正签到发出的业务头集合，避免诊断发「裸请求」被 CF 误判。

    真正路径：linuxdo._headers(kept_cf)（XHR_HEADERS + Accept + X-Requested-With
    + Referer + Origin，kept_cf 时注入面板 ua），再经 core.session() 里的
    _fingerprint_headers() 按指纹裁掉 sec-ch-* / 非 Chromium 的 sec-fetch-*。
    之前诊断只发 Cookie + UA 两个头，是一眼可辨的裸请求，被 CF 挑战的 403
    根本不能代表签到结果。这里直接复用 core 的常量与裁剪函数，防止两处漂移。
    Cookie 由调用方另加（真正路径也是 session() 里单独注入的）。
    """
    try:
        from checkin.core import XHR_HEADERS, _fingerprint_headers
        from checkin.sites.linuxdo import BASE as LINUXDO_BASE

        headers: dict[str, str] = dict(XHR_HEADERS)
    except Exception:  # noqa: BLE001 - core 不可用时的最小兜底
        headers = {}
        LINUXDO_BASE = "https://linux.do"

        def _fingerprint_headers(h, browser):  # type: ignore[no-redef]
            return dict(h or {})

    headers.update(
        {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{LINUXDO_BASE}/",
            "Origin": LINUXDO_BASE,
        }
    )
    # 与 core.cf_headers 一致：仅保留 cf_clearance(kept_cf) 且填了 ua 时才注入 UA
    if ua and kept_cf:
        headers["User-Agent"] = ua
    # 与 core.session() 一致：指纹模式下裁掉浏览器特征头，交给 curl_cffi 指纹默认头
    return _fingerprint_headers(headers, impersonate)


def _check_exit_ip(proxy_map: dict[str, str] | None, mode: str) -> None:
    label = {
        "direct": "direct",
        "ctor": "ctor-proxies",
        "post": "post-assign",
    }.get(mode, mode)
    try:
        session = _new_session(proxy_map, mode=mode)
        resp = session.get(IP_URL, timeout=TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        print(f"  出口 IP [{label}]: FAIL ({_safe_error(exc)})")
        return
    body = (resp.text or "").strip()
    ip = ""
    try:
        data = resp.json()
        if isinstance(data, dict):
            ip = str(data.get("ip") or "")
    except ValueError:
        ip = body
    if not re.fullmatch(r"[0-9a-fA-F:.]+", ip):
        ip = "(unparsed)"
    print(f"  出口 IP [{label}]: HTTP {resp.status_code} ip={ip}")


def _check_linuxdo(proxy_map: dict[str, str] | None) -> None:
    """匿名访问 /session/current.json；只打印特征和长度，不打印正文。"""
    try:
        session = _new_session(proxy_map, mode="ctor" if proxy_map else "direct")
        resp = session.get(LINUXDO_SESSION_URL, timeout=TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        print(f"  LinuxDo /session/current.json: FAIL ({_safe_error(exc)})")
        return
    headers = resp.headers or {}
    body = (resp.text or "")[:4000].lower()
    cf_body = any(marker in body for marker in CF_MARKERS)
    mitigated = bool(headers.get("cf-mitigated"))
    ray = bool(headers.get("cf-ray"))
    server_exist = bool(headers.get("server"))
    server_cf = "cloudflare" in str(headers.get("server") or "").lower()
    has_ct = bool(headers.get("content-type"))
    current_user = "current_user" in body
    error_type = "error_type" in body
    print(
        f"  LinuxDo /session/current.json: HTTP {resp.status_code} body_len={len(resp.text or '')} "
        f"cf-ray={_yes(ray)} cf-mitigated={_yes(mitigated)} "
        f"server={_yes(server_exist)} server_cloudflare={_yes(server_cf)} "
        f"content-type={_yes(has_ct)} body_cf_marker={_yes(cf_body)} current_user={_yes(current_user)}"
    )
    if resp.status_code in (401, 403, 404):
        if cf_body or mitigated:
            print("  结论: 命中 CF 挑战特征 —— 按出口 IP / 代理节点排查（CF 可能用 404 当拦截页）。")
        elif current_user or error_type:
            print("  结论: 像 Discourse 未登录的正常 404 JSON，不是 CF 拦截。")
        else:
            print("  结论: 未见明确 CF 正文标记；若同时有 cf-ray / server=cloudflare，先换节点验证。")


def _check_login_state(
    proxy_map: dict[str, str] | None,
    impersonate: str = IMPERSONATE,
    ua: str = "",
) -> None:
    """带登录态只读 GET /session/current.json，一条命令区分出口 / UA / cookie。

    安全边界：
    * Cookie 只从 checkin.cookiesync.cookie_for("LINUXDO") 读，绝不打印其值；
    * 只打印状态码 / 布尔特征，不打印正文内容；
    * 容器内没有 data/cookies.json（或没有 LINUXDO 记录）时打印 SKIP，不崩；
    * 同步层不存 ua（ua 在面板/配置文件），默认用 curl_cffi 指纹自带 UA；
      显式传 --ua 时才注入（UA 本身不是私密值），用于复现真实请求。
    """
    try:
        from checkin.cookiesync import cookie_for
    except Exception as exc:  # noqa: BLE001
        print(f"  带登录态探测: SKIP ({_safe_error(exc)})：无法导入 checkin.cookiesync")
        return
    try:
        cookie = cookie_for("LINUXDO")
    except Exception as exc:  # noqa: BLE001
        print(f"  带登录态探测: SKIP ({_safe_error(exc)})：读取同步层 Cookie 失败")
        return
    if not cookie:
        print("  带登录态探测: SKIP（同步层 data/cookies.json 里没有 LINUXDO 的 Cookie）")
        return

    # 只判断白名单字段的"有/无"，不显示任何 cookie 值 / 完整键名列表。
    # 一次性回答"_t 在不在 / 有没有 cf_clearance / 功能票据齐不齐"，且绝不回显值。
    names: set[str] = set()
    try:
        from checkin.core import parse_cookie

        names = set(parse_cookie(cookie).keys())
        has_cf_clearance = "cf_clearance" in names
        has_login_token = "_t" in names or "_forum_session" in names
        # 积分商城 / CDK 功能票据：12-08 实测缺失时签到照样 200 成功、读到完整登录态
        # 数据，因此这里只作信息展示，不再断言"无登录态 / 签到必被拒"。
        ticket_names = ("linux_do_credit_session_id", "linux_do_cdk_session_id")
        missing_tickets = [name for name in ticket_names if name not in names]
    except Exception:  # noqa: BLE001
        has_cf_clearance = False
        has_login_token = False
        missing_tickets = []
    print(f"  同步层 Cookie: 已读取（值不显示；含 cf_clearance={_yes(has_cf_clearance)}）")
    presence = "、".join(f"{name}={'有' if name in names else '缺'}" for name in FIELD_PRESENCE)
    print(f"  关键字段(只看有无): {presence}")
    print(f"  登录令牌 _t/_forum_session: {_yes(has_login_token)}")
    if missing_tickets:
        print(f"  功能票据(积分/CDK，与签到登录态无关)缺: {'、'.join(missing_tickets)}；"
              "登录态以 /session/current.json 实测为准")
    else:
        print("  功能票据(积分/CDK): 齐全（与签到登录态无关）")

    if cffi_requests is None:
        print("  带登录态探测: SKIP（curl_cffi 未安装，无法用与站点一致的指纹）")
        return
    # 用与真正签到完全相同的业务头（XHR_HEADERS + Accept/X-Requested-With/
    # Referer/Origin + 按指纹裁剪），不再是裸 Cookie+UA；这样 403 才有诊断价值。
    kept_cf = bool(has_cf_clearance)
    headers = _signin_headers(impersonate, ua, kept_cf)
    headers["Cookie"] = cookie
    try:
        session = _new_session(
            proxy_map, mode="ctor" if proxy_map else "direct", impersonate=impersonate
        )
        resp = session.get(LINUXDO_SESSION_URL, headers=headers, timeout=TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        print(f"  带登录态探测: FAIL (impersonate={impersonate}, {_safe_error(exc)})")
        return
    print(
        f"  带登录态探测参数: impersonate={impersonate} ua_injected={_yes(bool(ua) and kept_cf)} "
        f"headers=signin-full"
    )

    resp_headers = resp.headers or {}
    body = (resp.text or "")[:4000].lower()
    status = resp.status_code
    cf_body = any(marker in body for marker in CF_MARKERS)
    mitigated = bool(resp_headers.get("cf-mitigated"))
    ray = bool(resp_headers.get("cf-ray"))
    server_cf = "cloudflare" in str(resp_headers.get("server") or "").lower()
    current_user = "current_user" in body
    error_type = "error_type" in body
    print(
        f"  带登录态 /session/current.json: HTTP {status} is_200={_yes(status == 200)} "
        f"current_user={_yes(current_user)} cf-ray={_yes(ray)} "
        f"cf-mitigated={_yes(mitigated)} server_cloudflare={_yes(server_cf)} "
        f"body_cf_marker={_yes(cf_body)}"
    )
    if status == 200 and current_user:
        print("  结论: 登录态有效（带 Cookie 能拿到 current_user）。")
    elif cf_body or mitigated:
        print("  结论: 命中 CF 挑战 —— 出口 IP / UA 与换取 cf_clearance 时不一致的可能性最大。")
    elif current_user or error_type:
        print("  结论: 站点正常返回但没有登录态 —— Cookie 本身可能失效（_t 过期 / 换设备）。")
    else:
        print("  结论: 未见明确特征；对比匿名探测结果，若两者不同说明 Cookie 生效但被站点拒绝。")
    print(
        "  提示: 本探测已复用签到的完整请求头；要完全复现请同时传 --impersonate 与 --ua"
        "（两者都不是私密值）。若这里 HTTP 200 current_user=YES 而签到仍失败，"
        "差异多半在 cookie 新鲜度或请求时机，而非 UA / 指纹 / 请求头。"
    )
    # keep_cf 是否该关：单次探测带 cf_clearance，无法自证；2x2 才是决定性判据。
    if has_cf_clearance:
        print(
            "  keep_cf 判定: 同步层 Cookie 含 cf_clearance，本次探测按 keep_cf=1 的形态发出。"
            "请加 --matrix 跑 2x2 再定，两个方向都可能："
            "①「保留cf」成功而「丢弃cf」全败 → cf_clearance 有效且必需，把站点 keep_cf 保持为 1、"
            "ua 填换票浏览器的 UA，无需重登（此时千万别关 keep_cf，否则真正签到会因丢掉 cf_clearance 被 403）；"
            "②「保留cf」全败而「丢弃cf」能拿到 current_user → cf_clearance 与容器出口/UA 绑定失效，"
            "把站点 keep_cf 设为 0 即可，无需重登。"
        )


def _check_login_matrix(proxy_map: dict[str, str] | None, ua: str = "") -> None:
    """只读 2x2 对比：firefox155/chrome120 × 保留/丢弃 cf_clearance。

    Cookie 永远只从同步层读，绝不回显；只打印状态码和布尔特征。
    """
    try:
        from checkin.cookiesync import cookie_for
    except Exception as exc:  # noqa: BLE001
        print(f"  2x2 对比: SKIP ({_safe_error(exc)})：无法导入 checkin.cookiesync")
        return
    try:
        cookie = cookie_for("LINUXDO")
    except Exception as exc:  # noqa: BLE001
        print(f"  2x2 对比: SKIP ({_safe_error(exc)})：读取同步层 Cookie 失败")
        return
    if not cookie:
        print("  2x2 对比: SKIP（同步层没有 LINUXDO 的 Cookie）")
        return
    if cffi_requests is None:
        print("  2x2 对比: SKIP（curl_cffi 未安装）")
        return

    parsed = parse_cookie(cookie)
    kept_cookie = cookie_string(parsed)
    dropped = {key: value for key, value in parsed.items() if key.lower() not in CF_COOKIES}
    dropped_cookie = cookie_string(dropped)
    print(f"  同步层含 cf_clearance={_yes('cf_clearance' in parsed)}（值不显示）")

    for imp in MATRIX_IMPERSONATES:
        for label, value, keep in (
            ("保留cf", kept_cookie, True),
            ("丢弃cf", dropped_cookie, False),
        ):
            # 用与真正签到一致的完整业务头；只有保留 cf_clearance 的那一列注入面板 UA
            headers = _signin_headers(imp, ua, keep)
            headers["Cookie"] = value
            # 多请求密集打出会触发 CF 风控，间隔 1 秒再发下一个（仅影响诊断，不影响签到）
            time.sleep(1.0)
            try:
                session = _new_session(
                    proxy_map, mode="ctor" if proxy_map else "direct", impersonate=imp
                )
                resp = session.get(LINUXDO_SESSION_URL, headers=headers, timeout=TIMEOUT)
            except Exception as exc:  # noqa: BLE001
                print(f"  [{imp} × {label}]: FAIL ({_safe_error(exc)})")
                continue
            h = resp.headers or {}
            body = (resp.text or "")[:4000].lower()
            print(
                f"  [{imp} × {label}]: HTTP {resp.status_code} "
                f"is_200={_yes(resp.status_code == 200)} "
                f"current_user={_yes('current_user' in body)} "
                f"cf-ray={_yes(bool(h.get('cf-ray')))} "
                f"cf-mitigated={_yes(bool(h.get('cf-mitigated')))} "
                f"server_cloudflare={_yes('cloudflare' in str(h.get('server') or '').lower())} "
                f"body_cf_marker={_yes(any(marker in body for marker in CF_MARKERS))}"
            )
    print(
        "  判读: 只有某一种指纹成功 → UA / TLS 家族不匹配；"
        "保留列成功而丢弃列全败 → cf_clearance 有效且必需，保持 keep_cf=1、ua 填换票浏览器 UA，无需重登；"
        "保留列全败而丢弃列成功 → cf_clearance 与出口/UA 绑定失效，把 keep_cf 设为 0 即可，无需重登；"
        "两列全败 → 出口 IP / 节点信誉。"
    )


def main() -> int:
    args = _parse_args()
    proxy = _proxy_from_args(args)
    check_login = bool(getattr(args, "check_login", False))
    matrix = bool(getattr(args, "matrix", False))
    impersonate = str(getattr(args, "impersonate", "") or IMPERSONATE)
    ua = str(getattr(args, "ua", "") or "")
    _check_env()
    version = (
        str(
            getattr(_curl_cffi_pkg, "__version__", "")
            or getattr(cffi_requests, "__version__", "")
            or "unknown"
        )
        if cffi_requests is not None
        else "NOT INSTALLED"
    )
    print(f"  curl_cffi: {version}（firefox153/154/155 需要 >=0.17）")
    print(f"  选中代理: {_describe_proxy(proxy) if proxy else '(none, 直连模式)'}")

    print("== TCP 连通性 ==")
    if proxy:
        _check_tcp(proxy)
    else:
        print("  TCP 连通: SKIP (未提供代理)")

    proxy_map = {"http": proxy, "https": proxy} if proxy else None
    if cffi_requests is None:
        print("== curl_cffi: MISSING，跳过三种模式对比 ==")
    else:
        print("== 出口 IP（curl_cffi 三种模式）==")
        _check_exit_ip(None, mode="direct")
        if proxy_map:
            _check_exit_ip(proxy_map, mode="ctor")
            _check_exit_ip(proxy_map, mode="post")
        else:
            print("  未提供代理：跳过 ctor-proxies / post-assign 两种模式。")

        print("== LinuxDo 接口特征（匿名）==")
        _check_linuxdo(proxy_map)

    # 独立于 curl_cffi 是否可用：缺依赖时 _check_login_state 内部也会打印 SKIP
    if check_login:
        print("== LinuxDo 登录态只读探测（--check-login）==")
        print("  说明: 本次探测已改用与真正签到完全相同的请求头（signin-full）。")
        _check_login_state(proxy_map, impersonate=impersonate, ua=ua)
        # 2x2 会连发多个请求，可能自己触发 CF 风控而让结果失真；改为显式 opt-in
        if matrix and cffi_requests is not None:
            print("== LinuxDo 2x2 只读对比（--matrix，指纹 × cf_clearance）==")
            _check_login_matrix(proxy_map, ua=ua)
        elif matrix:
            print("== LinuxDo 2x2: SKIP（curl_cffi 未安装）==")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
