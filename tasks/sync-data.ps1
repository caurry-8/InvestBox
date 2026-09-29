#requires -Version 5.1
# NOTE: 本文件必须保存为 **UTF-8 with BOM**（已带）。
#   PS 5.1 在无 BOM 时按系统 ANSI 代码页（中文机器上是 GBK）解码脚本文件，
#   UTF-8 编码的中文会变成乱码（实测：`中文测试` 被读成 `涓枃娴嬭瘯`）。
#   纯 ASCII 的脚本不受影响，但加中文注释/文案之前先确认 BOM 还在。
<#
.SYNOPSIS
    InvestBox - daily market data sync entry point (Task Scheduler friendly).

.DESCRIPTION
    A thin wrapper around the project's OWN sync CLI:

        python -m app.sync.cli <Command> [--type <Type>]

    It deliberately does NOT re-implement any sync, rate-limit or database
    logic. Everything (incremental window, idempotent upsert, trade_cal
    handling, daily fallback, status bookkeeping) stays in
    services/analysis/app/sync.

    What this wrapper is responsible for:

      * use the project virtualenv interpreter
        (services/analysis/.venv/Scripts/python.exe), never a global python;
      * run from services/analysis so pydantic picks up .env
        (STOCK_PROVIDER / SQLITE_PATH / TUSHARE_TOKEN ...);
      * append a timestamped log under tasks/logs (git-ignored via *.log);
      * exit with the CLI's own exit code so Task Scheduler can react.

    Exit codes (passed through from the CLI):
      0  ok
      1  environment problem (missing venv interpreter, missing CLI)
      2  the sync itself reported a failure
      3  `status` says the database is not ready
      4  `verify` found consistency issues

.PARAMETER Command
    CLI subcommand. Default `sync` (incremental).

.PARAMETER Type
    Optional single sync type, maps to `sync --type=<Type>`.

.PARAMETER DbPath
    Optional explicit SQLite path, maps to `--db-path <DbPath>`.
    Leave empty to use the normal resolution
    (SQLITE_PATH from .env, else the default database path).

.PARAMETER LogDirectory
    Where to write logs. Default: <repo>/tasks/logs

.EXAMPLE
    # manual, one-off incremental sync
    pwsh -File tasks\sync-data.ps1

.EXAMPLE
    # what Task Scheduler should run (program + arguments)
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "D:\...\InvestBox\tasks\sync-data.ps1"

.NOTES
    Registering the Windows Task Scheduler task is intentionally a separate,
    manual step - this script only prepares the call. See README.md
    ("Windows Task Scheduler").
#>
[CmdletBinding()]
param(
    [ValidateSet('sync', 'bootstrap', 'status', 'verify')]
    [string]$Command = 'sync',

    [ValidateSet('universe', 'daily_quote', 'daily_basic', 'financial', 'valuation', 'technical')]
    [string]$Type,

    [string]$DbPath,

    [string]$LogDirectory
)

$ErrorActionPreference = 'Stop'

# ------------------------------------------------------------------ layout

# $PSScriptRoot = <repo>/tasks  ->  repo root is its parent
$repoRoot = Split-Path -Parent $PSScriptRoot
$analysisDir = Join-Path $repoRoot 'services/analysis'
$venvPython = Join-Path $analysisDir '.venv/Scripts/python.exe'

if (-not (Test-Path -LiteralPath $analysisDir -PathType Container)) {
    Write-Error "analysis service directory not found: $analysisDir"
    exit 1
}
if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    Write-Error ("project virtualenv interpreter not found: $venvPython  " +
        "(create it with: cd services/analysis; python -m venv .venv; .venv\Scripts\pip install -e .)")
    exit 1
}

# The CLI reads its .env relative to the current directory, so it MUST run
# from services/analysis. Otherwise pydantic silently falls back to defaults
# (wrong provider / wrong SQLITE_PATH) and the sync would target another file.
$cliArgs = @('-m', 'app.sync.cli', $Command)
if ($Type) { $cliArgs += @('--type', $Type) }
if ($DbPath) { $cliArgs += @('--db-path', $DbPath) }
# ------------------------------------------------------------------ logging

if (-not $LogDirectory) {
    $LogDirectory = Join-Path $PSScriptRoot 'logs'
}
if (-not (Test-Path -LiteralPath $LogDirectory -PathType Container)) {
    New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null
}
$stamp = Get-Date
$logFile = Join-Path $LogDirectory ("sync-{0}-{1}.log" -f $stamp.ToString('yyyyMMdd'), $Command)

# Chinese output from the CLI (json.dumps(..., ensure_ascii=False)) must
# survive the round trip: force UTF-8 on both the child and the log file.
$previousIoEncoding = $env:PYTHONIOENCODING
$previousPythonUtf8 = $env:PYTHONUTF8
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
# A scheduled task may have no real console; changing the codepage can throw.
try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch { }

# ------------------------------------------------------------------ run

$startedAt = Get-Date
$lines = @()
$exitCode = 1

# The CLI logs to stderr (logging.basicConfig) and argparse prints usage to
# stderr as well. With $ErrorActionPreference = 'Stop' PowerShell 5.1 turns
# redirected native stderr (`2>&1`) into a *terminating* NativeCommandError,
# which would abort the wrapper on a perfectly normal sync run. So relax it
# only around the invocation and restore it right after.
$previousEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    Push-Location -LiteralPath $analysisDir
    try {
        # NOTE: `@cliArgs` already contains '-m app.sync.cli <command>' --
        # do NOT repeat them literally, that would pass them twice.
        $lines = & $venvPython @cliArgs 2>&1 | ForEach-Object { "$_" }
        $exitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
}
catch {
    $lines += "wrapper error: $($_.Exception.Message)"
    $exitCode = 1
}
finally {
    $ErrorActionPreference = $previousEap
    $env:PYTHONIOENCODING = $previousIoEncoding
    $env:PYTHONUTF8 = $previousPythonUtf8
}

if ($null -eq $exitCode) { $exitCode = 1 }
if ($null -eq $lines) { $lines = @() }
$finishedAt = Get-Date
$duration = [math]::Round(($finishedAt - $startedAt).TotalSeconds, 1)

$header = @(
    ('=' * 72),
    "started   : {0} (local)" -f $startedAt.ToString('yyyy-MM-dd HH:mm:ss'),
    "finished  : {0} (local), {1}s" -f $finishedAt.ToString('yyyy-MM-dd HH:mm:ss'), $duration,
    "cwd       : $analysisDir",
    "command   : `"$venvPython`" $($cliArgs -join ' ')",
    "exit code : $exitCode",
    ('-' * 72)
) -join [Environment]::NewLine
$footer = @(('-' * 72), '') -join [Environment]::NewLine

$block = $header + [Environment]::NewLine + ($lines -join [Environment]::NewLine) +
    [Environment]::NewLine + $footer

$block | Out-File -LiteralPath $logFile -Append -Encoding utf8

Write-Output $block
Write-Output "log: $logFile"

exit $exitCode
