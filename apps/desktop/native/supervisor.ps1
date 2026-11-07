# ASCII-only for Windows PowerShell 5.1. Protocol is UTF-8 JSON over stdin.
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$job = $null
try {
    $spec = [Console]::ReadLine() | ConvertFrom-Json
    $assembly = Join-Path $PSScriptRoot 'InvestBox.Job.dll'
    if (Test-Path -LiteralPath $assembly) { Add-Type -Path $assembly }
    else { Add-Type -Path (Join-Path $PSScriptRoot 'WindowsJob.cs') }
    if ($null -ne $spec.stdinData) {
        $job = New-Object InvestBoxJob($spec.executable, [string[]]$spec.args, $spec.cwd, $spec.log, [string]$spec.stdinData)
        $spec.stdinData = $null
    } else {
        $job = New-Object InvestBoxJob($spec.executable, [string[]]$spec.args, $spec.cwd, $spec.log)
    }
    [Console]::WriteLine('STARTED')
    $inputEnded = [InvestBoxJob]::WatchOwnerInput()
    while (-not $inputEnded.IsCompleted -and -not $job.HasExited) { $inputEnded.Wait(200) | Out-Null }
} catch {
    # Do not expose command arguments/environment. Native error code is enough for diagnosis.
    if ($spec.log) { Add-Content -LiteralPath $spec.log -Value ('Supervisor failed: ' + $_.Exception.GetType().Name) }
    exit 1
} finally {
    if ($null -ne $job) { $job.Dispose() }
}
