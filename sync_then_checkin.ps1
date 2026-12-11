<#
.SYNOPSIS
  开机/登录后：先把 Firefox 最新 cookie 同步到 NAS 面板，再触发面板立即签到一次。

.DESCRIPTION
  手工运行（必须用 pwsh 7，不能用 Windows PowerShell 5.1）：
    pwsh -NoProfile -ExecutionPolicy Bypass -File "C:\Users\xiaofeiren-PC\Desktop\qiandao\checkin-hub\sync_then_checkin.ps1"
  开机自启（pwsh 用绝对路径：计划任务的 PATH 未必含 PS7 安装目录；
  /TR 整串外层用双引号，路径内的双引号写成 \`"）：
    schtasks /Create /TN "CheckinHub-Login" /RL HIGHEST /SC ONLOGON /F `
      /TR "\`"C:\Program Files\PowerShell\7\pwsh.exe\`" -NoProfile -ExecutionPolicy Bypass -File \`"C:\Users\xiaofeiren-PC\Desktop\qiandao\checkin-hub\sync_then_checkin.ps1\`""

  安全约束（最重要）：
    只有 cookie 同步成功（同步进程退出码 = 0）才触发签到；
    同步失败立即 throw 中止，绝不调用 /api/run，避免拿隔夜 cookie 白跑一次签到。

  退出码（便于机读测试）：0 = 已触发 / 已有任务在跑 / 正常结束；
    2 = /api/run 返回 401（会话失效）或 403（面板禁用 / 非同源），即未触发签到；
    其它非 0 = 同步、解密、登录或网络环节失败（throw）。

  为什么不用固定点定时：
    LinuxDo 的 cookie 会过期，开机时间不固定时固定点定时任务容易拿隔夜 cookie 去签到。
    本脚本在每次开机/登录先刷新 cookie 再签到，从根上绕开这个问题。

  已知坑与实现选择：
    1) pythonw.exe 是 GUI 子系统程序，`& $pyw ...` 不会等待、也不会把退出码写进
       $LASTEXITCODE（实测同步成功时它是空串，原来的 `if ($LASTEXITCODE -ne 0)` 恒为真，
       把成功误判成失败）。这里改用 Start-Process -Wait -PassThru 读 Process.ExitCode，
       那是操作系统层面的真实退出码，GUI 程序同样可靠；-WindowStyle Hidden 开机不闪窗口。
    2) 不要用 $pwd 做变量名：它是 PowerShell 自动变量（当前工作目录），会污染语义。
       面板口令一律用 $panelPwd，且从不回显。
    3) $nas 末尾带 '/'，统一 TrimEnd('/') 后再拼 URL，避免 //login 双斜杠。
    4) /login 成功返回 302 + Set-Cookie；Invoke-WebRequest 默认跟随重定向，
       Set-Cookie 在跟随之前已写入 SessionVariable，重定向后 checkin_sid 仍在；
       脚本再显式校验该 cookie 是否存在，不存在即判登录失败。
    5) /api/run 用 PS 7 的 -SkipHttpErrorCheck 直接拿响应体，避免 4xx 抛异常；
       409 表示"已有任务在跑"，属正常提示，不当作脚本失败。
    6) 触发成功只代表"任务已开始"（异步 subprocess，最长 1800 秒），不等于签到成功；
       脚本末尾会 GET /api/status 展示最近两条记录，最终结果请到面板确认。
#>

$ErrorActionPreference = 'Stop'

# -SkipHttpErrorCheck 是 PS 7 专属参数，5.1 会在参数绑定阶段失败；提前清晰报错。
if ($PSVersionTable.PSVersion.Major -lt 7) {
    throw "本脚本需要 PowerShell 7+（pwsh）：-SkipHttpErrorCheck 在 Windows PowerShell 5.1 不可用。请用 pwsh 运行，或按头部注释配置计划任务（见文件头）。"
}

# ---------------- 配置（只含 NAS 地址；不含任何口令 / cookie） ----------------
$nas        = 'http://192.168.99.130:8181/'   # 用户已填，原值保留
$nasBase    = $nas.TrimEnd('/')                # 规范化，避免 "$nas/login" -> //login
$repo       = 'C:\Users\xiaofeiren-PC\Desktop\qiandao\checkin-hub'
$pyw        = 'C:\Users\xiaofeiren-PC\AppData\Local\Python\bin\pythonw.exe'
$syncScript = Join-Path $repo 'tools\sync_cookies.py'
$secretPath = Join-Path $env:LOCALAPPDATA 'checkin-sync\panel_secret.bin'

function Write-Step { param([string]$Text) Write-Host ("`n=== {0} ===" -f $Text) -ForegroundColor Cyan }
function Write-Ok   { param([string]$Text) Write-Host ("  [OK] {0}" -f $Text) -ForegroundColor Green }
function Write-Hint { param([string]$Text) Write-Host ("  [=>] {0}" -f $Text) -ForegroundColor Yellow }

Write-Host ("开机签到流程开始  {0}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Write-Host ("面板地址: {0}" -f $nasBase)

# ---------------- 步骤 1/4：同步 cookie（失败即中止，绝不触发签到） ----------------
Write-Step '1/4  同步 Firefox cookie 到 NAS 面板'
if (-not (Test-Path -LiteralPath $pyw -PathType Leaf)) {
    throw "找不到 pythonw.exe：$pyw（不要用 WindowsApps 下的 0 字节占位 stub）"
}
if (-not (Test-Path -LiteralPath $syncScript -PathType Leaf)) {
    throw "找不到同步脚本：$syncScript"
}
Write-Hint ("同步脚本: {0}" -f $syncScript)
Write-Hint '同步前会驱动 Firefox 打开 linux.do 续期约 10 秒，请稍候...'

# ArgumentList 会被 Start-Process 用空格拼接；路径参数显式加引号以兼容空格路径。
$syncArgs = @(
    ('"{0}"' -f $syncScript),
    '--nas', ('"{0}"' -f $nasBase),
    '--sites', 'linuxdo',
    '--remember'
)
$syncProc = Start-Process -FilePath $pyw -ArgumentList $syncArgs -Wait -PassThru -WindowStyle Hidden
if ($null -eq $syncProc.ExitCode) {
    throw '无法读取 cookie 同步进程的退出码，已中止：不触发签到。'
}
$syncExit = [int]$syncProc.ExitCode
if ($syncExit -ne 0) {
    throw ("cookie 同步失败（退出码 {0}），已中止：不触发签到。请检查 Firefox 登录态与 NAS 可达性。" -f $syncExit)
}
Write-Ok ("cookie 同步成功（退出码 {0}），面板已拿到最新登录态。" -f $syncExit)

# ---------------- 步骤 2/4：DPAPI 解密面板口令 ----------------
Write-Step '2/4  解密本地保存的面板口令（DPAPI / CurrentUser）'
if (-not (Test-Path -LiteralPath $secretPath -PathType Leaf)) {
    throw "找不到已保存的面板口令：$secretPath。请先手工运行一次 sync_cookies.py --remember。"
}
Add-Type -AssemblyName System.Security
$blob = [IO.File]::ReadAllBytes($secretPath)
# 注意：不能用 $pwd，它是 PowerShell 自动变量（当前工作目录）。
$panelPwd = [Text.Encoding]::UTF8.GetString(
    [Security.Cryptography.ProtectedData]::Unprotect(
        $blob, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser))
if ([string]::IsNullOrEmpty($panelPwd)) {
    throw '面板口令解密为空，已中止。'
}
Write-Ok ("口令解密成功（长度 {0}，内容不回显）。" -f $panelPwd.Length)

# ---------------- 步骤 3/4：登录面板，拿会话 cookie ----------------
Write-Step '3/4  登录面板并获取 checkin_sid 会话'
$sess = $null
try {
    # 表单方式提交 password（server.py 用 parse_qs 解析 form body）。
    # /login 成功返回 302 + Location:/ + Set-Cookie；Invoke-WebRequest 默认跟随重定向，
    # Set-Cookie 在跟随之前已写入 $sess，重定向后 checkin_sid 仍在。
    $loginResp = Invoke-WebRequest -Uri "$nasBase/login" -Method Post `
        -Body @{ password = $panelPwd } -SessionVariable sess -UseBasicParsing
    Write-Ok ("POST /login 完成，HTTP {0}（已自动跟随 302）。" -f [int]$loginResp.StatusCode)
} catch {
    throw ("登录面板失败：{0}。若提示 429，说明失败次数过多，请 5 分钟后再试。" -f $_.Exception.Message)
}
$checkinCookie = $null
if ($null -ne $sess -and $null -ne $sess.Cookies) {
    $checkinCookie = $sess.Cookies.GetCookies([uri]$nasBase) |
        Where-Object { $_.Name -eq 'checkin_sid' } | Select-Object -First 1
}
if ($null -eq $checkinCookie) {
    throw '登录失败：会话中没有 checkin_sid，请确认面板口令未变（必要时重跑 --remember）。'
}
Write-Ok '已取得 checkin_sid 会话 cookie（值不回显），有效期约 7 天。'

# ---------------- 步骤 4/4：触发面板立即签到 ----------------
Write-Step '4/4  触发面板立即签到（POST /api/run）'
try {
    # -SkipHttpErrorCheck 是 PS 7 参数：4xx 也返回响应对象，便于按状态码分支处理。
    $runResp = Invoke-WebRequest -Uri "$nasBase/api/run" -Method Post `
        -WebSession $sess -Body '{}' -ContentType 'application/json' `
        -UseBasicParsing -SkipHttpErrorCheck
} catch {
    throw ("触发签到请求失败：{0}" -f $_.Exception.Message)
}
$httpCode = [int]$runResp.StatusCode
$runJson = $null
try { $runJson = $runResp.Content | ConvertFrom-Json } catch { $runJson = $null }
$okValue = if ($null -ne $runJson -and $runJson.PSObject.Properties['ok']) { $runJson.ok } else { $null }
$msgValue = if ($null -ne $runJson -and $runJson.PSObject.Properties['message']) {
    [string]$runJson.message
} elseif ($null -ne $runJson -and $runJson.PSObject.Properties['error']) {
    [string]$runJson.error
} else {
    [string]$runResp.Content
}
Write-Host ("  响应: HTTP {0}  ok={1}" -f $httpCode, $okValue)
Write-Host ("  面板消息: {0}" -f $msgValue)

switch ($httpCode) {
    200 {
        Write-Ok '签到任务已提交给面板（异步执行中，并非签到成功的确认）。'
    }
    401 {
        Write-Hint '会话失效（401）：请确认面板口令未变，重跑 sync_cookies.py --remember 后再试。'
        exit 2
    }
    403 {
        Write-Hint '请求被拒绝（403）：可能是面板未开启立即签到（PANEL_ALLOW_RUN=false），或请求带了非同源 Origin。请在面板设置里检查。'
        exit 2
    }
    409 {
        Write-Hint '已有签到任务在运行（409）：本次不重复触发，这不是错误。稍后刷新面板看结果即可。'
    }
    default {
        Write-Hint ("面板返回未预期状态码 {0}，请查看面板日志。" -f $httpCode)
    }
}

# ---------------- 附：拉取最近签到记录（只读，失败不影响主流程） ----------------
Write-Step '附  最近签到记录（GET /api/status）'
try {
    $statusResp = Invoke-WebRequest -Uri "$nasBase/api/status" -Method Get `
        -WebSession $sess -UseBasicParsing -SkipHttpErrorCheck
    $statusJson = $statusResp.Content | ConvertFrom-Json
    $runs = @($statusJson.runs)
    if ($runs.Count -eq 0) {
        Write-Hint '面板暂无历史签到记录（任务可能刚提交、尚未完成）。'
    } else {
        foreach ($run in ($runs | Select-Object -First 2)) {
            $failedList = @($run.failed | Where-Object { -not [string]::IsNullOrEmpty($_) })
            $failedText = if ($failedList.Count -gt 0) { $failedList -join ', ' } else { '无' }
            Write-Host ("  - {0} | 成功 {1}/{2} | 耗时 {3}s | 失败: {4}" -f `
                $run.at, $run.ok, $run.total, $run.elapsed, $failedText)
        }
    }
    Write-Hint ("当前是否有任务在跑: {0}" -f [bool]$statusJson.running)
} catch {
    Write-Hint ("读取 /api/status 失败（不影响触发结果）：{0}" -f $_.Exception.Message)
}

Write-Host ''
Write-Ok '流程结束。再次提醒：已触发 ≠ 签到成功；签到异步执行，最终结果请到 NAS 面板确认。'
