#requires -Version 5.1
# NOTE: 本文件必须保存为 **UTF-8 with BOM**（已带）。
#   PS 5.1 在无 BOM 时按系统 ANSI 代码页（中文机器上是 GBK）解码脚本文件，
#   UTF-8 编码的中文会变成乱码（实测：`中文测试` 被读成 `涓枃娴嬭瘯`）。
<#
.SYNOPSIS
    Register the InvestBox daily market-data sync task in Windows Task Scheduler.

.DESCRIPTION
    Creates ONE task with FOUR daily triggers (16:00 / 17:00 / 18:00 / 19:00).
    Every trigger runs the very same wrapper:

        powershell.exe -NoProfile -ExecutionPolicy Bypass -File tasks\sync-data.ps1

    `sync-data.ps1` calls `python -m app.sync.cli sync` under the project
    virtualenv and writes its own log; this script does NOT re-implement any
    sync logic and does NOT duplicate the wrapper.

    Why four times a day: Tushare publishes the day's data in batches, and the
    sync CLI is idempotent + cheap when there is nothing new (it makes zero
    `daily` requests once the local window is complete). Running it four times
    means we do not have to guess when the data becomes available.

    The task never assumes "today is a trading day": whether anything gets
    written is decided entirely by the existing sync / daily-fallback logic
    (weekends and holidays simply return 0 rows and are skipped).

    Idempotent: re-running this script overwrites the same task (`-Force`),
    it never creates a second one.

.PARAMETER TaskName
    Task name inside the `\InvestBox\` folder. Default `DailySync`.

.PARAMETER Times
    Daily trigger times (24h `HH:mm`). Default 16:00, 17:00, 18:00, 19:00.

.PARAMETER LogonType
    `S4U` (default) runs whether or not the user is logged on but usually
    requires an elevated shell to register. `Interactive` always registers,
    but only runs while the user is logged on.

.EXAMPLE
    # normal install
    powershell -NoProfile -ExecutionPolicy Bypass -File tasks\register-scheduled-task.ps1

.EXAMPLE
    # elevated, to get "run whether or not I am logged on"
    Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','D:\...\tasks\register-scheduled-task.ps1'
#>
[CmdletBinding()]
param(
    [string]$TaskName = 'DailySync',
    [string]$Folder = 'InvestBox',
    [string[]]$Times = @('16:00', '17:00', '18:00', '19:00'),
    [ValidateSet('S4U', 'Interactive')]
    [string]$LogonType = 'S4U',
    [int]$ExecutionTimeLimitMinutes = 30
)

$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------- layout

if ($PSScriptRoot) {
    $repoRoot = Split-Path -Parent $PSScriptRoot
}
else {
    $repoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
}
$wrapper = Join-Path $repoRoot 'tasks/sync-data.ps1'
if (-not (Test-Path -LiteralPath $wrapper -PathType Leaf)) {
    throw "wrapper not found: $wrapper"
}

$powershellExe = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
if (-not (Test-Path -LiteralPath $powershellExe -PathType Leaf)) {
    throw "powershell.exe not found: $powershellExe"
}

$fullName = "\$Folder\$TaskName"
$userId = "$env:USERDOMAIN\$env:USERNAME"

Write-Output "repo root     : $repoRoot"
Write-Output "wrapper       : $wrapper"
Write-Output "task          : $fullName"
Write-Output "user          : $userId"
Write-Output "logon type    : $LogonType"
Write-Output "trigger times : $($Times -join ', ')"
Write-Output ""

# ---------------------------------------------------------------- duplicate check

$existing = @(Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object {
        "$($_.TaskName) $($_.TaskPath)" -match 'investbox|invest.?box|tushare|sync-data'
    })
$ours = @($existing | Where-Object { "$($_.TaskPath)$($_.TaskName)" -eq $fullName })
$others = @($existing | Where-Object { "$($_.TaskPath)$($_.TaskName)" -ne $fullName })

Write-Output ("existing task with the same name: {0} (re-install overwrites in place, never a second one)" -f $ours.Count)
if ($others.Count -gt 0) {
    Write-Warning "other possibly-related tasks found - review manually (this script will not touch them):"
    $others | ForEach-Object { Write-Warning ("  [{0}] {1}" -f $_.TaskPath, $_.TaskName) }
}

# ---------------------------------------------------------------- task definition

$triggers = @()
foreach ($t in $Times) {
    $triggers += New-ScheduledTaskTrigger -Daily -At $t
}

$action = New-ScheduledTaskAction `
    -Execute $powershellExe `
    -Argument ('-NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $wrapper) `
    -WorkingDirectory $repoRoot

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes $ExecutionTimeLimitMinutes)

# ---------------------------------------------------------------- register

#: 注册一个「跑在什么登录状态下」的候选顺序。
#:
#: `S4U`（不要求登录桌面）**通常需要管理员**：非管理员会被无提示地拒绝
#: （实测 `Register-ScheduledTask` 报「拒绝访问」，而且**不抛终止错误** ——
#: 只看它有没有抛异常会得到「注册成功」的假象）。所以这里逐个尝试，
#: 并且**每试一次都回读确认任务真的存在**，只认落盘的结果。
$attempts = @(@($LogonType) + @('S4U', 'Interactive') | Select-Object -Unique)
$registered = $null
$lastError = $null

function Get-SyncTask {
    param([string]$Name, [string]$Path)
    return Get-ScheduledTask -TaskName $Name -TaskPath $Path -ErrorAction SilentlyContinue
}

foreach ($kind in $attempts) {
    try {
        $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType $kind -RunLevel Limited
        # NOTE: the description goes into New-ScheduledTask, NOT into
        # Register-ScheduledTask -- passing -Description together with
        # -InputObject there fails parameter-set resolution
        # ("cannot resolve parameter set using the specified named parameters").
        $definition = New-ScheduledTask `
            -Action $action `
            -Trigger $triggers `
            -Settings $settings `
            -Principal $principal `
            -Description 'InvestBox daily A-share market data sync: calls tasks\sync-data.ps1 (idempotent; zero daily requests when nothing is new).'

        Register-ScheduledTask -TaskName $TaskName -TaskPath "\$Folder\" `
            -InputObject $definition -Force -ErrorAction Stop | Out-Null

        $persisted = Get-SyncTask -Name $TaskName -Path "\$Folder\"
        if (-not $persisted) {
            $lastError = "Register-ScheduledTask 未报错，但任务没有真的落到 Task Scheduler（LogonType=$kind）"
            Write-Warning $lastError
            continue
        }
        $registered = $persisted
        break
    }
    catch {
        $lastError = $_.Exception.Message
        Write-Warning ("register failed with LogonType={0}: {1}" -f $kind, $lastError)
    }
}

if (-not $registered) {
    throw ("registration failed (tried {0}). last error: {1}" -f ($attempts -join ' / '), $lastError)
}

$actualLogon = $registered.Principal.LogonType
Write-Output ""
Write-Output ("registered: {0} (LogonType={1})" -f $fullName, $actualLogon)
if ([string]$actualLogon -ne 'S4U') {
    Write-Warning ("实际 LogonType={0} —— 任务只在**当前用户已登录**时运行（锁屏也算登录）。" -f $actualLogon)
    Write-Warning "要让它在『完全没登录』时也能跑，请用**管理员**身份重新执行本脚本："
    Write-Warning ("  Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','{0}'" -f $PSCommandPath)
}

# ---------------------------------------------------------------- read back

$check = Get-SyncTask -Name $TaskName -Path "\$Folder\"
$info = Get-ScheduledTaskInfo -TaskName $TaskName -TaskPath "\$Folder\" -ErrorAction SilentlyContinue

Write-Output ""
Write-Output '--- read back (definition) ---'
Write-Output ("State        : {0}" -f $check.State)
Write-Output ("Principal    : {0}  RunLevel={1}  LogonType={2}" -f `
        $check.Principal.UserId, $check.Principal.RunLevel, $check.Principal.LogonType)
foreach ($a in $check.Actions) {
    Write-Output ("Action       : {0} {1}" -f $a.Execute, $a.Arguments)
    Write-Output ("WorkingDir   : {0}" -f $a.WorkingDirectory)
}
$i = 0
foreach ($t in $check.Triggers) {
    $i++
    Write-Output ("Trigger[{0}]    : {1}  Enabled={2}" -f $i, $t.StartBoundary, $t.Enabled)
}
Write-Output ("StartWhenAvailable : {0}" -f $check.Settings.StartWhenAvailable)
Write-Output ("MultipleInstances  : {0}" -f $check.Settings.MultipleInstances)
Write-Output ("ExecutionTimeLimit : {0}" -f $check.Settings.ExecutionTimeLimit)
Write-Output ("NextRunTime  : {0}" -f $info.NextRunTime)
Write-Output ("LastRunTime  : {0}" -f $info.LastRunTime)
Write-Output ("LastResult   : {0}  (267011 = SCHED_S_TASK_HAS_NOT_RUN，尚未运行过属正常)" -f $info.LastTaskResult)
