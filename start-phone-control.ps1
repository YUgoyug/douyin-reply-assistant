$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Get-NetTCPConnection -LocalPort 18990 -State Listen -ErrorAction SilentlyContinue)) {
    Start-Process -FilePath (Join-Path $PSScriptRoot '.venv/Scripts/python.exe') -ArgumentList '-u','src/phone_control.py' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'logs/phone-control.out.log') -RedirectStandardError (Join-Path $PSScriptRoot 'logs/phone-control.err.log') | Out-Null
    for ($i=0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 250
        if (Get-NetTCPConnection -LocalPort 18990 -State Listen -ErrorAction SilentlyContinue) { break }
    }
}
if (-not (Get-NetTCPConnection -LocalPort 18990 -State Listen -ErrorAction SilentlyContinue)) { throw 'Phone control failed to start' }
$sshRunning=$false
if (Test-Path -LiteralPath 'state/phone-ssh.pid') {
    $sshId=[int](Get-Content 'state/phone-ssh.pid' -Raw)
    $proc=Get-CimInstance Win32_Process -Filter "ProcessId=$sshId" -ErrorAction SilentlyContinue
    $sshRunning=$proc -and $proc.Name -eq 'ssh.exe' -and $proc.CommandLine -like '*80:127.0.0.1:18990*'
}
if (-not $sshRunning) {
    $known=Join-Path $PSScriptRoot 'state/phone-tunnel-known-hosts'
    if (-not (Test-Path -LiteralPath $known)) { throw 'Verified tunnel host key is missing' }
    $fingerprint=& ssh-keygen.exe -lf $known
    if ($fingerprint -notmatch 'SHA256:pG6qrBxubYfWa1Zadu/V0NUgjEDiBds/7e2xzte/QNM') { throw 'Tunnel host fingerprint mismatch' }
    if (Test-Path -LiteralPath 'state/phone-public.json') { Remove-Item -LiteralPath 'state/phone-public.json' }
    $argsList=@('-T','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','IdentityFile=none','-o','StrictHostKeyChecking=yes','-o',('UserKnownHostsFile='+$known),'-o','ServerAliveInterval=30','-o','ServerAliveCountMax=3','-o','ExitOnForwardFailure=yes','-R','80:127.0.0.1:18990','nokey@localhost.run','--','--output','json')
    $ssh=Start-Process -FilePath 'C:\Windows\System32\OpenSSH\ssh.exe' -ArgumentList $argsList -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'logs/phone-ssh.out.log') -RedirectStandardError (Join-Path $PSScriptRoot 'logs/phone-ssh.err.log') -PassThru
    $ssh.Id | Set-Content -LiteralPath 'state/phone-ssh.pid'
}
$watchRunning=$false
if (Test-Path -LiteralPath 'state/phone-watch.pid') {
    $watchId=[int](Get-Content 'state/phone-watch.pid' -Raw)
    $watch=Get-CimInstance Win32_Process -Filter "ProcessId=$watchId" -ErrorAction SilentlyContinue
    $watchRunning=$watch -and $watch.CommandLine -like '*phone_tunnel_watch.py*'
}
if (-not $watchRunning) {
    Start-Process -FilePath (Join-Path $PSScriptRoot '.venv/Scripts/python.exe') -ArgumentList '-u','src/phone_tunnel_watch.py' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'logs/phone-watch.out.log') -RedirectStandardError (Join-Path $PSScriptRoot 'logs/phone-watch.err.log') | Out-Null
}
for ($i=0; $i -lt 45; $i++) {
    if (Test-Path -LiteralPath 'state/phone-public.json') {
        $info=Get-Content 'state/phone-public.json' -Raw | ConvertFrom-Json
        Write-Output ('Phone URL: '+$info.url)
        exit 0
    }
    Start-Sleep -Seconds 1
}
throw 'Remote URL not ready. Check logs/phone-ssh.err.log'
