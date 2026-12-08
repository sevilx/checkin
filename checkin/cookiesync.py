"""浏览器 Cookie 同步层：`data/cookies.json`。

为什么单独一层
--------------
`.env` 要重启容器、config.json 要改文件、面板设置会"接管整个站点"，
而浏览器 cookie 是**会过期、需要频繁刷新**的东西，混在它们里面很难受：

* 存在这里只覆盖 `cookie` 这一个字段，不动 proxy / 备注 / 其他字段；
* 清空这个文件就回到 `.env` / 面板的配置，不破坏原有优先级；
* 每条记录带同步时间，面板能直接告诉你"这个 cookie 是 3 小时前的"，过期了能看出来。

优先级：**同步层 > 面板设置 > 环境变量 > config.json**（仅针对 cookie 字段）。

文件里是明文凭据，权限固定 0600，只存在于挂载出去的 `./data`，不进 git、不进镜像。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

from . import store

FILENAME = "cookies.json"
VERSION = 1

# 超过这个时长的同步记录在面板上标黄：多数论坛的会话 cookie 撑不过一两天。
# 瑞数 / Cloudflare 站点尤其短，这里取一个通用的偏保守值。
STALE_HOURS = 48

# 站点登录凭据：LinuxDo 是 Discourse 论坛，真正决定登录态的是 _t（HttpOnly 登录令牌，
# 不是 CSRF token）或 _forum_session（会话 cookie），二者至少有一个即可；最终判据是
# /session/current.json 的 current_user（见 sites/linuxdo.py 的 verify() / run()）。
# 旧版检查的 linux_do_credit_session_id / linux_do_cdk_session_id 是积分商城 / CDK 的
# 功能票据，12-08 实测缺这两张票时签到照样 200 成功、读到完整登录态数据，与登录态无关。
# 语义是「任选其一」，不是「全都要有」；与 tools/sync_cookies.py 的 SESSION_TICKETS
# 保持一致（那边是 Windows 侧独立工具，刻意不 import checkin，所以两边各留一份，
# 不要只改其中一边）。
SESSION_TICKETS: dict[str, tuple[str, ...]] = {
    "LINUXDO": ("_t", "_forum_session"),
}
# 超过这个时长视为「隔夜旧快照」：会话票据的寿命就在一天量级。
OVERNIGHT_HOURS = 12


def path():
    return store.DATA_DIR / FILENAME


def load() -> dict:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(data: dict) -> dict:
    store.ensure_dir()
    payload = dict(data)
    payload["version"] = VERSION
    payload["updated_at"] = datetime.now().isoformat(timespec="seconds")

    target = path()
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, target)
    return payload


# ---------------------------------------------------------------------- #
# 读
# ---------------------------------------------------------------------- #
def _sites(data: dict | None = None) -> dict:
    sites = (load() if data is None else data).get("sites")
    return sites if isinstance(sites, dict) else {}


def entry(key: str) -> dict:
    """某个站点的同步记录；没有就返回空 dict。"""
    raw = _sites().get(str(key).upper())
    return raw if isinstance(raw, dict) and raw.get("cookie") else {}


def cookie_for(key: str) -> str:
    return str(entry(key).get("cookie") or "")


def has(key: str) -> bool:
    return bool(cookie_for(key))


def synced_at(key: str) -> str:
    return str(entry(key).get("at") or "")


def _age_hours(stamp: str):
    if not stamp:
        return None
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    # 带时区的 ISO（...+00:00 / Z）会得到 aware datetime，必须换成同一基准的 now()
    # 才能相减：拿 naive now() 去减会抛 TypeError，把可操作的失败提示替换成堆栈。
    now = datetime.now(moment.tzinfo) if moment.tzinfo is not None else datetime.now()
    return round((now - moment).total_seconds() / 3600, 1)


def age_hours(key: str):
    """同步层某站点 cookie 距上次同步的小时数；没有记录返回 None。"""
    return _age_hours(synced_at(key))


def freshness_note(key: str) -> str:
    """一句话说明同步层 cookie 为什么可能不可信；不回显任何 cookie 值。

    两个独立信号，任一命中就给提示（都不是确定性结论）：

    * 登录凭据缺失：_t / _forum_session 都不在，可能没有登录态；
      旧版误查的 credit / cdk 功能票据与论坛登录态无关，不再作为判据；
    * 快照陈旧：隔夜的会话 cookie 可能已轮换。

    真正是否登录由签到时 /session/current.json 的 current_user 实测决定。
    供签到失败提示直接引用，让用户先做成本最低的"重新同步"，
    不必拿旧快照反复改 UA / 换指纹瞎试。
    """
    item = entry(key)
    if not item:
        return ""
    from .core import parse_cookie

    cookies = parse_cookie(str(item.get("cookie") or ""))
    names = SESSION_TICKETS.get(str(key).upper(), ())
    missing_login = bool(names) and not any(name in cookies for name in names)
    age = age_hours(key)
    if not missing_login and (age is None or age < OVERNIGHT_HOURS):
        return ""
    reasons: list[str] = []
    if missing_login:
        reasons.append("登录凭据缺失（_t / _forum_session 都不在）")
    if age is not None and age >= OVERNIGHT_HOURS:
        reasons.append(f"快照隔夜未刷新（距上次同步 {age:g} 小时）")
    return (
        f"{str(key).upper()} 同步层 cookie：" + "、".join(reasons)
        + "。这些只是排查线索，不代表一定登录失败——最终以签到时 "
        "/session/current.json 的实测结果为准；若确实失败，"
        "先在浏览器重新登录该站点并同步一次最新 Cookie，比改 UA / 换指纹更省时间。"
    )


def _cookie_names(cookie: str) -> list[str]:
    from .core import parse_cookie

    return list(parse_cookie(cookie).keys())


def summary() -> dict:
    """给面板用的概览：不返回明文，只给状态。"""
    from .core import mask

    out: dict[str, dict] = {}
    for key, raw in _sites().items():
        if not isinstance(raw, dict) or not raw.get("cookie"):
            continue
        cookie = str(raw["cookie"])
        age = _age_hours(str(raw.get("at") or ""))
        names = _cookie_names(cookie)
        out[str(key).upper()] = {
            "at": str(raw.get("at") or ""),
            "source": str(raw.get("source") or ""),
            "age_hours": age,
            "stale": bool(age is not None and age > STALE_HOURS),
            "masked": mask(cookie),
            "bytes": len(cookie),
            "count": len(names),
            "names": names[:8],
        }
    return out


# ---------------------------------------------------------------------- #
# 写
# ---------------------------------------------------------------------- #
def put(items: dict[str, dict], source: str = "") -> dict:
    """写入一批同步结果。

    items: {KEY: {"cookie": "...", "expires": "2026-11-03T10:00:00" 或 None}}
    返回站点数量统计。
    """
    data = load()
    sites = data.get("sites")
    if not isinstance(sites, dict):
        sites = {}

    stamp = datetime.now().isoformat(timespec="seconds")
    written = 0
    for key, payload in (items or {}).items():
        key = str(key).upper()
        if isinstance(payload, str):
            payload = {"cookie": payload}
        if not isinstance(payload, dict):
            continue
        cookie = str(payload.get("cookie") or "").strip()
        if not cookie:
            continue
        sites[key] = {
            "cookie": cookie,
            "at": stamp,
            "source": str(payload.get("source") or source or ""),
            "expires": payload.get("expires") or None,
        }
        written += 1

    data["sites"] = sites
    save(data)
    return {"written": written, "updated_at": stamp}


def remove(keys) -> int:
    data = load()
    sites = data.get("sites")
    if not isinstance(sites, dict):
        return 0
    removed = 0
    for key in keys or []:
        if sites.pop(str(key).upper(), None) is not None:
            removed += 1
    data["sites"] = sites
    save(data)
    return removed


def clear() -> int:
    data = load()
    removed = len(_sites(data))
    data["sites"] = {}
    save(data)
    return removed


def purge_stale(hours: int = STALE_HOURS) -> int:
    """清掉太旧的记录（默认 48 小时以上），返回清理条数。"""
    data = load()
    sites = data.get("sites")
    if not isinstance(sites, dict):
        return 0
    removed = 0
    for key in list(sites):
        age = _age_hours(str((sites.get(key) or {}).get("at") or ""))
        if age is not None and age > hours:
            sites.pop(key, None)
            removed += 1
    if removed:
        data["sites"] = sites
        save(data)
    return removed


def expiry_hint(expires: str | None) -> str:
    """把 cookie 的过期时间翻译成"还剩多久"，给面板显示。"""
    if not expires:
        return "会话级（关浏览器就失效）"
    try:
        moment = datetime.fromisoformat(expires)
    except ValueError:
        return str(expires)
    delta = moment - datetime.now()
    if delta <= timedelta(0):
        return "已过期"
    hours = delta.total_seconds() / 3600
    if hours < 1:
        return f"{int(delta.total_seconds() // 60)} 分钟后过期"
    if hours < 48:
        return f"{int(hours)} 小时后过期"
    return f"{int(hours // 24)} 天后过期"
