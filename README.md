# checkin

多站点自动签到工具。两种用法，任选其一：

- **GitHub Actions**：不用服务器，Fork 一份、填几个 Secret，每天定时跑完给你发通知
- **NAS / Docker**：容器里常驻，带网页面板，能看每个站点的结果和历史，还能点一下手动签到

支持 16 个站点，核心只依赖 `requests`（`curl_cffi` 为可选，用来过 Cloudflare），浏览器面板用 Python 标准库实现，不装任何 Web 框架。

---

## 支持的站点

| 站点 | 凭据 | 做了什么 |
| --- | --- | --- |
| 百度网盘 | Cookie（`BDUSS`、`STOKEN`） | 会员成长值签到 + 每日答题 |
| 哔哩哔哩 | Cookie（`SESSDATA`、`bili_jct`） | 直播签到 + 漫画签到 + 大会员权益 |
| 飞牛 NAS 论坛 | Cookie（`pvRK_2132_auth`） | Discuz 每日打卡（站点偶尔 503，会自动重试 3 次） |
| 福利吧论坛 | Cookie（`S5r8_2132_auth`、`S5r8_2132_saltkey`） | Discuz `fx_checkin` 签到（打卡地址每次由页面现生成，程序自动取） |
| 什么值得买 | Cookie（`sess`） | APP 接口签到 + 奖励明细 |
| 百度贴吧 | Cookie（`BDUSS`） | 按关注列表逐吧签到 |
| V2EX | Cookie 或 `A2` | `/mission/daily` 领每日登录奖励（已领过算成功，不报错） |
| NodeSeek | Cookie（`session`） | 随机 / 固定鸡腿（Cloudflare 站点，自动换浏览器指纹） |
| 天翼云盘 189 | 手机号 + 密码，或 `SSON` | 个人空间签到 + 容量变化（登录成功后会话缓存 6 天） |
| LinuxDo | Cookie（含 `_t`） | 登录保活 + 真实统计（阅读时长 / 已读帖数 / 获赞），可选阅读上报与点赞（默认关） |
| 卡饭论坛 | Cookie（含 `r6pb_69df_auth`、`r6pb_69df_saltkey`） | 站点 GBK 编码；打卡入口是导航栏图标，提交幂等 |
| 看雪论坛 | Cookie（含 `_auth`、`_saltkey`，认后缀不认前缀） | 独立的 JSON 签到接口 `POST user-signin.htm`，读 `code`/`message`（`code=0` 成功，`-1` 已签） |
| 恩山无线论坛 | Cookie（含 `rHEX_2132_auth`、`rHEX_2132_saltkey`、`wzws_cid`） | Discuz `erling_qd` 插件签到（要现取 `formhash`）；已加瑞数防护，凭证与机房 IP 不友好，建议家宽跑 |
| 盘就是六 | 邮箱 + 密码，或 Cookie（`bbs_uid`、`bbs_token`） | Xiuno BBS，`POST my-sign.htm` 签到；支持账号密码每日自动登录，不用同步 cookie |
| 品技论坛 | Cookie（含 `XnMp_2132_auth`、`XnMp_2132_saltkey`） | Discuz `zqlj_sign` 天天打卡：页面现取 8 位 `sign` 再 GET；Cloudflare 站点，自动换指纹 |
| HDWinG | Cookie（含 `hdchina`） | NexusPHP 风格签到：首页现取 `x-csrf`，`POST plugin_sign-in.php?cmd=signin`，读 JSON 的 `state`/`signindays`/`integral`；挂 Cloudflare，自动换指纹、默认丢弃 `cf_clearance` |
| CHDBits | Cookie（含 `c_secure_uid`、`c_secure_pass`） | NexusPHP 答题签到，入口 `bakatest.php`：现取随机 `questionid`，固定点「不会」稳妥 +5 魔力，不答题、不预置答案，绝不答错扣分 |

> NodeSeek、LinuxDo、V2EX、品技论坛、HDWinG 都挂在 Cloudflare 后面，**机房 IP 或频繁换 IP 的代理容易被拦成 403**。
> 程序会用 `curl_cffi` 模仿真实浏览器的 TLS 指纹、并在被拦时自动换几种指纹重试，
> 同时把「被拦截」和「cookie 失效」分开提示，不会让你白白重配 cookie。
> HDWinG 若确认 NAS 与浏览器同出口仍被挑战，可单独配 `keep_cf=1` + `ua`；处理办法见 [FAQ](#faq)。

同时具备：

- **多账号**：同一个站点可以配无限个账号，结果分开显示
- **站点级代理**：每个站点可以走不同的代理，也可以设全局兜底
- **推送通知**：Telegram、企业微信、飞书、Server酱³、PushPlus、Bark、Gotify、ntfy，填哪个用哪个
- **网页面板**（Docker 模式）：看最近一次结果、最近 30 次历史、一键触发；还能在网页上改口令、**改定时时间**、改 cookie、改代理、检测 cookie 是否有效
- **日志脱敏**：cookie 和密码在输出里统一变成 `abcd***wxyz`
- **单站点隔离**：某个站点挂了不影响其他站点，也不会中断整轮
- **两种跑法共用一套配置**：环境变量、`config.json`、网页里填的，KEY 完全一致

---

## 快速开始

三种方式选一种就行，不要同时开两套（同一账号一天会被签两次，虽然多数站点幂等，但没必要）。

| 方式 | 需要什么 | 适合谁 |
| --- | --- | --- |
| [GitHub Actions](#方式一github-actions不用服务器) | 一个 GitHub 账号 | 没有服务器，只想每天收个通知 |
| [NAS / Docker](#方式二nas--docker带网页面板) | 能跑容器的 NAS 或小主机 | 想随时打开网页看签到状态 |
| [本机直接跑](#方式三本机直接跑) | Python 3.10+ | 调试、试跑、临时用 |

---

### 方式一：GitHub Actions（不用服务器）

#### 1. Fork 本仓库

点右上角 **Fork** → **Create fork**。你自己的那份仓库是私有的还是公开的都行，凭据不会进代码。

#### 2. 启用 Actions

Fork 出来的仓库默认不跑工作流。进 **Actions** 标签，看到提示就点 **I understand my workflows, go ahead and enable them**，左侧列表里出现 `checkin` 就算好了。

#### 3. 加 Secrets

`Settings → Secrets and variables → Actions → New repository secret`，只添加你真正拥有的站点，没有的留空不填即可：

| Secret 名 | 值 |
| --- | --- |
| `BAIDUWP_COOKIE` | 百度网盘的 Cookie（含 `BDUSS`、`STOKEN`） |
| `BILIBILI_COOKIE` | B 站 Cookie（含 `SESSDATA`、`bili_jct`） |
| `FNNASCLUB_COOKIE` | 飞牛论坛 Cookie（含 `pvRK_2132_auth`） |
| `WNFLB_COOKIE` | 福利吧论坛 Cookie（含 `S5r8_2132_auth`、`S5r8_2132_saltkey`） |
| `SMZDM_COOKIE` | 什么值得买 Cookie（`sess` 不能少） |
| `TIEBA_COOKIE` | 贴吧 Cookie（含 `BDUSS`） |
| `V2EX_COOKIE` 或 `V2EX_A2` | 二选一，`A2` 够用 |
| `NODESEEK_COOKIE` | 至少含 `session`，建议连 `pjwt` 一起 |
| `NODESEEK_METHOD` | `random`（默认）或 `fixed`，可不填 |
| `LINUXDO_COOKIE` | 含 `_t`、`_forum_session` |
| `LINUXDO_BROWSE` | 浏览主题数，默认 3，上限 10 |
| `LINUXDO_READ_REPORT` | 设 `1` 才上报阅读时长（默认关，见[阅读上报](#linuxdo-的阅读上报和点赞)） |
| `LINUXDO_LIKE` | 点赞配额，默认 0（关），上限 5 |
| `LINUXDO_KEEP_CF` / `LINUXDO_UA` | 可选：只有容器和浏览器**同出口**时才用，设 `1` 保留浏览器 `cf_clearance`，并把当时浏览器 UA 填进 `LINUXDO_UA`（三者必须配对；出口不一致别开） |
| `KAFAN_COOKIE` | 卡饭论坛 Cookie（含 `r6pb_69df_auth`、`r6pb_69df_saltkey`） |
| `KANXUE_COOKIE` | 看雪论坛 bbs.kanxue.com Cookie（整行复制，含以 `_auth`、`_saltkey` 结尾的两条） |
| `ENSHAN_COOKIE` | 恩山无线论坛 Cookie（含 `rHEX_2132_auth`、`rHEX_2132_saltkey`，以及瑞数凭证 `wzws_cid`） |
| `PAN946_EMAIL` / `PAN946_PASSWORD` | 盘就是六的登录邮箱 + 密码（推荐，每天自动登录，不会过期） |
| `PAN946_COOKIE` | 盘就是六 Cookie（含 `bbs_uid`、`bbs_token`），不想填密码时用 |
| `TEKQART_COOKIE` | 品技论坛 Cookie（含 `XnMp_2132_auth`、`XnMp_2132_saltkey`） |
| `TEKQART_KEEP_CF` / `TEKQART_UA` | 可选：出口被 Cloudflare 挑战时才用，设 `1` 保留浏览器 `cf_clearance`，并把当时的浏览器 UA 填进 `TEKQART_UA`（两者必须配对） |
| `HDWING_COOKIE` | HDWinG Cookie（含 `hdchina`；不是 `c_secure_uid` 那套） |
| `HDWING_KEEP_CF` / `HDWING_UA` | 可选：只有容器和浏览器**同出口**且被 CF 挑战时才设 `1`，并把当时浏览器 UA 填进 `HDWING_UA` |
| `CHDBITS_COOKIE` | CHDBits Cookie（含 `c_secure_uid`、`c_secure_pass`）；签到固定点「不会」 |
| `TY189_USERNAME` / `TY189_PASSWORD` | 天翼账号 + 密码 |
| 推送渠道 | 见[推送通知](#推送通知)，至少配一组，不配就只写日志 |

Cookie 怎么取见[凭据怎么填](#凭据怎么填)。

**多账号**：在变量名后面加 `_1`、`_2`，例如 `V2EX_COOKIE_1`、`V2EX_COOKIE_2`，数量不限。

**只跑部分站点**：`Settings → Secrets and variables → Actions → Variables` 标签页里新建 `ENABLED_SITES`，值写小写 KEY，逗号分隔，例如 `v2ex,nodeseek`。

#### 4. 手动跑一次

`Actions → 左侧 checkin → Run workflow`。想先只测一个站，在输入框里填 `v2ex`。

跑完看两个地方：**Job 日志**（逐站点明细）和这次运行页面的 **Summary**（一张结果表）。

#### 5. 改执行时间（可选）

默认每天北京时间 09:10。改 `.github/workflows/checkin.yml`：

```yaml
on:
  schedule:
    - cron: "10 1 * * *"      # UTC 时间，= 北京时间 09:10
```

**GitHub 的 cron 用 UTC，北京时间要减 8 小时**：

| 想在北京时间 | 写成 |
| --- | --- |
| 00:05 | `5 16 * * *` |
| 08:00 | `0 0 * * *` |
| 09:10 | `10 1 * * *` |
| 12:30 | `30 4 * * *` |

> 注意两个坑：
> ① 仓库**连续 60 天没有任何提交**，GitHub 会自动停用定时任务，进 Actions 手动跑一次即可恢复；
> ② 定时不精确，高峰期会延迟 5~30 分钟，别设在 23:59 这种卡点的时刻。

---

### 方式二：NAS / Docker（带网页面板）

镜像里同时装了 Python 和 Node（189 需要 Node）。

#### 第一步：拿镜像，三选一

**A. 用 GitHub 构建好的镜像（推荐，NAS 上不用编译）**

仓库自带 `.github/workflows/docker.yml`：往 `main` 推一次代码（或在 Actions 里手动运行 `docker`），GitHub 就会把镜像构建好推到 `ghcr.io/<你的用户名>/checkin:latest`，同时出 amd64 和 arm64。

**构建完先确认两件事，顺序别搞反：**

**① Actions 里有没有 `docker` 这个 workflow，并且是绿色的**

打开 `https://github.com/<你的用户名>/checkin/actions`，左侧列表应该有 **两个** workflow：

| workflow | 作用 |
| --- | --- |
| `checkin` | 每天跑签到 |
| `docker` | 构建镜像并推到 GHCR |

- 只看到 `checkin` → `.github/workflows/docker.yml` 没传上去（见下面的"补文件"）
- 有 `docker` 但显示红叉 → 点进去看哪一步失败。如果失败在 **Push** 那步、日志里有 `permission_denied` 或 `Resource not accessible by integration`，去 **Settings → Actions → General → Workflow permissions** 选 **Read and write permissions** 保存，再回 Actions 点 **Re-run jobs**

**② 包列表在个人主页的 Packages 标签，不在 Settings 里**

```
https://github.com/<你的用户名>?tab=packages
```

或者直接打开这个包：

```
https://github.com/users/<你的用户名>/packages/container/checkin
```

> ⚠️ **头像 → Settings → 左侧 `Packages` 是"默认包设置"（Default Package Setting）**，只用来给以后新建的包定默认策略，**那里永远看不到包列表**。这是最容易走错的一步。

包名是**全小写**的：用户名 `BenZhang` 对应 `ghcr.io/benzhang/checkin`。

**改成公开**：打开包页 → 右侧 **Package settings** → 拉到底部 **Danger Zone** → **Change visibility** → 选 Public → 按提示输入包名确认。

如果根本找不到 **Change visibility** 这一项，说明这个包已经继承了仓库的可见性（GitHub 对公开仓库默认 `Inherit access from source repository`），不用改，直接在 NAS 上 pull 就行。

**补文件**（Actions 里没有 `docker` 时）：仓库首页 → **Add file → Create new file** → 文件名框输入

```
.github/workflows/docker.yml
```

把本地 `checkin-hub/.github/workflows/docker.yml` 的内容整段粘进去提交。提交后会自动触发一次构建。

**仍然 pull 不下来**，两种兜底：

- 在 NAS 上 `docker login ghcr.io`（用户名 + 一个带 `read:packages` 的 PAT），私有包也能拉
- 不用 GHCR，改走下面的 **B**（打包成 tar 拷过去）

在 NAS 上，`docker-compose.yml` 里把 **A 组注释掉、放开 B 组**：

```yaml
services:
  checkin:
    # ---- A. 本地构建 ----
    # build: .
    # image: checkin:latest

    # ---- B. 用 GitHub 构建好的镜像 ----
    image: ghcr.io/<你的用户名>/checkin:latest
```

```bash
docker compose pull && docker compose up -d
```

⚠️ **切换时必须把两件事一起做**，少做一件就会报 `No such image`：

1. 注释掉 `build: .`（否则 compose 认为你要本地构建）
2. **不要保留 `pull_policy: build`** —— 这个字段的含义是"强制本地构建、绝不拉取"，A 组没注释干净时它会让 `up` 直接跳过 pull，然后因为本地没有该镜像而报 `Error response from daemon: No such image`

**B. 在别的机器上构建好，打包成文件拷过去（离线、跨机器）**

```bash
# 有 Docker 的电脑上
docker build -t checkin:latest .
docker save checkin:latest | gzip > checkin-image.tar.gz      # 约 300~400 MB

# 拷到 NAS 之后
gunzip -c checkin-image.tar.gz | docker load
docker compose up -d          # 已经有同名镜像，不会重新构建
```

比在 NAS 上编译省时间，也适合 NAS 不能联网的情况。以后改代码要重打包。

顺带说一句：**同一台机器上重建其实不慢**。Docker 会复用层缓存，慢的只有第一次装 `python3` 那一步；
之后改了代码再 `docker compose up -d --build` 通常只要几秒到二十几秒。所以除非换机器或清过缓存，
不必为了"快"专门打包镜像。

**C. 直接在 NAS 上构建**

```bash
git clone https://github.com/<你的用户名>/checkin.git
cd checkin
cp .env.example .env
vi .env                          # 填站点凭据、PANEL_PASSWORD、推送渠道
docker compose up -d --build
```

首次大约 2~5 分钟，时间基本花在用 apt 装 `python3`（Debian 源慢的时候会到 1 分钟以上）。

> 构建时日志里可能出现 `pull access denied for checkin`，然后紧接着开始编译 —— 那是 compose 先试着去 Docker Hub 找同名镜像、失败后才本地构建，**这种情况不影响结果**，忽略即可。
> 但如果它出现在最后、`up` 直接失败、没有进入构建，那说明 `build: .` 被注释掉了而 `image: checkin:latest` 还留着，见[常见问题](#faq)。

#### 第二步：第一次打开面板（口令在哪）

```bash
docker compose up -d                  # 或 docker compose up -d --build
docker compose logs checkin | grep -A3 面板口令
```

会看到类似这样一段：

```
==========================================================
  面板首次启动，已生成随机口令（只显示这一次）：
      Xk3pQ9wZr2M
  想固定下来就设置环境变量 PANEL_PASSWORD=你的密码 后重启，
  或者登录后在「设置」页里直接改。
==========================================================
```

这就是登录口令，**只打印一次**。然后浏览器打开 `http://NAS的IP:8181`，粘贴进去就能进。

三种情况的处理：

| 情况 | 怎么做 |
| --- | --- |
| 想自己定口令 | `.env` 里写 `PANEL_PASSWORD=你的密码`，`docker compose up -d` 重启 |
| 错过了那条日志 | 同上，设 `PANEL_PASSWORD` 重启会直接覆盖；或删掉 `data/panel_auth.json` 再启动，会重新生成并打印 |
| 登录后想改 | 面板右上角「设置」→ 面板口令，改完立即生效，重启也不会丢 |

> 密码忘了又不想动 `.env`：删 `data/panel_auth.json`，`docker compose restart`，日志里会出现新口令。

#### 开关（都在 `docker-compose.yml` 的 `environment` 里）

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `RUN_AT` | `09:10` | 每天几点跑（容器时区），可写多个：`09:10,21:30` |
| `RUN_ON_START` | `false` | 启动后先跑一次 |
| `PANEL_ENABLED` | `true` | 是否起网页面板 |
| `PANEL_ALLOW_RUN` | `true` | 是否允许网页上点"立即签到" |
| `PANEL_ALLOW_EDIT` | `true` | 是否允许网页上改口令 / cookie / 代理 / 定时 |
| `PANEL_PASSWORD` | 空 | 面板口令，建议写在 `.env` 里 |
| `PANEL_COOKIE_SECURE` | `false` | 套了 HTTPS 反代后设为 `true` |

**改时间不用重启容器**：面板右上角「设置」→「定时运行」，勾选启用、填 `09:10, 21:30` 这种格式保存，**15 秒内生效**。

时间表来源的优先级是 **面板设置 > `RUN_AT` > 默认 `09:10`**：只要在网页上保存过一次，`RUN_AT` 就不再影响它（否则改完一重启又被打回原值）。设置页会显示当前时间表来自哪里、下一次什么时候跑。

> 想省电只在工作日跑？本项目没有做「按星期」，直接把时间点设成 `09:10`，周末在网页上点一下「停用」即可，不用改配置。

**完全不想用容器内置定时**（比如 NAS 自带的任务计划更可靠）：把 `RUN_AT` 留空，容器只跑一次就退出，由外部调度：

```bash
docker compose run --rm -e RUN_AT= checkin
```

注意这条和工作日停用是两回事：`RUN_AT=` 是"单次模式"，面板里配的时间表也不会生效；面板里点「停用」是"常驻但不定时"，容器还在、面板还能用。

**数据都在 `./data`**：

| 文件 | 内容 |
| --- | --- |
| `status.json` | 最近一次每个站点的结果 |
| `runs.json` | 最近 30 次历史 |
| `last-run.log` | 最近一次运行的完整日志 |
| `panel_auth.json` | 面板口令的 PBKDF2 派生值 + 会话密钥 |
| `settings.json` | **在网页「设置」里保存的账号、cookie、代理、定时时间**（权限 600） |
| `schedule_state.json` | 今天已经跑过哪几个时间点，防止容器重启后重复跑 |

备份这个目录就是完整快照，删掉等于清空历史、账号和口令。

**升级**：用 A 方案就 `docker compose pull && docker compose up -d`；用 C 方案就 `git pull && docker compose up -d --build`。`./data` 不动，配置和历史都还在。

---

### 方式三：本机直接跑

```bash
pip install -r requirements.txt
cd runtime189 && npm ci && cd ..     # 只有 189 需要；Windows 下别用 npm --prefix
cp .env.example .env                 # 填凭据
python main.py --list                # 看站点清单和要配的变量
python main.py --no-notify           # 空跑，只看日志不推送
python main.py                       # 正式跑 + 推送
python -m panel.server               # 起面板，默认 http://127.0.0.1:8080
```

没装 Node 时 189 会被自动跳过并提示，其余站点照常执行。

---

## 凭据怎么填

四种填法，任选其一（优先级：**浏览器同步 > 网页「设置」> 环境变量 > `config.json`**，
但你在网页里手填过 cookie 的站点会自动停用浏览器同步，相当于"手填即接管"）：

| 填哪 | 适合 |
| --- | --- |
| `.env` 或 GitHub Secrets | Actions 部署；不想让凭据落在容器磁盘 |
| `config.json` | 账号多、想一处集中管理 |
| 网页「设置」（仅 Docker） | 不想 SSH 改文件，想随时换 cookie；见[网页面板](#网页面板) |
| 浏览器自动同步（仅 Docker） | cookie 换得勤（如 LinuxDo）、不想每次开 F12；见[下一节](#不想手动复制浏览器自动同步) |

下面先讲怎么拿到 cookie，再分别说这几种写法。

### Cookie 通用取法

1. 浏览器登录目标站点（**建议用无痕窗口或专门的浏览器**，避免和日常使用混在一起）
2. 按 `F12` → **Network（网络）** → 刷新页面 → 点任意一个请求 → 右侧 **Request Headers** 里的 `Cookie` —— 把整行值复制下来
3. 粘贴成 `key=value; key2=value2` 的形式
4. 有些站点（B 站、什么值得买）必须整段复制，少一个关键字段就会失败

> 为什么推荐从「网络 → 请求标头」复制，而不是「Application → Cookies」或控制台 `document.cookie`？
> 因为 Discourse（LinuxDo）的 `_t`、NodeSeek 的 `session` 这类登录令牌都是 **HttpOnly**，JS 读不到；
> 从请求头复制能保证一个不漏。

也可以用插件（如 Cookie-Editor）一键导出，格式选 `Header String` 或 `Netscape` 里的 header 形式。

Cookie 相当于账号密码，**别发给任何人、别贴到 issue 里**。失效是这类工具的通病，日志会明确写"Cookie 已失效"，重新复制一次即可。

### 不想手动复制：浏览器自动同步

上面那套 F12 复制，对"一周要换一两次"的 cookie 来说太磨人。
如果你的签到跑在 NAS 上、平时上网用的是电脑上的浏览器，可以直接把浏览器里
**现成的登录态**推过去 —— 在**你自己的电脑上**（不是 NAS 上）跑：

```bash
# 第一次会问面板口令，之后用 Windows DPAPI 记住（只有这台机器的这个账户能解）
python tools/sync_cookies.py --nas http://192.168.1.10:8181 --remember
```

它做三件事：找到 Firefox 的 `cookies.sqlite`（复制副本再读，浏览器开着也不影响）→
按域名把 cookie 归到各个站点 → POST 给面板，存进 `data/cookies.json`。
之后签到自动用这份，**不用重启容器**。

| 场景 | 命令 |
| --- | --- |
| 只看会推送什么，不发送 | `--dry-run` |
| 只更新某几个站 | `--sites kafan,linuxdo` |
| 推送后顺便验一次登录态 | `--check` |
| 看看本机有哪些 Firefox profile | `--list` |
| Edge / Chrome 用户 | 装 Cookie-Editor 扩展 → 导出 JSON → `--from-json cookies.json` |
| 便携版 / 装在别的盘 | `--profile "D:\Program Files (x86)\RunningCheeseFirefox\Profiles"`（**指定一次就会记住**） |
| 不想开命令行 | 双击 `tools\sync.cmd`（NAS 地址改文件开头那行） |

面板「设置」页的 **浏览器 Cookie 同步** 卡片会列出每个站点上次同步的时间，
超过 48 小时标黄提醒你重新同步。手工在面板里填了新 cookie 的站点会自动停用同步。

**每天自动同步（LinuxDo 这类每天轮换会话的站点强烈建议）**：第一次用有控制台的 python
跑一次带 `--remember` 的命令让 Windows DPAPI 记住面板口令（此后不用再输），
再挂一条 Windows 计划任务，设成签到前 20 分钟（默认签到 09:10 → 同步 08:50）。
PowerShell 下建任务，`/TR` 的值要用**单引号整体包住**（里面的双引号原样保留）：

```powershell
$tr = '"C:\...\python\envs\default\Scripts\pythonw.exe" "C:\path\to\checkin-hub\tools\sync_cookies.py" --nas http://<NAS地址>:8181 --sites linuxdo'
schtasks /Create /SC DAILY /ST 08:50 /TN "LinuxDoCookieSync" /TR $tr /F
schtasks /Query /TN "LinuxDoCookieSync"
```

> 注意两点：① 直接执行带引号的 exe 路径要用调用运算符 `&` 开头（PowerShell 里 `\"` 不转义）；
> ② 计划任务要勾「只在用户登录时运行」——DPAPI 口令只有你的用户配置能解开。
> 面板端口是 **8181**（脚本顶部注释里的 8080 是旧值）。

细节、以及为什么不建议为了一个站点上 Playwright，
见 [docs/cookie-sync.md](docs/cookie-sync.md)。

### 手工填写：环境变量 / config.json

**A. 环境变量**（推荐，也是 Actions 唯一的方式）

变量名 = 站点 KEY + 字段名，`.env.example` 里有全量清单。一个填满的 `.env` 长这样：

```bash
# 单账号
BAIDUWP_COOKIE='BAIDUID=xxx; BDUSS=yyy; STOKEN=zzz'
BILIBILI_COOKIE='SESSDATA=xxx; bili_jct=yyy'
FNNASCLUB_COOKIE='pvRK_2132_auth=xxx'
WNFLB_COOKIE='S5r8_2132_auth=xxx; S5r8_2132_saltkey=yyy; S5r8_2132_sid=zzz'
KAFAN_COOKIE='r6pb_69df_auth=xxx; r6pb_69df_saltkey=yyy'
SMZDM_COOKIE='sess=xxx; __ckguid=yyy'
TIEBA_COOKIE='BDUSS=xxx; STOKEN=yyy'
V2EX_COOKIE='A2=xxx; V2EX_LANG=zhcn'
NODESEEK_COOKIE='session=xxx; pjwt=yyy'
NODESEEK_METHOD=fixed
LINUXDO_COOKIE='_t=xxx; _forum_session=yyy'
TY189_USERNAME=13800000000
TY189_PASSWORD='你的密码'
PAN946_EMAIL='you@example.com'
PAN946_PASSWORD='你的密码'
```

> **cookie 一律用单引号包住，不要用双引号。**
> `docker compose` 读 `.env` 时，双引号里的内容会被解释转义、还会把 `$VAR` 当变量替换。
> cookie 里只要出现一个 `"`（比如 GA 的 `_ga` 值是一段 JSON）或一个 `$`，就会报
> `unexpected character "\"" in variable name`，或者值被悄悄改短。单引号内一律原样保留。
> 只有值本身含单引号时才反过来用双引号，并把内部的 `"` 写成 `\"`、`$` 写成 `\$`。
>
> 顺带一提：`_ga`、`_ga_XXXX`、`_gid`、`__cfuvid`、`_cfuvid` 这几个是统计用的，签到完全不需要，
> 删掉能让 cookie 短很多，也少一类解析事故。

多个账号、备注、单个账号走代理，后缀统一用 `_2`、`_3`：

```bash
V2EX_COOKIE_2="A2=xxx"
V2EX_NAME_2=小号
V2EX_PROXY_2=http://192.168.1.2:7890

TY189_USERNAME_2=13900000000
TY189_PASSWORD_2=你的密码
TY189_NAME_2=备用号
```

规则：

- 不带后缀 = 第一个账号；`_1` 和"不带后缀"是同一个账号，别混着写
- `_NAME` 是备注，会显示在通知和面板上；不写的话天翼账号显示 `138***0000`，其他站点不显示
- `_PROXY` 只影响这一个账号，见[代理](#代理)
- 值里含空格、`;`、`#`、`$` 时用**引号整段包住**（双引号单引号都行，解析时会去掉外层引号）；纯字母数字可以不加
- 注释单独占一行，**不要写在值的后面**：`V2EX_COOKIE=A2=xxx # 主号` 里的 `# 主号` 会被当成 cookie 的一部分

在 **GitHub Secrets** 里反过来：只填值，**不要写 `BAIDUWP_COOKIE=` 前缀，也不要加引号**，整段 cookie 直接粘进去。仓库的 `Settings → Secrets → New repository secret` 里，Name 填 `BAIDUWP_COOKIE`，Secret 填 `BAIDUID=xxx; BDUSS=yyy; STOKEN=zzz`。

> ⚠️ 只填 `BAIDUID` 不算登录。百度网盘必须带 `BDUSS`（部分接口还要 `STOKEN`），否则会报"签到返回无法解析，Cookie 可能已失效"。其他站点同理，看[支持的站点](#支持的站点)表里"凭据"那一列括号中的字段名，一个都不能少。

**B. `config.json`**（适合账号多、想一次批量管理）

```bash
cp config.example.json config.json
```

```json
{
  "V2EX": [{ "cookie": "A2=xxx", "name": "主号" }],
  "TY189": [{ "username": "13800000000", "password": "xxx", "name": "小号" }],
  "NODESEEK": [{ "cookie": "session=xxx", "method": "fixed" }]
}
```

- KEY 与 [dailycheckin-plus](https://github.com/BeacherZ/dailycheckin-plus) 一致，从那边迁过来可以只改格式
- 一个站点写数组就是多账号，`name` 只是显示用的备注
- 数组里每一项都能加 `"proxy": "http://192.168.1.2:7890"`
- 环境变量优先于 `config.json`；两者都配了，用环境变量的
- `config.json` 已被 `.gitignore` 忽略，Docker 部署时在 `docker-compose.yml` 里取消那行注释即可挂载进容器

#### 两种写法怎么互换

下表「环境变量」一列的值统一用单引号包住（原因见上一节）。

| `config.json` | 环境变量 |
| --- | --- |
| `"V2EX": [{ "cookie": "A2=xxx", "name": "主号" }]` | `V2EX_COOKIE='A2=xxx'` + `V2EX_NAME=主号` |
| 同一站点数组里的第二项 | 所有字段加 `_2`：`V2EX_COOKIE_2`、`V2EX_NAME_2` |
| `"TY189": [{ "username": "...", "password": "..." }]` | `TY189_USERNAME=...` + `TY189_PASSWORD=...` |
| `"NODESEEK": [{ "cookie": "...", "method": "fixed" }]` | `NODESEEK_COOKIE=...` + `NODESEEK_METHOD=fixed` |
| `"proxy": "http://192.168.1.2:7890"` | `V2EX_PROXY=http://192.168.1.2:7890` |
| `"name": "主号"` | `V2EX_NAME=主号` |

举一组完全等价的例子。B（`config.json`）：

```json
{
  "V2EX": [{ "cookie": "A2=xxx", "name": "主号" }],
  "TY189": [{ "username": "13800000000", "password": "xxx", "name": "小号" }],
  "NODESEEK": [{ "cookie": "session=xxx", "method": "fixed" }]
}
```

A（`.env` 或 Secrets）：

```bash
V2EX_COOKIE='A2=xxx'
V2EX_NAME=主号

TY189_USERNAME=13800000000
TY189_PASSWORD='xxx'
TY189_NAME=小号

NODESEEK_COOKIE='session=xxx'
NODESEEK_METHOD=fixed
```

> 记住一个对应关系就行：**json 里的 KEY 变大写当前缀，字段名变大写接在后面**，多账号在后缀后加序号。

---

## 代理

三层，就近生效：

```bash
# 1. 站点级：只影响这一个站点
V2EX_PROXY=http://192.168.1.2:7890
NODESEEK_PROXY=socks5h://192.168.1.2:7891

# 2. 全局兜底：账号没单独配时用它
GLOBAL_PROXY=http://192.168.1.2:7890
```

```json
// 3. config.json 里按账号配（优先级最高）
"V2EX": [{ "cookie": "...", "proxy": "http://192.168.1.2:7890" }]
```

支持 `http://`、`https://`、`socks5://`、`socks5h://`（socks 需要额外装 `requests[socks]`）。

**189 是例外**：它走 `cloud189-sdk` 登录，代理设置对它不生效。它是国内站点，直连即可；配了代理会在结果里提示一句，不会假装成功。

典型场景：机器在国内，V2EX / NodeSeek / LinuxDo 时好时坏 → 给这三个站点配代理，其余直连。

---

## 推送通知

填了哪个走哪个，全不填就只打印日志。

| 渠道 | 变量 |
| --- | --- |
| Telegram | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`（先给 bot 发一条消息，否则拿不到 chat id） |
| 企业微信群机器人 | `WECOM_WEBHOOK` |
| 飞书群机器人 | `FEISHU_WEBHOOK` |
| Server酱³ | `SC3_PUSH_KEY` |
| PushPlus | `PUSHPLUS_TOKEN` |
| Bark | `BARK_URL`（`https://api.day.app/你的key`） |
| Gotify | `GOTIFY_URL` + `GOTIFY_TOKEN` |
| ntfy | `NTFY_TOPIC`（自建服务再改 `NTFY_URL`） |

> 通知内容带账号昵称和余额，别推到公开群；PushPlus、Server酱这类第三方服务等于把这些信息交给对方，介意的话用 Telegram 或自建 ntfy。

---

## 网页面板

只在 Docker 模式下有意义。左边是**状态页**，右边是**设置页**。

### 状态页（`/`）

每个账号一张卡，绿 / 红状态条，下面列明细；顶部是"成功 / 总数、上次耗时、最近更新、**下次运行**、需要处理"，下面是历史表格。每 30 秒自动刷新，任务在跑时顶部有提示条，右上角可以点"立即签到"。

想先看长什么样：浏览器打开 [`docs/preview.html`](docs/preview.html)，静态假数据，不用起服务。

### 设置页（`/settings`）

以前改个 cookie 要 SSH 进去编辑 `.env` 再重启容器，现在都能在网页上做：

| 功能 | 说明 |
| --- | --- |
| **改面板口令** | 输当前口令 + 新口令，立即生效；重启后仍然有效（除非你改了 `.env` 里的 `PANEL_PASSWORD`，那样以 `.env` 为准） |
| **改定时时间** | 「定时运行」卡片：勾选启用、填 `09:10, 21:30`（逗号分隔，不限个数），保存后 15 秒内生效，**不用重启容器**；也能一键停用，只保留手动「立即签到」 |
| **改 cookie / 账号密码** | 每个站点一张卡，字段和 `.env` 里的变量一一对应；密文字段回显成 `A2=a***5678`，输入框留空＝不修改，安全性上浏览器永远拿不到明文 |
| **多加/删除账号** | 点「添加账号」，备注、凭据、单账号代理各填一份；删除后点保存才生效 |
| **改代理** | 全局代理 + 每个站点单独代理，就近生效；账号级代理在账号里填 |
| **检查 cookie 是否有效** | 点「检测」，只发只读请求，不会顺手签到。结果分三种：✅ 有效（带昵称）/ ❌ 已失效 / ⚠️ 无法确认（网络不通或接口变了，不会误报失效） |

**能一键检测的站点**：百度网盘、哔哩哔哩、百度贴吧、V2EX、LinuxDo、HDWinG、CHDBits。

其余四个（什么值得买、飞牛论坛、NodeSeek、189）没有稳定可靠的只读接口，按钮是灰的，显示"该站点暂不支持在线检测" —— 与其返回一个假结论，不如直说。这几个站点点一次「立即签到」就能从结果判断凭据好坏。

**保存后谁的配置生效**：面板里保存过的站点，优先级高于 `.env` 和 `config.json`。卡片右上角会标出来源：

| 徽章 | 含义 |
| --- | --- |
| 面板配置 | 网页里保存过，`.env` 里的同名配置不再生效 |
| 环境变量 | 来自 `.env` / GitHub Secrets |
| config.json | 来自 `config.json` 文件 |
| 未配置 | 还没填 |

想把某个站点交回 `.env` 管：把该站点的账号全删掉再保存，就回落到 `.env` 了。

面板写的东西存在 `./data/settings.json`（权限 600，明文，因为要能把值填回请求里）。所以这个目录跟你 `.env` 一样敏感，别共享给别人。

### 安全默认

（细节见 [SECURITY.md](SECURITY.md)）

- 必须登录才能看到任何数据，未登录访问页面直接跳登录页
- 口令只存 PBKDF2 派生值，不存明文；改口令会轮换签名密钥，所有旧会话立即失效
- 会话是 HMAC 签名票据，不是把口令塞进 cookie
- 登录失败限速 6 次 / 5 分钟
- 所有写操作要求同源（校验 `Origin`），跨站伪造的 POST 直接 403
- 页面不加载任何外部资源，CSP `default-src 'self'`，禁止被 iframe 嵌套
- 不记录访问日志，避免 URL 和参数进容器日志
- 不想让人从网页改配置：`PANEL_ALLOW_EDIT=false`，设置页会变成只读

> 只在局域网用就不要往公网映射。要公网访问，前面必须套一层 HTTPS 反代（Caddy / Nginx / 群晖反代），并把 `PANEL_COOKIE_SECURE` 设为 `true`。不要裸奔。

---

## 隐私与安全

**基本承诺：cookie / 密码不进日志、不进 git、不进镜像。**

| 数据 | 去哪了 |
| --- | --- |
| 站点凭据 | 运行内存；`.env` / GitHub Secrets；如果在网页「设置」里填过，则存在 `data/settings.json`（权限 600，明文） |
| 运行日志 | 凭据统一替换成 `abcd***wxyz` |
| `data/status.json` | 只存展示用的文字：站点名、备注、结果、耗时 |
| 网页面板 | 浏览器只会收到打码后的值（`A2=a***5678`），拿不到明文 cookie |
| GitHub Actions 日志 | 只有签到结果文字；公开仓库的日志任何人都能看，介意的话跑完在运行页面右上角 `...` → **Delete workflow run** |

- Actions 只申请 `contents: read` 权限，不上传 artifact
- 依赖版本用 `package-lock.json` 锁定，配了 Dependabot 每周检查
- `.gitignore` 已忽略 `.env`、`config.json`、`data/`；`.dockerignore` 保证凭据不会被打进镜像
- 用面板改过 cookie 的话，`data/settings.json` 就是一份明文凭据，**它和 `.env` 一样要当机密文件对待**，别开共享、别提交

完整的数据流向表、凭据泄漏处置步骤见 **[SECURITY.md](SECURITY.md)**。发现安全问题请用仓库 Security 标签页的 **Report a vulnerability** 私下报告，不要在 issue 里贴 cookie。

---

## FAQ

**Cookie 又失效了？**
这类工具的通病，日志会写"Cookie 已失效（被重定向到登录页）"，重新复制一次即可。NodeSeek 建议连 `pjwt` 一起复制，能显示用户名。

**189 报"Can not get session."？**
这句话不是 189 说的，是 SDK 的兜底报错：它把「缓存 / 刷新 / SSO / 账号密码」四种登录全试了一遍，全失败才抛这一句，每次失败的真实原因被它记日志、没往外抛。所以先看日志里的 `SDK 日志：` 尾巴，再按概率排查：

1. **设备校验**（最常见）：去 cloud.189.cn 网页版 → 账号安全，关掉「登录保护 / 设备锁」，或者先用手机 App 登录一次，把当前设备设成常用设备
2. **图形验证码**：浏览器手动登录一次，隔 10 分钟再跑；当天失败次数太多就先停一天
3. **密码被 .env 截断**：密码里有 `#`、`$`、空格时要用引号整段包住
4. **出口 IP 变了**：NAS / 机房 IP 会要求二次验证，换回常用网络

登录成功一次之后，会话会缓存到 `data/token189/`，有效期 6 天 —— 之后不再反复登录，触发风控的概率低很多。如果账号密码这条路过不去，可以只填 `TY189_SSON`（浏览器登录后 F12 → Application → Cookies → `SSON` 的值）走 SSO 通道。

**贴吧很慢？**
关注列表要分页拉，每吧间隔 1~2 秒防风控，几十个吧跑 2~3 分钟正常，工作流的 40 分钟超时够用。

**面板打不开？**
看 `docker compose logs checkin` 里有没有 `[panel] 监听 http://...`；确认 NAS 防火墙和端口映射放通 8181；`./data` 必须挂载，否则重启状态就没了。

**品技论坛（tekqart.com）打卡为什么判得这么严？**

三条实测结论，都是为了让"看起来成功"不变成"其实没打上"：

1. **游客态也渲染「点击打卡」按钮**。实测游客 GET `&sign=xxx` 只是原样返回同一页面，不报错也不打卡。所以判登录只认页面脚本里的 `discuz_uid`（游客是 `0`）和退出链接，不认按钮、也不认"有没有报错"。
2. **`sign` 是每次渲染现生成的 8 位 hex**，必须先拉签到页现取再 GET，不能把地址存下来。提交是幂等的：打过之后按钮变成「今日已打卡」，程序会直接跳过提交，不会重复请求。
3. **站点挂在 Cloudflare 后面**。默认丢掉浏览器里的 `cf_clearance`（绑定签发时的 IP + UA），用 `curl_cffi` 换指纹重试；家宽出口一般能直连。实在被挑战才考虑 `keep_cf=1` + `ua` 配对，或给这个站单独配代理。

另外这个签到页主体是一张 30 人的打卡榜单，满页都是用户名链接和「今日已打卡」字样。所以取用户名只认导航栏的 `vwmy`、取个人动态只认「我的打卡动态」区块 —— 否则会把榜单里第一个人和全站累计数字当成你自己的成绩。

**看不到首次启动的口令 / 日志太长翻不到？**
`docker compose logs checkin | grep -A3 面板口令`。只打印一次，错过了就设 `PANEL_PASSWORD` 重启，或者删 `data/panel_auth.json` 再启动。

**忘了面板口令？**
改 `.env` 里的 `PANEL_PASSWORD`，然后 `docker compose up -d`。旧口令立即失效。不想动 `.env` 也可以删 `data/panel_auth.json` 重启，日志里会给出新口令。

**在设置页改了 cookie，什么时候生效？**
保存即生效，下一次「立即签到」或定时任务就用新的。如果卡片上显示"环境变量"，说明你还没保存成功，或者保存后该站点被面板接管了 —— 看徽章文案判断。

**`up` 报 `pull access denied for checkin`，或者 `denied: requested access to the resource is denied`？**
先看是哪种情况：

- **后面紧接着在编译（`[+] Building ...`）** → compose 先试着去 Docker Hub 找同名镜像、失败后才本地构建。属于正常探测，忽略即可。
- **报完就结束，容器没起来** → 说明 `build: .` 被注释掉了，但 `image: checkin:latest` 还留着。这个 `image` 是本地构建打的标签（没有仓库前缀），compose 只能理解成"去 Docker Hub 拉一个叫 checkin 的镜像"，必然被拒。

`build` 和 `image: checkin:latest` 是**一组**，必须同时存在或同时注释。要用 Actions 构建好的镜像，应该整组换成：

```yaml
    # build: .
    # image: checkin:latest
    image: ghcr.io/<你的用户名>/checkin:latest
```

改完先 `docker compose config | grep image` 确认最终用的是哪个镜像名，再 `docker compose pull && docker compose up -d`。

如果换成 `ghcr.io/...` 之后报的是 `unauthorized` 或 `manifest unknown`，那是另一个问题：包还是私有的，或者 Actions 还没成功构建过。去 `https://github.com/<你的用户名>?tab=packages` 看包在不在、是不是 Public。

**换了预构建镜像，`up` 报 `No such image: ghcr.io/xxx/checkin:latest`？**
镜像没拉下来，`up` 就直接去创建容器了。按顺序查：

1. `docker-compose.yml` 里是否还留着 `pull_policy: build` —— 这个字段表示"只构建、不拉取"，必须删掉（本项目当前版本已不再使用它）
2. `build: .` 是否已注释掉
3. 手动拉一次看真实报错：`docker pull ghcr.io/<你的用户名>/checkin:latest`。报 `denied` 说明包是私有的，回 GitHub 包设置改成 Public，或者 `docker login ghcr.io`
4. 拉成功后再 `docker compose up -d`

**`up` 报 `failed to read .env: line N: unexpected character "\"" in variable name`？**
`.env` 里第 N 行的值触发了 Docker 的变量替换。`docker compose` 读 `.env` 时会对非单引号的值做 `$VAR` 替换，而 GA 的 `_ga` 类 cookie 值恰好长这样：`GS2.1.s1775...$o17$g0$t1775...$h1980058543` —— 一堆 `$`。解析器在 `$` 后面撞上 `"`，就把 `"` 当成变量名的非法字符报出来。改法：

```bash
# 1. 找出所有含双引号 / 美元符号的行
grep -nE '^[A-Za-z0-9_]+=.*["$]' .env

# 2. 把这些行的外层双引号换成单引号（单引号内原样保留，不用转义）
LINUXDO_COOKIE='_t=xxx; _forum_session=yyy'

# 3. 验证能解析
docker compose config -q && echo OK
```

实在不想改：把那行留空，`docker compose up -d` 起来后在面板「设置」里填 —— 面板存进 `data/settings.json`，不经过 `.env` 解析。

**换成预构建镜像后怎么更新？**
`docker compose pull && docker compose up -d`。`./data` 不要删，配置和历史都在里面。

**NodeSeek / LinuxDo 报 403？**

先在提示里分清是哪一种，这两种的处理方式完全相反：

**一、`Just a moment...` / 提示里说"请求没到站点"** —— 这是 Cloudflare 的挑战页，请求在边缘节点就被挡了。**但注意**：如果换了几种指纹都失败、最后提示"没到站点"，也往往是 cookie 会话过期被站点拒绝后被误判成挑战 —— LinuxDo 尤其常见，见下面 LinuxDo 那条。下面三条仍然成立：

1. **根本原因是请求指纹**。`requests` 的 TLS 握手（JA3）和 HTTP/2 指纹太"像脚本"，Cloudflare 一眼就能认出来。本项目用 `curl_cffi` 复刻 Safari / Chrome 的指纹，被拦时还会自动换几种指纹重试。Docker 镜像和 Actions 都已预装；自己搭环境就 `pip install curl_cffi`（不装也能跑，只是这些站点更容易 403）
2. **出口 IP 决定一切**。机房 IP、云服务器、部分机场节点会被直接挑战；家宽 / NAS 直连成功率明显更高。可以给单个站点配代理，走和浏览器同一个出口
3. **不要抄 `cf_clearance`**。它绑定「签发时的 IP + User-Agent」，你从电脑浏览器复制、拿到 NAS 上发出去必然对不上，反而更像"拿着别人票据的请求"。程序默认会把它连同 `__cf_bm`、`_cfuvid` 一起丢掉。确实要保留就配 `keep_cf=true`，并把 `ua` 写成当初那个浏览器的 UA，三者必须一致

**二、站点回话了但拒绝登录（401 / 403 / 404，提示说"cookie 不被承认"）** —— 三类里只有一类是 cookie 的问题：

- **NodeSeek**：cookie 里必须有 `session`。它和 `pjwt` 都是 HttpOnly，`document.cookie` 拿不到，要从 F12 → 网络 → 请求标头 → `Cookie` 整行复制
- **LinuxDo 报 404 / "换了几种指纹都不行"，而 cookie 里确实有 `_t`**：**先查 cookie 新鲜度，别急着换 IP / UA / 指纹。** Discourse 的会话 cookie（`linux_do_credit_session_id`、`_t`）会**每天轮换**：浏览器每次访问自动续期，所以你"不用重登、不用过 CF"毫无感觉；但脚本用的是粘贴时的**静态快照**，隔天就成了旧会话 → 站点按未登录回 404，被程序判成"全指纹被拦"。按这个顺序排查：
  1. **第一优先：重新同步一次当天的 cookie。** 在浏览器里正常打开一次 LinuxDo，然后跑一次 [`sync_cookies.py`](#不想手动复制浏览器自动同步)（`--sites linuxdo`），或在面板重贴整行 Cookie。**判断依据**：同一出口、同一 UA、同一指纹，重贴最新 cookie 立刻成功 —— 这就是 cookie 新鲜度问题，与 CF / IP / 指纹无关。治本是配每天自动同步（见[浏览器自动同步](#不想手动复制浏览器自动同步)和 [docs/cookie-sync.md](docs/cookie-sync.md)），让 NAS 永远用昨天的会话，不用手动重贴。
  2. **再看出口**：若重新同步后仍失败，NAS 走代理 / 机场节点时给这个站点单独配一条**和浏览器同一个出口（同一节点、同一公网 IP）**的代理。机场节点一切换出口 IP，`cf_clearance` 就会对不上。
  3. **最后才试 `keep_cf`**：确认容器和浏览器同出口后，可把 `keep_cf=1` 打开、并把当时那个浏览器的 UA 填进 `ua`。出口不一致时**不要开**，会更像伪造请求；而且**会话 cookie 已经过期时，`cf_clearance` 保留得再对也过不了登录校验** —— 它救不了新鲜度问题。
  4. **`_t` 真的失效**：改密码 / 手动退出所有设备 / 换设备才会让它失效，重新登录一次再整行复制。

  > 别用 `tools/diagnose_proxy.py` 的**匿名探测**段（不带 `--check-login`）判断成败 —— 那段故意不带任何 cookie、用默认指纹裸探，被 CF 挑战是必然的，任何 IP 都会这样，它只是看接口 CF 特征的基线。带登录态探测也要和真实签到请求头一致才有参考价值；最终**以实际签到结果为准**。
- **LinuxDo cookie 里根本没有 `_t`**：这是 HttpOnly，控制台 `document.cookie` 拿不到，必须从 F12 → 网络 → 点任意请求 → 请求标头 → `Cookie` 整行复制。**这是"电脑上明明登录着、程序却说失效"最常见的原因**
- 改过密码、在别处点过"退出所有设备"，`_t` 都会立即失效，重新登录一次就好

**卡饭论坛的签到入口在哪？为什么找不到"签到"两个字？**
卡饭用的是 `dsu_amupper`（打卡机）插件，它把打卡按钮做成了**图片**（`dk.png`），所以整页搜不到"签到"这两个中文字 —— 早期版本靠中文关键词判断状态，结果全落空。

真实结构是导航栏里一个 `<a id="pper_a">`，链接形如
`plugin.php?id=dsu_amupper&ppersubmit=true&formhash=xxx`（**注意没有 `:pper`**，带那个会报"模块文件不存在"）。程序从首页原样取这个链接提交，提交是幂等的：今天签过就返回"您已签到完毕，今日已无需再次签到"。

状态标记是 `pper_b`（"已完成"图标）。签过卡之后服务端直接不渲染它，所以"首页有没有 `pper_b`"也能反推状态，但程序最终以提交后的响应为准，比猜按钮可靠。

另外卡饭整站是 **GBK 编码**，程序里所有解析都显式按 GBK 解码，不用你管，但自己抓包看响应时容易看到乱码，别以为是程序坏了。

**恩山无线论坛报"首页返回的内容不像论坛页面（var arg1=...）"、HTTP 521 / 520，或者提示"请求含有非法字符"？**

三种完全不同的原因：

- **`首页返回的内容不像论坛页面（var arg1='…'）`**：站点加了**瑞数（WZWS）动态防护**，返回的是 JS 挑战页而不是论坛内容（HTTP 200，所以旧版会误判成"站点改版"）。瑞数要浏览器执行混淆 JS 算一次性凭证，requests / curl_cffi 都算不出来。程序现在会明确报"被瑞数拦截"，请照提示：浏览器打开论坛首页**等页面真正显示** → 立刻 `tools\sync.cmd --sites enshan` 同步含最新 `wzws_cid` 的整段 Cookie → 尽快点签到。`wzws_cid` 和出口 IP 绑定、几十分钟就过期，云端 Actions 的机房 IP 更容易被挑战，**家宽 NAS 上跑通常能带过**。
- **521 / 520 / 522**：恩山挂在阿里云 ESA 后面，**对机房 IP 很不友好**。GitHub Actions 的出口 IP 基本都会被拦，家里 NAS 的宽带 IP 反而正常。所以这站建议只在本机/NAS 上跑，Actions 上失败是预期行为，不是你配错了。
- **"您当前的访问请求当中含有非法字符"**：这是 Discuz 的表单串校验失败（`request_tainting`），不是站点故障。恩山的签到接口必须带**当前会话的 `formhash`**，随便编一个就会吃这个 503。程序会先从首页现取 `formhash` 再提交；如果还是报这个，说明 cookie 里的登录票据已经过期、服务端换了会话，重新复制一次 Cookie 即可。

恩山那个签到是 `erling_qd`（二灵签到）插件，接口返回 JSON（`success` / `message` / `continuous_days`），所以日志里能直接看到连续签到天数。

**为什么我在电脑上能登录，NAS 上就不行？**
两种原因，先分清是哪种：

1. **一直不行** —— 多半是出口 IP 和 TLS 指纹跟浏览器不一样。Cloudflare 校验"这三样是不是同一个客户端"，换机器 = 换客户端；要么让 NAS 走和浏览器同一个代理出口，要么指望指纹 + IP 别太脏。
2. **昨天行、今天不行，浏览器却无感** —— 这是 **cookie 新鲜度**，不是 IP/指纹。Discourse（LinuxDo）会话每天轮换，浏览器自动续期，脚本却还在用昨天的快照。重新同步当天 cookie 即可，治本是每天自动同步（见[浏览器自动同步](#不想手动复制浏览器自动同步)）。别在这条路上反复换节点、改 UA、重登 —— 那是白费功夫。

**V2EX 显示"今日已领取"是失败吗？**
不是，那是成功。V2EX 的签到就是 `/mission/daily` 页上的「领取铜币」，当天领过之后页面只剩一句「每日登录奖励已领取」。旧版本会把这种状态当成失败，现在算成功。

**LinuxDo 为什么没有"签到成功"？**
linux.do 是 Discourse 论坛，本身没有签到功能。社区脚本做的都是登录保活 + 浏览主题，本项目同样只做这两件事：校验登录态、随机读几个主题，然后把**真实统计**打出来。

### LinuxDo 的阅读上报和点赞

这两个动作默认关闭，要显式打开：

| 变量 / 字段 | 默认 | 作用 |
|---|---|---|
| `LINUXDO_BROWSE` / `browse` | 3（上限 10） | 随机读几个主题 |
| `LINUXDO_READ_REPORT` / `read_report` | 0（关） | 设 `1` 时把阅读耗时上报给 `/topics/timings` |
| `LINUXDO_LIKE` / `like` | 0（关） | 点赞配额，上限 5，带 1.5~3 秒随机间隔，命中 429 立即停 |

打开后能推进 `time_read` / `posts_read_count`，也就是 TL3 考核里"阅读"那一项。但有两个必须知道的限制：

1. **只按真实耗时上报**。上报的总时长就是这次 HTTP 请求实际花掉的时间，按楼层均分，不做任何放大；单次不到 0.4 秒的主题直接跳过。所以它涨得慢 —— 无头请求本来就"没读多久"，这是诚实的代价。真要攒阅读时长，还是得在浏览器里真看。
2. **会推进该主题的已读位置**。timings 顺带把 `last_read_post_number` 往前推，所以这些主题以后你在浏览器里打开会显示"已读"、不再高亮未读。介意的话就别开这个开关。
3. **技术上可以刷，本程序不提供**。Discourse 服务端只有一条上限：`PostTiming::MAX_READ_TIME_PER_BATCH = 60_000`，即单批每楼最多计 60 秒，**没有任何"人不可能读这么快"的校验**。也就是说循环发几次、每次报满 60 秒，几分钟就能刷出几小时阅读时长。这属于伪造活跃记录，不是签到，所以本模块刻意不开放自定义时长。

统计口径说明：`阅读时长` / `已读帖数` / `活跃天数` / `点赞/获赞` 全部读自 `/u/<用户名>/summary.json` 的 `user_summary`（注意 `/u/<用户名>.json` 里那个 `user_stat` 在 linux.do 上是 `null`），和 linux.do 个人主页显示的一致。TL3 的具体阈值由站点自己定（还会随社区调整），本项目不写死数字 —— 要看进度去 [connect.linux.do](https://connect.linux.do/)。

如果这几行没出现，说明 `/u/<用户名>.json` 被拦了或返回了非 JSON，不影响签到结论，只是少了展示。


**Actions 跑成功了但没收到通知？**
先确认配的是哪一组变量、两个变量是否都填了（Telegram 需要 token 和 chat id 同时存在）；再点开日志看末尾有没有推送报错。

---

## 致谢

签到协议与思路参考了这些开源项目，向原作者致谢：

- [Sitoi/dailycheckin](https://github.com/Sitoi/dailycheckin) — MIT
- [BeacherZ/dailycheckin-plus](https://github.com/BeacherZ/dailycheckin-plus) — MIT
- [Chankin026/linuxdo-v2ex-checkin](https://github.com/Chankin026/linuxdo-v2ex-checkin)
- [xiaowanjiagit/linuxdo](https://github.com/xiaowanjiagit/linuxdo) — MIT，油猴脚本；`/topics/timings` 阅读上报的请求体格式与 `discourse-reactions` 点赞接口取自该项目
- [wes-lin/Cloud189Checkin](https://github.com/wes-lin/Cloud189Checkin) — ISC，运行时依赖 `cloud189-sdk`
- [donma033x/nodeseek-checkin](https://github.com/donma033x/nodeseek-checkin)、[luck7x/nodeseek-hybrid-signin](https://github.com/luck7x/nodeseek-hybrid-signin) — 用 `curl_cffi` 换指纹过 Cloudflare 的思路来自这两个项目

想加站点或改代码，见 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 免责

仅用于个人账号的自动化，请勿批量养号、多线程刷站。使用自动化脚本存在账号被风控的风险，请自行评估。凭据只存在你自己的 Secrets 或 NAS 上，本项目不上传、不收集任何数据。

[MIT License](LICENSE) © 2026 Ben
