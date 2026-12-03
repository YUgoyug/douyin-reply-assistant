$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
foreach ($item in @(@{file='state/phone-ssh.pid';match='*80:127.0.0.1:18990*'},@{file='state/phone-watch.pid';match='*phone_tunnel_watch.py*'})) {
    if (Test-Path -LiteralPath $item.file) {
        $targetId=[int](Get-Content -LiteralPath $item.file -Raw)
        $proc=Get-CimInstance Win32_Process -Filter "ProcessId=$targetId" -ErrorAction SilentlyContinue
        if ($proc -and $proc.CommandLine -like $item.match) { Stop-Process -Id $targetId }
    }
}
$tunnelPidFile=Join-Path $PSScriptRoot 'state/phone-tunnel.pid'
if (Test-Path -LiteralPath $tunnelPidFile) {
    $tunnelId=[int](Get-Content -LiteralPath $tunnelPidFile -Raw)
    $process=Get-Process -Id $tunnelId -ErrorAction SilentlyContinue
    if ($process -and $process.Path -eq (Join-Path $PSScriptRoot 'tools/cloudflared.exe')) { Stop-Process -Id $tunnelId }
}
$panelPidFile=Join-Path $PSScriptRoot 'state/phone-control.pid.json'
if (Test-Path -LiteralPath $panelPidFile) {
    $info=Get-Content -LiteralPath $panelPidFile -Raw | ConvertFrom-Json
    $process=Get-Process -Id $info.pid -ErrorAction SilentlyContinue
    if ($process -and $process.ProcessName -like 'python*') {
        $command=Get-CimInstance Win32_Process -Filter "ProcessId=$($info.pid)"
        if ($command.CommandLine -like '*src/phone_control.py*') { Stop-Process -Id $info.pid }
    }
}
Write-Output 'Phone remote access stopped; auto replies were not changed'
