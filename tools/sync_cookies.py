#!/usr/bin/env python3
"""把本机浏览器里的登录态，一键推送到 NAS 上的签到面板。

为什么是这个思路
----------------
论坛（尤其挂瑞数的站点、LinuxDo 的 Cloudflare）的会话 cookie 只有几小时到
几天有效期。你每天本来就会用浏览器逛这些站，cookie 一直是最新的；与其在 NAS 上
装个 1GB 的 Playwright 去"模拟登录"，不如把浏览器里现成的那份同步过去。

零第三方依赖（只用标准库），因为这是给 Windows 本机双击运行的脚本，
不该为了传几个 cookie 先装一堆包。

用法
----
    # 最常用：自动找 Firefox，推到 NAS
    python tools/sync_cookies.py --nas http://192.168.1.10:8080

    # 第一次会问面板口令，之后用 Windows DPAPI 记住（只有你这台机器的这个账户能解）
    python tools/sync_cookies.py --nas http://192.168.1.10:8080 --remember

    # 只看会推送什么，不真的发出去
    python tools/sync_cookies.py --dry-run

    # 只同步两个站
    python tools/sync_cookies.py --nas ... --sites kafan,linuxdo

    # 顺手让 NAS 立刻验一次登录态
    python tools/sync_cookies.py --nas ... --check

    # Edge / Chrome 用户：先用 Cookie-Editor 扩展导出 JSON，再喂进来
    python tools/sync_cookies.py --nas ... --from-json cookies.json

    # 看看本机有哪些浏览器 profile
    python tools/sync_cookies.py --list

    # 默认同步前会让 Firefox 打开目标站点续期；不想弹浏览器就关掉
    python tools/sync_cookies.py --nas ... --sites linuxdo --no-renew

读到的是 cookie 数据库副本，不会改动浏览器本身；Firefox 正在运行也能读。
默认的"同步前续期"会用命令行让本机 Firefox 打开目标站点，等几秒让新 cookie
写回数据库后再复制；这一步失败只会提示，不影响原有同步。
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------------- #
# 站点 <-> 域名
# ---------------------------------------------------------------------- #
# 只要 host 等于域名或它的子域，就算这个站点的 cookie。
# 百度系两个站点共用 .baidu.com 下的 BDUSS，所以都配 "baidu.com"，
# 拿到同一份登录态是对的（多带几个无关 cookie 不影响）。
DOMAINS: dict[str, tuple[str, ...]] = {
    "BAIDUWP": ("baidu.com",),
    "TIEBA": ("baidu.com",),
    "BILIBILI": ("bilibili.com",),
    "SMZDM": ("smzdm.com",),
    "V2EX": ("v2ex.com",),
    "NODESEEK": ("nodeseek.com",),
    "LINUXDO": ("linux.do",),
    "FNNASCLUB": ("fnnas.com",),
    "WNFLB": ("wnflb2023.com",),
    "KAFAN": ("kafan.cn",),
    "ENSHAN": ("right.com.cn",),
    "TEKQART": ("tekqart.com",),
    "HDWING": ("hdwing.org",),
    "CHDBITS": ("ptchdbits.co",),
}

# 这些站点的 cookie 拿过去也没用：天翼云盘走账密 + SDK，跟浏览器会话无关
SKIP_HINT = {"TY189": "账密登录站点，不需要同步 cookie"}

STORE_NAME = "checkin-sync"

# 同步前会话续期：只有能用固定公开 URL 触发续期的站点才放进来。
# 没有配 URL 的站点一律不驱动浏览器，避免误伤（比如只在别的站点同步时弹窗）。
RENEW_URLS: dict[str, str] = {
    "LINUXDO": "https://linux.do/",
}

# 登录凭据自检：LinuxDo 是 Discourse 论坛，真正决定登录态的是 _t（HttpOnly 登录令牌，
# 从「网络 → 请求标头 → Cookie」整行复制，不是 CSRF token）或 _forum_session（会话 cookie），
# 二者至少有一个就能登录；最终判据是站点 /session/current.json 的 current_user。
# 旧版检查的 linux_do_credit_session_id / linux_do_cdk_session_id 是积分商城 / CDK 的
# 功能票据，12-08 实测缺这两张票时签到照样 200 成功、读到完整登录态数据，与论坛登录态无关。
# 语义是「任选其一」，不是「全都要有」——只判断这些名字是否至少一个出现在快照里。
# 与 checkin/cookiesync.py 的 SESSION_TICKETS 保持一致（本脚本刻意不 import checkin，
# 所以两边各留一份同名常量，不要只改其中一边）。
SESSION_TICKETS: dict[str, tuple[str, ...]] = {
    "LINUXDO": ("_t", "_forum_session"),
}
WARNING_LOG = "sync-warnings.log"

DEFAULT_RENEW_WAIT = 10  # 打开标签页后等 cookie 写进 sqlite/WAL 的秒数
MAX_RENEW_WAIT = 120     # 上限，防止误传一个巨大值把计划任务卡死
NO_RENEW_ENV = "CHECKIN_NO_RENEW"  # 无人值守环境可设成 1，无需改命令行


# ---------------------------------------------------------------------- #
# 本机小配置（记住 profile 路径、记住口令）
# ---------------------------------------------------------------------- #
def store_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / STORE_NAME


def config_file() -> Path:
    return store_dir() / "config.json"


def load_config() -> dict:
    try:
        data = json.loads(config_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(**kwargs) -> None:
    data = load_config()
    data.update({key: value for key, value in kwargs.items() if value})
    try:
        path = config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------------- #
# 输出
# ---------------------------------------------------------------------- #
def _say(text: str = "") -> None:
    try:
        print(text)
    except UnicodeEncodeError:  # 老 cmd 用 GBK，实在打不出来就降级
        print(text.encode("gbk", "replace").decode("gbk"))


def _ok(text: str) -> None:
    _say(f"  [OK]   {text}")


def _warn(text: str) -> None:
    _say(f"  [!!]   {text}")


def _info(text: str) -> None:
    _say(f"         {text}")


# ---------------------------------------------------------------------- #
# Firefox profile 发现
# ---------------------------------------------------------------------- #
def firefox_root() -> Path | None:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Mozilla" / "Firefox"
    return None


def parse_profiles_ini(root: Path) -> list[dict]:
    """极简 INI 解析：只要 [ProfileN] 段里的 Path / IsRelative / Default。"""
    ini = root / "profiles.ini"
    if not ini.exists():
        return []
    profiles: list[dict] = []
    current: dict | None = None
    try:
        lines = ini.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            if current is not None:
                profiles.append(current)
            section = line[1:-1]
            current = {"section": section} if section.lower().startswith("profile") else None
            continue
        if current is None or "=" not in line:
            continue
        key, _, value = line.partition("=")
        current[key.strip()] = value.strip()
    if current is not None:
        profiles.append(current)

    out: list[dict] = []
    for item in profiles:
        raw_path = item.get("Path")
        if not raw_path:
            continue
        relative = str(item.get("IsRelative", "1")) != "0"
        folder = (root / raw_path) if relative else Path(raw_path)
        out.append(
            {
                "path": folder,
                "name": item.get("Name") or folder.name,
                "default": str(item.get("Default", "0")) == "1",
            }
        )
    return out


def discover_firefox(explicit: str | None = None) -> list[dict]:
    """按可信度排好序返回候选 profile（每个都带 cookies.sqlite 是否存在）。

    没显式指定时，先看上次记住的路径 —— RunningCheese 这类便携版
    （Firefox 装在 D 盘、profile 直接放在 Profiles 目录下）不会被 profiles.ini 收录，
    每次手打一长串带空格的路径太不现实。
    """
    candidates: list[dict] = []

    if not explicit:
        remembered = str(load_config().get("profile") or "")
        if remembered and Path(remembered).exists():
            explicit = remembered

    if explicit:
        target = Path(explicit).expanduser()
        if target.is_file():
            candidates.append({"path": target.parent, "name": target.parent.name, "db": target, "default": True})
        elif target.is_dir():
            candidates.append({"path": target, "name": target.name, "db": target / "cookies.sqlite", "default": True})
        return [c for c in candidates if Path(c["db"]).exists()]

    root = firefox_root()
    if not root:
        return []

    for profile in parse_profiles_ini(root):
        db = profile["path"] / "cookies.sqlite"
        if db.exists():
            candidates.append({"path": profile["path"], "name": profile["name"], "db": db, "default": profile["default"]})

    # profiles.ini 不存在 / 被改坏时的兜底：直接扫目录
    profiles_dir = root / "Profiles"
    if profiles_dir.exists():
        for folder in sorted(profiles_dir.iterdir()):
            db = folder / "cookies.sqlite"
            if folder.is_dir() and db.exists() and not any(c["db"] == db for c in candidates):
                candidates.append({"path": folder, "name": folder.name, "db": db, "default": False})

    def rank(item):
        name = item["name"].lower()
        return (0 if item["default"] else 1, 0 if "default-release" in name else 1, -item["db"].stat().st_mtime)

    return sorted(candidates, key=rank)


# ---------------------------------------------------------------------- #
# 同步前会话续期（驱动 Firefox 自己访问站点）
# ---------------------------------------------------------------------- #
def discover_firefox_exe(explicit: str | None = None) -> Path | None:
    """找到可执行的 firefox.exe；找不到返回 None（续期是增强，不是前提）。

    查找顺序：命令行显式指定 → 本地配置 → 从已记住的 profile 反推便携版安装根
    → 常见安装目录。全程只读文件系统，不启动进程、不抛异常。
    """
    candidates: list[Path] = []

    def add(value: str | None) -> None:
        if value and value.strip():
            try:
                candidates.append(Path(value.strip()).expanduser())
            except (OSError, RuntimeError, ValueError):
                pass  # 配置里写坏了也只当没配，绝不因此中断同步

    add(explicit)
    add(str(load_config().get("firefox_exe") or ""))

    # 便携版：<安装根>/Profiles/<名字> 是 profile，exe 在 <安装根>/Firefox/firefox.exe
    remembered = str(load_config().get("profile") or "")
    if remembered:
        profile_path = Path(remembered).expanduser()
        add(str(profile_path / "firefox.exe"))
        for parent in (profile_path, *profile_path.parents):
            if parent.name.lower() == "profiles":
                install = parent.parent
                add(str(install / "Firefox" / "firefox.exe"))
                add(str(install / "firefox.exe"))
                break

    for root_name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        root = os.environ.get(root_name)
        if not root:
            continue
        base = Path(root)
        add(str(base / "RunningCheeseFirefox" / "Firefox" / "firefox.exe"))
        add(str(base / "Mozilla Firefox" / "firefox.exe"))
        add(str(base / "Firefox" / "firefox.exe"))

    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def renew_sessions(
    sites: set[str] | None,
    explicit_exe: str | None = None,
    wait_seconds: int = DEFAULT_RENEW_WAIT,
) -> bool:
    """复制 cookie 前让本机 Firefox 打开目标站点，触发服务端会话续期。

    sites 为 None 表示"同步全部站点"，此时驱动所有配了 URL 的站点。
    返回 True 表示确实驱动过浏览器，False 表示跳过。
    任何失败（找不到 exe、进程起不来、等待被打断）都只提示不抛出，
    调用方无条件继续原有同步流程。
    """
    selected = set(sites) if sites is not None else set(RENEW_URLS)
    targets = [key for key in RENEW_URLS if key in selected]
    if not targets:
        _info("没有需要续期的站点，跳过浏览器驱动")
        return False

    exe = discover_firefox_exe(explicit_exe)
    if exe is None:
        _warn("没找到 firefox.exe，跳过会话续期（继续用已有 cookie 同步）")
        return False

    try:
        delay = max(0, min(int(wait_seconds), MAX_RENEW_WAIT))
    except (TypeError, ValueError):
        delay = DEFAULT_RENEW_WAIT

    try:
        _info(f"会话续期：让 Firefox 打开 {'、'.join(targets)}，等 {delay} 秒写回 cookie ...")
        # --new-tab：Firefox 已在跑就复用窗口开新标签，没跑就自然起一个新窗口。
        # 不 wait()：GUI 进程不会退出，等它只会把计划任务卡死；固定 sleep 就是超时上限。
        subprocess.Popen([str(exe), "--new-tab", *(RENEW_URLS[key] for key in targets)])
        if delay:
            time.sleep(delay)
        _ok("会话续期完成，开始复制最新 cookie")
        return True
    except Exception as exc:  # noqa: BLE001 —— 续期失败绝不能阻断同步
        _warn(f"会话续期失败，跳过（继续用已有 cookie 同步）：{type(exc).__name__}")
        return False


# ---------------------------------------------------------------------- #
# 读 cookie
# ---------------------------------------------------------------------- #
def copy_db(path: Path) -> Path:
    """复制一份再读：Firefox 正在运行时数据库是锁着的，直接连会 database is locked。

    WAL 模式还要把 -wal 一起复制，否则最近写入的 cookie 可能还没落进主库。
    """
    tmpdir = Path(tempfile.mkdtemp(prefix="checkin-cookies-"))
    target = tmpdir / "cookies.sqlite"
    shutil.copy2(path, target)
    for suffix in ("-wal", "-shm"):
        side = Path(str(path) + suffix)
        if side.exists():
            try:
                shutil.copy2(side, Path(str(target) + suffix))
            except OSError:
                pass
    return target


def rows_from_firefox(db: Path) -> list[dict]:
    tmp = copy_db(db)
    try:
        # 读的是副本，用普通模式最省事；URI 模式在 Windows 盘符路径上容易踩坑
        conn = sqlite3.connect(str(tmp))
        try:
            cursor = conn.execute(
                "SELECT host, name, value, expiry, lastAccessed "
                "FROM moz_cookies WHERE value <> '' ORDER BY lastAccessed DESC"
            )
            return [
                {
                    "domain": str(host),
                    "name": str(name),
                    "value": str(value),
                    "expiry": normalise_expiry(int(expiry or 0)),
                }
                for host, name, value, expiry, _ in cursor.fetchall()
            ]
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


def rows_from_json(path: Path) -> list[dict]:
    """Cookie-Editor / EditThisCookie 导出的 JSON，数组或 {cookies:[...]} 都认。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("cookies") or data.get("data") or []
    if not isinstance(data, list):
        raise ValueError("这个 JSON 不是 cookie 数组")

    out: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        value = item.get("value")
        if not name or value in (None, ""):
            continue
        expiry = item.get("expirationDate") or item.get("expires") or 0
        try:
            expiry = int(float(expiry))
        except (TypeError, ValueError):
            expiry = 0
        out.append(
            {
                "domain": str(item.get("domain") or item.get("host") or ""),
                "name": str(name),
                "value": str(value),
                "expiry": normalise_expiry(expiry),
            }
        )
    return out


def host_matches(host: str, domain: str) -> bool:
    host = host.lstrip(".").lower()
    domain = domain.lower()
    return host == domain or host.endswith("." + domain)


def normalise_expiry(value: int) -> int:
    """把 expiry 统一成「秒」。

    Firefox 自己的库里存的是秒，但从 Chrome / Edge 导入过来的 cookie 存的是**毫秒**
    （实测一份 RunningCheese 的库里，有的 cookie 过期时间算出来是 57552 年后）。
    17 位量级（> 1e11）只可能是毫秒，直接除以 1000。
    """
    if not value or value <= 0:
        return 0
    if value > 100_000_000_000:
        return value // 1000
    return value


def iso_time(stamp: int) -> str | None:
    """把 unix 时间戳转成 ISO 字符串。

    真实 cookie 库里什么都有：毫秒时间戳、被站点设成 9999 年的极值，
    直接扔给 time.localtime() 会抛 OSError 22。这里统一兜住，
    超出可表示范围就当作"没有明确过期时间"。
    """
    stamp = normalise_expiry(stamp)
    if not stamp or stamp <= 0:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(stamp))
    except (OSError, OverflowError, ValueError):
        return None


def build_cookies(rows: list[dict], wanted: set[str] | None = None) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """按站点聚合 cookie，返回 ({KEY: {cookie, expires}}, {KEY: [被丢掉的过期名]})。"""
    now = int(time.time())
    buckets: dict[str, dict[str, str]] = {}
    expires_at: dict[str, int] = {}
    dropped: dict[str, list[str]] = {}

    for row in rows:
        if row["expiry"] and row["expiry"] < now:
            continue  # 已经过期的，带上只会让服务端判定会话异常
        for key, domains in DOMAINS.items():
            if wanted and key not in wanted:
                continue
            if not any(host_matches(row["domain"], d) for d in domains):
                continue
            bucket = buckets.setdefault(key, {})
            if row["name"] in bucket:
                continue  # 同一个名字多条（容器标签页），保留最新那条
            bucket[row["name"]] = row["value"]
            if row["expiry"]:
                current = expires_at.get(key, 0)
                # 取最早过期的那个：整体会话通常由最脆弱的那条 cookie 决定
                if current == 0 or row["expiry"] < current:
                    expires_at[key] = row["expiry"]

    payload: dict[str, dict] = {}
    for key, cookies in buckets.items():
        if not cookies:
            continue
        text = "; ".join(f"{name}={value}" for name, value in cookies.items())
        payload[key] = {"cookie": text, "expires": iso_time(expires_at.get(key, 0))}
    return payload, dropped


def _cookie_names(text: str) -> set[str]:
    """从 "a=1; b=2" 里取 cookie 名字；不依赖 checkin.core，保持本脚本零依赖。"""
    names: set[str] = set()
    for part in str(text or "").split(";"):
        name = part.partition("=")[0].strip()
        if name:
            names.add(name)
    return names


def session_ticket_gaps(payload: dict[str, dict]) -> dict[str, list[str]]:
    """检查站点快照是否至少有一个登录凭据，返回 {站点: [被检查的凭据名]}。

    语义是「任选其一」：SESSION_TICKETS 里的名字只要有一个出现就算有登录态，
    全部都不在才算缺口（Discourse 的 _t 与 _forum_session 任意一个都能维持登录）。
    返回值里的 list 是被检查过的凭据名，供提示语引用，不是「每个名字都缺」。
    积分商城 / CDK 的功能票据不在此列，缺它们不代表没有登录态。

    只检查 payload 里实际存在的站点：用户在浏览器里没登录过的站点不该报警。
    这个检查是"发现问题"而非"阻断同步"——其它站点照常推送，但异常必须能被看见。
    """
    gaps: dict[str, list[str]] = {}
    for key, names in SESSION_TICKETS.items():
        item = payload.get(key)
        if not item:
            continue
        present = _cookie_names(item.get("cookie", ""))
        if not any(name in present for name in names):
            gaps[key] = list(names)
    return gaps


def warn_to_log(text: str) -> None:
    """把告警写进本机小配置目录：pythonw 计划任务没有控制台，stdout 没人看得到。"""
    try:
        path = store_dir() / WARNING_LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {text}\n")
    except OSError:
        pass  # 日志失败绝不能影响同步本身


# ---------------------------------------------------------------------- #
# 推送
# ---------------------------------------------------------------------- #
def secret_file() -> Path:
    return store_dir() / "panel_secret.bin"


def dpapi(data: bytes, protect: bool) -> bytes:
    """Windows 数据保护 API：只有当前用户的当前账户能解开，别的机器/别的用户无效。"""
    if os.name != "nt":
        raise OSError("DPAPI 只在 Windows 上可用")
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buffer = ctypes.create_string_buffer(data, len(data))
    blob_in = DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    blob_out = DataBlob()

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [
        ctypes.POINTER(DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DataBlob),
    ]
    fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]

    # 加 CRYPTPROTECT_UI_FORBIDDEN，避免弹窗要确认
    if not fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)):
        raise OSError("DPAPI 调用失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def load_saved_password() -> str:
    env = os.environ.get("PANEL_PASSWORD", "").strip()
    if env:
        return env
    path = secret_file()
    if not path.exists():
        return ""
    try:
        return dpapi(path.read_bytes(), protect=False).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""


def save_password(password: str) -> bool:
    try:
        path = secret_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(dpapi(password.encode("utf-8"), protect=True))
        return True
    except Exception:  # noqa: BLE001
        return False


def normalise_nas(value: str) -> str:
    text = (value or "").strip().rstrip("/")
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    if not text.endswith("/api/cookies"):
        text = text + "/api/cookies"
    return text


def push(url: str, password: str, cookies: dict, check: bool, timeout: int = 20) -> dict:
    body = json.dumps(
        {"cookies": cookies, "source": "firefox-sync", "check": check},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {password}",
            "User-Agent": "checkin-cookie-sync/1.0",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


# ---------------------------------------------------------------------- #
# 主流程
# ---------------------------------------------------------------------- #
def list_profiles() -> int:
    remembered = str(load_config().get("profile") or "")
    if remembered:
        _say(f"已记住的 profile：{remembered}")
        _say("（不加 --profile 时会自动用它；想换一个就再传一次 --profile）")
        _say("")
    profiles = discover_firefox()
    if not profiles:
        _warn("没找到 Firefox profile")
        _info(f"常见位置：{firefox_root()}")
        _info("如果 Firefox 装在别的盘 / 是便携版，用 --profile <目录> 手动指定")
        return 1
    _say(f"发现 {len(profiles)} 个 Firefox profile：")
    for index, item in enumerate(profiles):
        mark = " <- 默认" if item["default"] else ""
        size = item["db"].stat().st_size
        _say(f"  [{index}] {item['name']}{mark}")
        _info(f"{item['db']}  ({size // 1024} KB)")
    _info("用 --profile \"路径\" 指定，指定过一次就会记住")
    return 0


def describe(payload: dict) -> None:
    for key in sorted(payload):
        cookie = payload[key]["cookie"]
        count = len([part for part in cookie.split(";") if "=" in part])
        size = len(cookie)
        expire = payload[key].get("expires")
        tail = f"，最早 {expire} 过期" if expire else "，会话级 cookie"
        _say(f"  {key:<10} {count} 个字段 {size} 字节{tail}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="把本机浏览器 cookie 推送到 NAS 签到面板",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--nas", help="NAS 面板地址，如 http://192.168.1.10:8080")
    parser.add_argument("--password", help="面板口令（不填则读环境变量 / 已保存的 / 交互输入）")
    parser.add_argument("--remember", action="store_true", help="用 Windows DPAPI 记住口令，之后免输")
    parser.add_argument("--profile", help="Firefox profile 目录，或直接给 cookies.sqlite 路径")
    parser.add_argument("--from-json", help="改读 Cookie-Editor 等扩展导出的 JSON（Edge/Chrome 走这条）")
    parser.add_argument("--sites", help="只同步这些站点，逗号分隔，如 kafan,linuxdo")
    parser.add_argument("--dry-run", action="store_true", help="只显示会推什么，不发送")
    parser.add_argument("--check", action="store_true", help="推送后让 NAS 立刻验证登录态")
    parser.add_argument("--list", action="store_true", help="列出本机 Firefox profile")
    parser.add_argument(
        "--no-renew", action="store_true",
        help="同步前不驱动 Firefox 访问站点续期（不想弹浏览器 / CI 用）",
    )
    parser.add_argument(
        "--renew-wait", type=int, default=DEFAULT_RENEW_WAIT,
        help=f"打开站点后等 cookie 写回的秒数（默认 {DEFAULT_RENEW_WAIT}，上限 {MAX_RENEW_WAIT}）",
    )
    parser.add_argument("--renew-exe", help="firefox.exe 路径（可选，默认自动发现）")
    args = parser.parse_args(argv)

    if args.list:
        return list_profiles()

    # 站点筛选先算出来：续期只驱动真正要同步的站点。
    wanted: set[str] | None = None
    if args.sites:
        wanted = {item.strip().upper() for item in args.sites.replace(" ", ",").split(",") if item.strip()}
        unknown = sorted(wanted - set(DOMAINS) - set(SKIP_HINT))
        if unknown:
            _warn(f"不认识的站点：{'、'.join(unknown)}")
            _info(f"可选：{'、'.join(sorted(DOMAINS))}")

    # 1) 找 cookie 数据
    if args.from_json:
        path = Path(args.from_json).expanduser()
        if not path.exists():
            _warn(f"文件不存在：{path}")
            return 1
        rows = rows_from_json(path)
        source = f"JSON 导入（{path.name}）"
    else:
        profiles = discover_firefox(args.profile)
        if not profiles:
            _warn("没找到 Firefox 的 cookies.sqlite")
            _info("可能的原因：这台机器没装 / 没用过 Firefox，或者 profile 在别的盘")
            _info("排查：python tools/sync_cookies.py --list")
            _info("Edge / Chrome 用户：装 Cookie-Editor 扩展 → 导出 JSON → --from-json cookies.json")
            return 1
        picked = profiles[0]
        # 同步前续期：只在 Firefox 复制路径、非 dry-run、未显式/环境关闭时尝试。
        # --from-json / --list 走不到这里；--dry-run 绝不弹浏览器。
        if not args.no_renew and not args.dry_run and os.environ.get(NO_RENEW_ENV) != "1":
            try:
                renew_sessions(
                    sites=wanted,
                    explicit_exe=args.renew_exe,
                    wait_seconds=args.renew_wait,
                )
            except Exception as exc:  # noqa: BLE001 —— 双保险：续期任何意外都不阻断同步
                _warn(f"会话续期异常，已跳过（继续用已有 cookie 同步）：{type(exc).__name__}")
        rows = rows_from_firefox(Path(picked["db"]))
        source = f"Firefox / {picked['name']}"
        # 便携版之类的自定义路径记下来，下次不用再传
        if args.profile and load_config().get("profile") != str(Path(picked["path"])):
            save_config(profile=str(Path(picked["path"])))
            _info(f"已记住 profile 路径，下次只写 --nas 就行")

    if not rows:
        _warn("cookie 库是空的（浏览器可能从没登录过这些站）")
        return 1

    # 2) 按站点归拢（wanted 已在前面算好，续期和这里共用同一份筛选）
    payload, _ = build_cookies(rows, wanted)

    _say("")
    _say(f"来源：{source}，共 {len(rows)} 条 cookie")
    if not payload:
        _warn("这些站点一个都没匹配上——你在这个浏览器里登录过它们吗？")
        _info("提示：cookie 是按域名归属的，必须用同一个浏览器访问过对应站点")
        return 1

    _say(f"匹配到 {len(payload)} 个站点：")
    describe(payload)

    # 登录凭据自检：过期凭据已被 build_cookies 丢掉，此时静默推送等于白跑一趟。
    # 明确告警并落盘（pythonw 无控制台）；只提示"可能缺登录态"，不替
    # /session/current.json 下"签到必被拒"的确定性结论（12-08 已实证推翻）。
    gaps = session_ticket_gaps(payload)
    for key, names in gaps.items():
        message = (
            f"{key} 快照里没找到登录凭据（{'、'.join(names)} 都不在）："
            "这份快照可能缺少登录态，签到可能失败。"
            "请在浏览器里重新登录该站点，再重新同步一次最新 Cookie。"
        )
        _warn(message)
        warn_to_log(message)

    missing = sorted(set(DOMAINS) - set(payload) - (wanted or set()))
    if missing:
        _say("")
        _info(f"这些站点没找到 cookie（跳过）：{'、'.join(missing)}")

    if args.dry_run:
        _say("")
        _ok("dry-run：以上是预览，没有发送任何数据")
        return 0

    # 3) 推送
    url = normalise_nas(args.nas or "")
    if not url:
        _warn("缺少 --nas 参数，例如 --nas http://192.168.1.10:8080")
        return 1

    password = (args.password or "").strip() or load_saved_password()
    if not password:
        try:
            password = getpass.getpass("面板口令（输入时不显示）：").strip()
        except (EOFError, KeyboardInterrupt):
            _warn("已取消")
            return 1
    if not password:
        _warn("口令不能为空")
        return 1

    _say("")
    _say(f"推送到 {url} ...")
    try:
        result = push(url, password, payload, check=args.check)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            pass
        if exc.code == 401:
            _warn("口令不对（401）。检查 --password，或删除已保存的口令后重试")
            _info(str(secret_file()))
        elif exc.code == 403:
            _warn("面板禁止写入（403）。检查 PANEL_ALLOW_EDIT 是否被设成 false")
            _info(detail)
        else:
            _warn(f"服务器返回 HTTP {exc.code}")
            _info(detail)
        return 1
    except urllib.error.URLError as exc:
        _warn(f"连不上 NAS：{exc.reason}")
        _info("确认 1) NAS 的 IP 和端口 2) 容器在跑 3) 和 NAS 在同一局域网")
        return 1
    except Exception as exc:  # noqa: BLE001
        _warn(f"推送失败：{exc}")
        return 1

    if not result.get("ok"):
        _warn(str(result.get("message") or "面板没有接受这次推送"))
        return 1

    _ok(f"已写入 {result.get('written', 0)} 个站点（{result.get('updated_at', '')}）")
    ignored = result.get("ignored") or []
    if ignored:
        _info(f"面板忽略了这些（没有 cookie 字段的站点）：{'、'.join(ignored)}")

    checks = result.get("checks") or {}
    if checks:
        _say("")
        _say("登录态检测：")
        for key in sorted(checks):
            item = checks[key]
            status = item.get("status")
            label = {"ok": "有效", "bad": "已失效", "unknown": "没测出来", "unsupported": "不支持检测"}.get(status, status)
            _say(f"  {key:<10} {label}  {item.get('message', '')}")

    if args.remember:
        # 记的是"这次实际用的口令"，不管它是命令行传的、环境变量读的，还是刚交互输入的
        if save_password(password):
            _ok("口令已用 DPAPI 记住，下次不用再输")
        else:
            _warn("口令没能保存（DPAPI 不可用），下次仍需要输入")

    _say("")
    _say("完成。cookie 已进 data/cookies.json，下一次签到就会用它（不用重启容器）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
