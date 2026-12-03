$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
Set-Content -LiteralPath (Join-Path $PSScriptRoot 'state/stop-auto-replies') -Value 'stop' -Encoding ascii
$configPath = Join-Path $PSScriptRoot 'config/config.json'
$config = Get-Content -LiteralPath $configPath -Raw -Encoding utf8 | ConvertFrom-Json
$config.reply.enabled = $false
$config | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $configPath -Encoding utf8
Write-Output 'Auto replies disabled. The worker will finish cleanup and stop.'
