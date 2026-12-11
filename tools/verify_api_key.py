#!/usr/bin/env python3
"""LinuxDo 用户 API Key 只读验证：判断能否用 Discourse User API Key 替代浏览器 Cookie 完成签到。

背景：用户开了谷歌验证器 2FA，浏览器 cookie 隔夜过期导致定时签到反复失败。Discourse
用户 API Key 走 API 鉴权（Api-Key + Api-Username 两个头），不经过密码登录、不受 2FA
影响，是免浏览器同步的候选正解。但有两个决定性未知数，本脚本只做只读探测来回答：

  (A) CF 挑战：API Key 走 header、不带 cf_clearance，会不会一样被 Cloudflare 挑战？
      用 curl_cffi 多种 TLS 指纹实测，看能否拿到 JSON。
  (B) 登录态：带两个鉴权头 GET /session/current.json，能否拿到 current_user？
  (C) 写操作前置：GET /session/csrf.json 能否用 API Key 取到 token？写操作本身
      （阅读上报 POST /topics/timings、点赞 PUT/POST）本脚本一律不发，是否真能写入
      需落地后由用户本人实测。

安全铁律（脚本实现与输出都必须遵守）：
  * 全程只发 GET，不发任何 POST/PUT/DELETE，不污染用户数据；
  * Key 与用户名只从环境变量读取，不接命令行参数（避免进程列表 / shell 历史泄露），
    不硬编码、不从文件读、不写入任何文件、不 commit / push；
  * 输出只含状态码、字段有无、长度、结论性文字，绝不回显 key / cookie / 口令 / 域名；
    任何异常只回异常类名，不抛堆栈、不带请求 URL 或代理口令；
  * 不读 dailycheckin/、traefik/。

用法（凭据由你自己填，任何情况下都不要贴给任何人）：

  Windows PowerShell（仅当前会话生效，不落盘）::

      $env:LINUXDO_USER_API_KEY = '<你的APIKey>'
      $env:LINUXDO_USERNAME = '<你的用户名>'
      python tools/verify_api_key.py

      # 更稳的做法：交互式输入，连 shell 历史都不留::
      $env:LINUXDO_USER_API_KEY = Read-Host -MaskInput 'API Key'
      $env:LINUXDO_USERNAME = '<你的用户名>'
      python tools/verify_api_key.py

  Linux / macOS::

      LINUXDO_USER_API_KEY='<你的APIKey>' LINUXDO_USERNAME='<你的用户名>' python3 tools/verify_api_key.py

  容器（docker exec -e，凭据只存在于本次进程环境）::

      docker exec -e LINUXDO_USER_API_KEY='<你的APIKey>' \\
          -e LINUXDO_USERNAME='<你的用户名>' checkin python3 tools/verify_api_key.py

  离线冒烟（不发任何网络请求，只验证脚本与输出结构）::

      $env:VERIFY_DRY_RUN = '1'; python tools/verify_api_key.py
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# 允许从任意工作目录执行时都能 import 到项目自己的 CF 判据与代理配置。
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# curl_cffi 是可选依赖：没装时只能跑 requests 基线组合，其余组合会明确标注 SKIP。
try:  # pragma: no cover - 取决于运行环境
    import curl_cffi as _curl_cffi_pkg  # type: ignore  # __version__ 挂在顶层包
    from curl_cffi import requests as cffi_requests  # type: ignore
except Exception:  # noqa: BLE001
    _curl_cffi_pkg = None
    cffi_requests = None

try:  # pragma: no cover - 项目本身依赖 requests，理论上一定装了
    import requests as plain_requests  # type: ignore
except Exception:  # noqa: BLE001
    plain_requests = None

try:  # 与主程序共用同一套拦截判据，避免诊断结论和签到判定不一致
    from checkin.core import _HIGH_SPECIFIC_BLOCK_MARKERS as CF_MARKERS, looks_blocked
except Exception:  # noqa: BLE001 - core 不可用时的最小兜底，只读工具不依赖它也要能跑
    CF_MARKERS = (
        "cf-error-details",
        "attention required",
        "just a moment",
        "enable javascript and cookies",
        "cf_chl_opt",
        "cf_clearance",
    )

    def looks_blocked(status: int, text: str, headers=None) -> bool:  # type: ignore[no-redef]
        """core.looks_blocked 的最小兜底：只认 cf-mitigated 与高特异性正文标记。"""
        if headers is not None:
            try:
                if str(headers.get("cf-mitigated") or "").lower() == "challenge":
                    return True
            except Exception:  # noqa: BLE001
                pass
        body = (text or "")[:4000].lower()
        if any(marker in body for marker in CF_MARKERS):
            return True
        return status in (403, 429, 503) and any(
            marker in body for marker in ("cloudflare", "access denied")
        )


# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #
ENV_KEY = "LINUXDO_USER_API_KEY"
ENV_USER = "LINUXDO_USERNAME"
BASE = "https://linux.do"  # 源码常量；输出里绝不打印它，只说站点名 + 端点路径
SESSION_PATH = "/session/current.json"
CSRF_PATH = "/session/csrf.json"
SESSION_URL = BASE + SESSION_PATH
CSRF_URL = BASE + CSRF_PATH
IP_URL = "https://api.ipify.org?format=json"
TIMEOUT = 15
# 组合间的间隔：密集打出会触发 CF 风控，让结果失真（沿用 diagnose_proxy 的做法）。
GAP_SECONDS = 1.0
DRY_RUN = str(os.environ.get("VERIFY_DRY_RUN", "")).strip().lower() in (
    "1", "true", "yes", "on"
)


@dataclass
class ProbeResult:
    """一个 TLS 指纹组合的探测结果，只存状态码与布尔特征，不存任何正文 / 凭据。"""

    label: str
    status: int = 0
    has_current_user: bool = False
    cf_challenge: bool = False
    cf_present: bool = False
    csrf_checked: bool = False
    csrf_ok: bool = False
    csrf_status: int = 0
    error: str = ""

    @property
    def auth_ok(self) -> bool:
        """登录态金标准：HTTP 200 且解析出 current_user.username。"""
        return self.status == 200 and self.has_current_user

    @property
    def usable(self) -> bool:
        """过 CF 且拿到登录态 —— 该组合可作为落地候选。"""
        return self.auth_ok and not self.cf_challenge


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def _yes(value: bool) -> str:
    return "YES" if value else "NO"


def _safe_error(exc: BaseException) -> str:
    """异常文本可能带完整 URL / 代理口令，只回异常类名。"""
    return type(exc).__name__


def _curl_version() -> str:
    if cffi_requests is None:
        return "NOT INSTALLED"
    return str(
        getattr(_curl_cffi_pkg, "__version__", "")
        or getattr(cffi_requests, "__version__", "")
        or "unknown"
    )


def _proxy() -> str:
    """取代理串，优先级与主程序一致：DIAG_PROXY > GLOBAL_PROXY > 面板账号/站点/全局代理。

    只用于连接，绝不回显（打印时只有"已配置 / 未配置"）。读面板配置是为了复现签到
    真正走的网络路径；读不到就当没配，不影响诊断本身。
    """
    raw = str(
        os.environ.get("DIAG_PROXY") or os.environ.get("GLOBAL_PROXY") or ""
    ).strip()
    if raw:
        return raw
    try:
        from checkin import settings

        account_proxy = ""
        accounts = settings.site_accounts("LINUXDO")
        if accounts and isinstance(accounts[0], dict):
            account_proxy = str(accounts[0].get("proxy") or "").strip()
        return str(
            account_proxy or settings.site_proxy("LINUXDO") or settings.global_proxy() or ""
        ).strip()
    except Exception:  # noqa: BLE001 - 只读工具，读不到配置就当没配
        return ""


def _plan() -> list[tuple[str, str]]:
    """探测组合列表：(标签, 会话模式)。模式 requests / default / curl_cffi 指纹名。

    覆盖团队要求的三类：
      1. 默认 TLS 指纹（requests 基线，纯 API Key header）；
      2. Firefox 家族（firefox155 / firefox136，用户账号是 Firefox UA 家族）；
      3. chrome120 作对照。
    curl_cffi 没装时只有基线组合，其余明确 SKIP。
    """
    plan: list[tuple[str, str]] = [("默认指纹(基线)", "requests")]
    if cffi_requests is not None:
        plan.extend(
            (
                ("firefox155", "firefox155"),
                ("firefox136", "firefox136"),
                ("chrome120", "chrome120"),
            )
        )
    return plan


def _new_session(mode: str, proxy_map: dict[str, str] | None):
    """按模式建会话；代理构造参数优先、属性赋值兜底（与 core.session 一致）。

    requests 分支关掉 trust_env，避免它偷偷读 HTTP_PROXY 而与 curl_cffi 分支行为不一致。
    """
    if mode == "requests":
        if plain_requests is None:
            raise RuntimeError("requests missing")
        session = plain_requests.Session()
        session.trust_env = False
        if proxy_map:
            session.proxies.update(proxy_map)
        return session
    if cffi_requests is None:
        raise RuntimeError("curl_cffi missing")
    kwargs: dict[str, str] = {} if mode == "default" else {"impersonate": mode}
    if proxy_map:
        try:
            return cffi_requests.Session(proxies=proxy_map, **kwargs)  # type: ignore[arg-type]
        except TypeError:  # 老版本不认构造参数 / 不认 impersonate
            session = cffi_requests.Session(**kwargs)  # type: ignore[arg-type]
            session.proxies = dict(proxy_map)
            return session
    return cffi_requests.Session(**kwargs)  # type: ignore[arg-type]


def _auth_headers(key: str, username: str) -> dict[str, str]:
    """Discourse 标准鉴权头：Api-Key + Api-Username（已核实头名，勿改成 X-Api-Key 之类）。"""
    return {
        "Api-Key": key,
        "Api-Username": username,
        "Accept": "application/json",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }


def _get(session, url: str, headers: dict[str, str]) -> tuple[int, str, dict, str]:
    """只读 GET。返回 (状态码, 正文, 响应头, 异常类名)；异常时状态码为 0。"""
    try:
        resp = session.get(url, headers=headers, timeout=TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        return 0, "", {}, _safe_error(exc)
    try:
        rh = dict(resp.headers or {})
    except Exception:  # noqa: BLE001
        rh = {}
    return int(resp.status_code or 0), (resp.text or ""), rh, ""


def _analyze(status: int, body: str, resp_headers: dict) -> tuple[bool, bool, bool]:
    """判定 (是否命中 CF 挑战, 是否经过 CF, 是否拿到 current_user)。

    cf-ray / server:cloudflare 只说明"经过 CF"，正常 Discourse JSON 也带，不能单独当
    挑战判据；挑战与否交给与签到同源的 looks_blocked()（cf-mitigated + 高特异性正文标记）。
    current_user 用 JSON 解析 + username 非空为金标准，比正文含关键字更严。
    """
    try:
        cf_challenge = bool(looks_blocked(status, body, resp_headers))
    except Exception:  # noqa: BLE001
        body_l = body[:4000].lower()
        cf_challenge = any(marker in body_l for marker in CF_MARKERS)
    ray = bool(resp_headers.get("cf-ray"))
    server_cf = "cloudflare" in str(resp_headers.get("server") or "").lower()
    cf_present = ray or server_cf

    has_current_user = False
    if status == 200:
        try:
            data = json.loads(body)
            user = (data or {}).get("current_user") or {}
            has_current_user = bool(user.get("username"))
        except Exception:  # noqa: BLE001 - 非 JSON / 结构异常一律当作没拿到
            has_current_user = False
    return cf_challenge, cf_present, has_current_user


def _probe_csrf(session, headers: dict[str, str]) -> tuple[bool, int, str]:
    """GET /session/csrf.json，只看是否拿到 token（有/无），绝不回显 token 值。"""
    status, body, _rh, err = _get(session, CSRF_URL, headers)
    if err:
        return False, status, err
    has_token = False
    if status == 200:
        try:
            has_token = bool((json.loads(body) or {}).get("csrf"))
        except Exception:  # noqa: BLE001
            has_token = False
    return has_token, status, ""


def _probe_exit_ip(proxy_map: dict[str, str] | None) -> None:
    """出口 IP 是排查 CF 的关键信息（非凭据），只打印 IP 本身，不打印探测 URL。"""
    try:
        session = _new_session("requests", proxy_map)
        resp = session.get(IP_URL, timeout=TIMEOUT)
        raw = str(resp.json().get("ip") or "") if resp.status_code == 200 else ""
    except Exception as exc:  # noqa: BLE001
        print(f"  出口 IP: FAIL ({_safe_error(exc)})")
        return
    import re

    ip = raw if re.fullmatch(r"[0-9a-fA-F:.]+", raw) else "(unparsed)"
    print(f"  出口 IP: HTTP {resp.status_code} ip={ip}")


def _env_check() -> tuple[str, str]:
    """校验环境变量并只回显"已设置(长度 N)"，绝不回显值；缺失则明确提示并退出。"""
    key = str(os.environ.get(ENV_KEY, "")).strip()
    username = str(os.environ.get(ENV_USER, "")).strip()
    print("== 环境变量（只显示有无与长度，不显示值）==")
    print(f"  {ENV_KEY}: {('已设置(长度 ' + str(len(key)) + ')') if key else '未设置'}")
    print(f"  {ENV_USER}: {('已设置(长度 ' + str(len(username)) + ')') if username else '未设置'}")
    if not key:
        print(
            f"[错误] 缺少 {ENV_KEY}：请通过环境变量提供 API Key。"
            "脚本不接命令行参数、不读文件、不猜值；凭据只存在于你自己的进程环境里。"
        )
        raise SystemExit(2)
    if not username:
        print(
            f"[错误] 缺少 {ENV_USER}：Discourse 标准鉴权需要 Api-Username 头。"
            "API Key 是不透明随机串，无法反推用户名，请自行提供该环境变量。"
        )
        raise SystemExit(2)
    return key, username


def _print_verdict(results: list[ProbeResult]) -> None:
    """结构化中文结论：先给 A/B/C 三项事实，再给三档判定与行动建议。"""
    usable = [r for r in results if r.usable]
    full = [r for r in usable if r.csrf_checked and r.csrf_ok]
    auth_any = [r for r in results if r.auth_ok]
    cf_hit = [r for r in results if r.cf_challenge]
    responded = [r for r in results if r.status > 0]
    cffi_tried = [r for r in results if r.label != "默认指纹(基线)" and not r.error]

    print("== 三项验证事实 ==")
    print(
        f"  (A) CF 挑战: 命中 {len(cf_hit)}/{len(results)} 个组合；"
        f"过 CF 且拿登录态 {len(usable)}/{len(results)} 个组合"
    )
    print(f"  (B) 登录态 current_user: {len(auth_any)}/{len(results)} 个组合拿到")
    csrf_ok_n = sum(1 for r in results if r.csrf_ok)
    print(
        f"  (C) CSRF token(只看有无): 取到 {csrf_ok_n} 个组合；"
        f"未验证写操作（全程只 GET，未发 POST/PUT）"
    )

    print("== 三档结论 ==")
    if full:
        labels = "、".join(r.label for r in full)
        grade = "方案成立"
        reason = (
            f"{labels} 组合能过 CF、拿到 current_user 且取到 CSRF token，"
            "可推进落地（用 API Key 头替代 Cookie，免浏览器同步）。"
        )
    elif usable:
        labels = "、".join(r.label for r in usable)
        grade = "部分成立"
        reason = (
            f"{labels} 组合能过 CF 并拿到 current_user，但 CSRF token 未取到或存疑；"
            "阅读上报(POST)/点赞(PUT)依赖 CSRF，写操作能否成功是剩余缺口。"
        )
    elif auth_any:
        labels = "、".join(r.label for r in auth_any)
        grade = "部分成立"
        reason = (
            f"{labels} 组合拿到了 current_user，但响应同时带 CF 挑战特征，"
            "说明 CF 可能间歇挑战；API Key 绕过 CF 的稳定性仍存疑。"
        )
    elif cf_hit and len(cf_hit) == len(results):
        grade = "不成立"
        reason = (
            "所有组合均被 Cloudflare 挑战 —— API Key 走 header 不带 cf_clearance，"
            "在当前出口下过不了 CF；此路不通，回退浏览器同步方案。"
        )
    elif responded and all(r.status in (401, 403) and not r.cf_challenge for r in responded):
        grade = "不成立"
        reason = (
            "所有实际发出请求的组合均被服务端拒绝(401/403)且未见 CF 挑战 —— "
            "API Key 未被服务端接受，请核对 Key 是否正确、是否为用户个人 API Key、"
            "用户名是否与该 Key 绑定。"
        )
    elif results and all(r.error for r in results):
        grade = "不成立"
        reason = "所有组合均网络失败（见上方异常类名）—— 先检查代理 / 网络连通性。"
    else:
        grade = "部分成立"
        detail: list[str] = []
        if cf_hit:
            detail.append(f"{len(cf_hit)} 个组合命中 CF 挑战")
        auth_fail = [r for r in responded if r.status in (401, 403) and not r.cf_challenge]
        if auth_fail:
            detail.append(
                f"{len(auth_fail)} 个组合鉴权被拒(401/403)且无 CF 特征，Key 可能无效或用户名不匹配"
            )
        if any(r.error == "ImpersonateError" for r in results):
            detail.append("有指纹组合因 curl_cffi 版本过低不支持(需 >=0.17)，建议升级后重测")
        suffix = "；".join(detail) if detail else "无一组同时满足过 CF + current_user + CSRF"
        reason = f"组合结果不一致：{suffix}，需结合上方逐项明细判断。"

    print(f"[结论] {grade}")
    print(f"  依据: {reason}")
    if not cffi_tried:
        print(
            "  提醒: 未实际发出任何 curl_cffi 指纹组合（依赖缺失或全部异常）；"
            "请装好 curl_cffi 后重测，否则无法评估不同 TLS 指纹过 CF 的能力。"
        )
    print(
        "  仍需落地实测: 写操作（阅读上报 POST /topics/timings、点赞 PUT/POST）"
        "本脚本一律不发。Discourse 用 API Key 鉴权时通常跳过 CSRF 校验，"
        "但能否真正写入必须由你本人落地后实测确认。"
    )


def main() -> int:
    key, username = _env_check()

    print("== 运行环境 ==")
    print(f"  curl_cffi: {_curl_version()}（firefox153/154/155 需要 >=0.17）")
    print(f"  输出模式: {'DRY_RUN(离线冒烟，不发网络请求)' if DRY_RUN else 'REAL(真实探测)'}")
    print("  只读承诺: 全程只 GET；不写文件、不 commit / push、不发任何签到写操作。")

    if DRY_RUN:
        print("== 探测组合（DRY_RUN，未发请求）==")
        for label, _mode in _plan():
            print(f"  - {label}")
        print("[结论] DRY_RUN 模式：未发网络请求，不产生结论（仅验证脚本与输出结构）。")
        return 0

    proxy = _proxy()
    proxy_map = {"http": proxy, "https": proxy} if proxy else None
    print(f"  代理: {'已配置(值不显示)' if proxy else '未配置(直连)'}")

    print("== 出口 IP（排查 CF 用，非凭据）==")
    _probe_exit_ip(proxy_map)

    headers = _auth_headers(key, username)
    results: list[ProbeResult] = []
    print("== API Key 鉴权探测（只读 GET）==")
    for index, (label, mode) in enumerate(_plan()):
        if index:
            time.sleep(GAP_SECONDS)
        print(f"  --- 组合: {label} ---")
        try:
            session = _new_session(mode, proxy_map)
        except Exception as exc:  # noqa: BLE001
            why = _safe_error(exc)
            print(f"    {SESSION_PATH}: SKIP ({why})")
            results.append(ProbeResult(label=label, error=why))
            continue
        status, body, rh, err = _get(session, SESSION_URL, headers)
        if err:
            print(f"    {SESSION_PATH}: FAIL ({err})")
            results.append(ProbeResult(label=label, error=err))
            continue
        cf_challenge, cf_present, has_user = _analyze(status, body, rh)
        print(
            f"    {SESSION_PATH}: HTTP {status} "
            f"current_user={_yes(has_user)} cf_challenge={_yes(cf_challenge)} "
            f"cf_present={_yes(cf_present)} body_len={len(body)}"
        )
        result = ProbeResult(
            label=label,
            status=status,
            has_current_user=has_user,
            cf_challenge=cf_challenge,
            cf_present=cf_present,
        )
        if status == 200 and has_user:
            time.sleep(GAP_SECONDS / 2)
            token_ok, csrf_status, csrf_err = _probe_csrf(session, headers)
            result.csrf_checked = True
            result.csrf_ok = token_ok
            result.csrf_status = csrf_status
            detail = f" ({csrf_err})" if csrf_err else ""
            print(
                f"    {CSRF_PATH}: HTTP {csrf_status} csrf_token={_yes(token_ok)}{detail}"
            )
        else:
            print(f"    {CSRF_PATH}: SKIP（本组合未拿到登录态）")
        results.append(result)

    _print_verdict(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
