"""面板可编辑的配置：`data/settings.json`。

优先级（同一站点）：**面板设置 > 环境变量 > config.json**。
面板里保存过一次，该站点就完全由面板接管，`.env` 里的同名配置不再生效 —— 这是为了让
"在网页上改 cookie" 真的能立刻生效，代价是两处都写时容易困惑，所以面板上会标出配置来源。

文件里是明文凭据（面板要能把值填回请求里），因此权限固定 0600，
且只存在于挂载出去的 `./data`，不会进 git、不会进镜像。
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from . import store

FILENAME = "settings.json"
VERSION = 1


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
# 读取
# ---------------------------------------------------------------------- #
def site_accounts(key: str) -> list[dict]:
    """面板里保存的账号列表；没配过返回空列表。"""
    sites = load().get("sites") or {}
    raw = sites.get(str(key).upper())
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict) and item]


def global_proxy() -> str:
    proxy = load().get("proxy")
    if not isinstance(proxy, dict):
        return ""
    return str(proxy.get("global") or "").strip()


def site_proxy(key: str) -> str:
    proxy = load().get("proxy")
    if not isinstance(proxy, dict):
        return ""
    sites = proxy.get("sites")
    if not isinstance(sites, dict):
        return ""
    return str(sites.get(str(key).upper()) or "").strip()


# ---------------------------------------------------------------------- #
# 写入（由面板调用）
# ---------------------------------------------------------------------- #
def set_site(key: str, accounts: list[dict]) -> None:
    data = load()
    sites = data.get("sites")
    if not isinstance(sites, dict):
        sites = {}
    if accounts:
        sites[str(key).upper()] = accounts
    else:
        sites.pop(str(key).upper(), None)
    data["sites"] = sites
    save(data)


def set_proxies(global_proxy_value: str | None = None, sites: dict | None = None) -> None:
    data = load()
    proxy = data.get("proxy")
    if not isinstance(proxy, dict):
        proxy = {}
    if global_proxy_value is not None:
        proxy["global"] = str(global_proxy_value).strip()
    if sites is not None:
        current = proxy.get("sites")
        if not isinstance(current, dict):
            current = {}
        for key, value in sites.items():
            value = str(value or "").strip()
            if value:
                current[str(key).upper()] = value
            else:
                current.pop(str(key).upper(), None)
        proxy["sites"] = current
    data["proxy"] = proxy
    save(data)


# ---------------------------------------------------------------------- #
# 定时运行的站点排除集合
# ---------------------------------------------------------------------- #
# 读取方只有两个：checkin/scheduler.py（决定定时那轮跳过谁）和
# panel/server.py 的 schedule_payload()（把当前开关状态回显给设置页）。
# 面板「立即签到」和开机脚本走 panel/server.py:trigger_run()，完全不读这个键。
# 独立放在顶层，不放 schedule 段里，避免 schedule.save() 覆盖时间表时把它一起抹掉。
AUTO_RUN_EXCLUDE_KEY = "auto_run_exclude"


def auto_run_excluded() -> list[str]:
    """读「不参与定时运行」的小写站点 key；默认空列表 = 全部参与。

    读取时做容错：即使 settings.json 被手工改坏（不是列表、含空值/重复项），
    也不能让调度器在定时那一刻崩掉。
    """
    raw = load().get(AUTO_RUN_EXCLUDE_KEY)
    if not isinstance(raw, (list, tuple, set)):
        return []
    keys: list[str] = []
    for item in raw:
        key = str(item).strip().lower()
        if key and key not in keys:
            keys.append(key)
    return sorted(keys)


def set_auto_run_excluded(keys) -> None:
    """保存排除集合；传空集合会删掉这个键，让默认配置形态保持原样。

    站点 key 的合法性由面板用 BY_KEY 校验；这里只负责规范化，便于脚本与测试直接写入。
    """
    cleaned = sorted({str(key).strip().lower() for key in (keys or []) if str(key).strip()})
    data = load()
    if cleaned:
        data[AUTO_RUN_EXCLUDE_KEY] = cleaned
    else:
        data.pop(AUTO_RUN_EXCLUDE_KEY, None)
    save(data)


# ---------------------------------------------------------------------- #
# 站点级「彻底停用」集合
# ---------------------------------------------------------------------- #
# 与 auto_run_exclude 完全独立，不要混用：
#   auto_run_exclude 只让站点跳过定时，手动「立即签到」和开机脚本照跑；
#   disabled_sites 是硬开关，在 main.py 无条件生效，三条签到路径都不跑。
# 同样放在 settings.json 顶层，避免被 schedule.save() 覆盖。
DISABLED_SITES_KEY = "disabled_sites"


def disabled_sites() -> list[str]:
    """读「彻底停用」的小写站点 key；默认空列表 = 全部站点照常跑。

    读取容错与 auto_run_excluded() 一致：settings.json 被手工改坏时，
    也不能让 main.py 在筛选站点那一刻崩掉。
    """
    raw = load().get(DISABLED_SITES_KEY)
    if not isinstance(raw, (list, tuple, set)):
        return []
    keys: list[str] = []
    for item in raw:
        # 非字符串（例如手工改出的 null）不能变成 "none" 这种假站点 key。
        if not isinstance(item, str):
            continue
        key = item.strip().lower()
        if key and key not in keys:
            keys.append(key)
    return sorted(keys)


def set_disabled_sites(keys) -> None:
    """保存停用集合；传空集合会删掉这个键，让默认配置形态保持原样。

    站点 key 的合法性由面板用 BY_KEY 校验；这里只负责规范化，便于脚本与测试直接写入。
    """
    cleaned = sorted({key.strip().lower() for key in (keys or []) if isinstance(key, str) and key.strip()})
    data = load()
    if cleaned:
        data[DISABLED_SITES_KEY] = cleaned
    else:
        data.pop(DISABLED_SITES_KEY, None)
    save(data)
