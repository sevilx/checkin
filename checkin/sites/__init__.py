"""站点注册表：新增站点时在这里加一行，并写一个 sites/xxx.py。"""

from __future__ import annotations

from .baidupan import BaiduPan
from .bilibili import Bilibili
from .chdbits import CHDBits
from .cloud189 import Cloud189
from .fnnas import FnNasClub
from .hdwing import HDWinG
from .kafan import Kafan
from .kanxue import Kanxue
from .linuxdo import LinuxDo
from .nodeseek import NodeSeek
from .pan946 import Pan946
from .right import EnShan
from .smzdm import Smzdm
from .tekqart import Tekqart
from .tieba import Tieba
from .v2ex import V2ex
from .wnflb import WnflbForum

SITES = [
    BaiduPan,
    Bilibili,
    FnNasClub,
    Smzdm,
    Tieba,
    V2ex,
    NodeSeek,
    Cloud189,
    LinuxDo,
    WnflbForum,
    Kafan,
    Kanxue,
    EnShan,
    Pan946,
    Tekqart,
    HDWinG,
    CHDBits,
]

BY_KEY = {site.key.lower(): site for site in SITES}
