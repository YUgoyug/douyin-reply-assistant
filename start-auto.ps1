$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$browserTemp = if ($env:DOUYIN_BROWSER_TEMP) { $env:DOUYIN_BROWSER_TEMP } else { Join-Path $PSScriptRoot 'state/browser-temp' }
New-Item -ItemType Directory -Path $browserTemp -Force | Out-Null
$env:TEMP = $browserTemp
$env:TMP = $browserTemp
$pythonPath = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (Test-Path -LiteralPath 'state/all-private.pid') {
    $previousWorkerId = 0
    if ([int]::TryParse((Get-Content -LiteralPath 'state/all-private.pid' -Raw).Trim(), [ref]$previousWorkerId)) {
        $previousWorker = Get-Process -Id $previousWorkerId -ErrorAction SilentlyContinue
        if ($previousWorker -and $previousWorker.Path -eq $pythonPath) {
            Write-Output 'Auto replies are already running.'
            exit 0
        }
    }
}
if (-not (Test-Path -LiteralPath 'state/all-private-registry.json')) {
    throw 'Complete the baseline before starting auto replies.'
}
$cfgPath = Join-Path $PSScriptRoot 'config/config.json'
$cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding utf8 | ConvertFrom-Json
$cfg.reply.enabled = $true
$cfg | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $cfgPath -Encoding utf8
if (Test-Path -LiteralPath 'state/stop-auto-replies') {
    Remove-Item -LiteralPath 'state/stop-auto-replies'
}
$worker = Start-Process -FilePath (Join-Path $PSScriptRoot '.venv/Scripts/python.exe') -ArgumentList '-u','src/all_private.py' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'logs/auto-process.out.log') -RedirectStandardError (Join-Path $PSScriptRoot 'logs/auto-process.err.log') -PassThru
$worker.Id | Set-Content -LiteralPath 'state/all-private.pid'
$startingState = @{mode='starting';pid=$worker.Id;updated_at=[DateTimeOffset]::Now.ToString('o')} | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $PSScriptRoot 'state/all-private-status.json'), $startingState, [Text.UTF8Encoding]::new($false))
Write-Output ('Started auto-reply process PID ' + $worker.Id)
