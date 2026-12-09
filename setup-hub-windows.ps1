# Makes this Windows computer the Lobby TVs hub: the dashboard that every Pi follows.
# Run it from this folder, in PowerShell:
#
#   powershell -ExecutionPolicy Bypass -File .\setup-hub-windows.ps1
#
# Run it again any time to update to newer files (press Enter to keep the password).
# What it does:
#   - copies tvctl.py and dashboard.html to C:\ProgramData\LobbyTVs
#   - installs the Python 'cryptography' package (for the encrypted link to the Pis)
#   - keeps the pictures, settings and the hub's private key in C:\ProgramData\LobbyTVs\data,
#     readable only by Windows itself and administrators
#   - starts the hub at every boot, even when nobody is logged in (a scheduled task)
#   - lets phones reach port 8080 and the Pis announce themselves on UDP 47810 (firewall rules)

$ErrorActionPreference = 'Stop'
$Port = 8080
$InstallDir = Join-Path $env:ProgramData 'LobbyTVs'
$DataDir = Join-Path $InstallDir 'data'
$TaskName = 'Lobby TVs hub'
$RuleName = 'Lobby TVs hub'
$DiscoveryRule = 'Lobby TVs hub (finding Pis)'
$DiscoveryPort = 47810

function Read-Secret([string]$Prompt) {
    $secure = Read-Host -Prompt $Prompt -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Find-Python {
    # The real python.exe, not the Microsoft Store shortcut that only offers to install Python.
    foreach ($name in @('py.exe', 'python.exe', 'python3.exe')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        $cmdArgs = @('-c', 'import sys; print(sys.executable)')
        if ($name -eq 'py.exe') { $cmdArgs = @('-3') + $cmdArgs }
        try { $exe = (& $cmd.Source @cmdArgs 2>$null | Select-Object -First 1) } catch { $exe = $null }
        if ($exe) {
            $exe = $exe.Trim()
            if ((Test-Path $exe) -and ($exe -notlike '*\WindowsApps\*')) { return $exe }
        }
    }
    return $null
}

function Stop-Setup([string]$Message) {
    Write-Host ''
    Write-Host $Message -ForegroundColor Red
    Read-Host 'Press Enter to close'
    exit 1
}

# ---- run as administrator (needed for the scheduled task and the firewall rule)
$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'Asking Windows for administrator rights...'
    Start-Process powershell.exe -Verb RunAs -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    exit
}

try {
    foreach ($f in @('tvctl.py', 'dashboard.html')) {
        if (-not (Test-Path (Join-Path $PSScriptRoot $f))) {
            Stop-Setup "Can't find $f next to this script. Run it from the pi-tv folder."
        }
    }

    Write-Host '==> Finding Python'
    $Python = Find-Python
    if (-not $Python) {
        Stop-Setup ("Python 3 isn't installed on this computer. Install it from " +
                    "https://www.python.org/downloads/ (the default options are fine), then run this again.")
    }
    & $Python -c 'import sys; sys.exit(sys.version_info < (3, 8))'
    if ($LASTEXITCODE -ne 0) { Stop-Setup "Python at $Python is too old. Install Python 3.8 or newer." }
    Write-Host "    $Python"

    Write-Host '==> The cryptography package (for the encrypted link to the Pis)'
    $cryptoCheck = 'import cryptography, re, sys; sys.exit(tuple(int(x) for x in re.findall(r''\d+'', cryptography.__version__)[:2]) < (3, 1))'
    & $Python -c $cryptoCheck 2>$null
    if ($LASTEXITCODE -ne 0) {
        & $Python -m pip install --disable-pip-version-check --upgrade cryptography
        & $Python -c $cryptoCheck 2>$null
        if ($LASTEXITCODE -ne 0) {
            Stop-Setup ("Couldn't install the Python 'cryptography' package. Check the internet connection, " +
                        "or run:  `"$Python`" -m pip install cryptography")
        }
    }
    Write-Host '    installed'

    Write-Host '==> Stopping the hub if it is already running'
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }

    Write-Host "==> Copying the hub to $InstallDir"
    New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir | Out-Null
    # The data folder holds the hub's private key: only Windows itself (SYSTEM, which runs the hub)
    # and administrators can open it. Files inside inherit this.
    & icacls.exe $DataDir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
    Copy-Item -Force -Path (Join-Path $PSScriptRoot 'tvctl.py'), (Join-Path $PSScriptRoot 'dashboard.html') -Destination $InstallDir

    Write-Host '==> Dashboard password (for people opening the dashboard; the Pis are linked with a code instead)'
    $PwFile = Join-Path $DataDir 'password'
    if (Test-Path $PwFile) {
        $pw = Read-Secret 'Password (press Enter to keep the current one)'
        if (-not $pw) { $pw = [IO.File]::ReadAllText($PwFile) }
    } else {
        while ($true) {
            $pw = Read-Secret 'Choose a password for the dashboard'
            $again = Read-Secret 'Type it again'
            if ($pw -and ($pw -ceq $again)) { break }
            Write-Host "They didn't match (or it was empty). Try again."
        }
    }
    [IO.File]::WriteAllText($PwFile, $pw, (New-Object Text.UTF8Encoding $false))
    # Only Windows itself (SYSTEM) and administrators can read the password file.
    & icacls.exe $PwFile /inheritance:r /grant:r '*S-1-5-18:F' '*S-1-5-32-544:F' | Out-Null

    Write-Host "==> Firewall: letting phones reach port $Port and the Pis announce themselves"
    Get-NetFirewallRule -DisplayName $RuleName, $DiscoveryRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort $Port -Profile Domain, Private | Out-Null
    New-NetFirewallRule -DisplayName $DiscoveryRule -Direction Inbound -Action Allow -Protocol UDP `
        -LocalPort $DiscoveryPort -Profile Domain, Private | Out-Null
    $public = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object { $_.NetworkCategory -eq 'Public' })
    foreach ($net in $public) {
        Write-Warning ("This computer treats the network '$($net.Name)' as Public, so the Pis can't reach it. " +
            "In Settings > Network & internet, open that connection and set it to Private.")
    }

    Write-Host '==> Starting the hub at every boot'
    $taskArgs = "`"$(Join-Path $InstallDir 'tvctl.py')`" hub $Port --data `"$DataDir`" --log"
    $action = New-ScheduledTaskAction -Execute $Python -Argument $taskArgs -WorkingDirectory $InstallDir
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Description 'Dashboard for the lobby TVs (tvctl hub)' | Out-Null
    Start-ScheduledTask -TaskName $TaskName

    Write-Host '==> Checking that it answers'
    # 127.0.0.1, not "localhost": on many PCs localhost means IPv6 first, which can stall.
    $up = $false
    for ($i = 0; $i -lt 20 -and -not $up; $i++) {
        Start-Sleep -Seconds 1
        try {
            Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Uri "http://127.0.0.1:$Port/favicon.ico" | Out-Null
            $up = $true
        } catch { }
    }
    if (-not $up) {
        $logFile = Join-Path $DataDir 'hub.log'
        if (Test-Path $logFile) {
            Write-Host ''
            Write-Host "The end of $logFile says:"
            Get-Content $logFile -Tail 15 | ForEach-Object { Write-Host "    $_" }
        }
        Stop-Setup ("The hub didn't answer on port $Port. If another program uses that port, " +
                    "close it and run this again.")
    }
    Write-Host '    It answers.'

    Write-Host ''
    $answer = Read-Host ('Keep this computer from sleeping while plugged in, so the dashboard is always ' +
                         'reachable? The TVs keep their schedules either way. (Y/n)')
    if ($answer -notmatch '^\s*[nN]') {
        powercfg.exe /change standby-timeout-ac 0
        powercfg.exe /change hibernate-timeout-ac 0
        Write-Host '    Sleep turned off while plugged in.'
    }

    $ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {
        $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' -and
        $_.InterfaceAlias -notlike 'vEthernet*' -and $_.InterfaceAlias -notlike '*Loopback*' -and
        $_.InterfaceAlias -notlike '*VirtualBox*' -and $_.InterfaceAlias -notlike '*VMware*'
    } | Select-Object -ExpandProperty IPAddress)

    Write-Host ''
    Write-Host 'Done. The hub is running and starts by itself whenever this computer boots.' -ForegroundColor Green
    Write-Host ''
    if ($ips.Count -eq 0) {
        Write-Host "Couldn't find this computer's network address. Run ipconfig to see it."
    } else {
        foreach ($ip in $ips) { Write-Host "Dashboard:   http://${ip}:$Port" }
        Write-Host ''
        Write-Host 'On each Pi:  sudo bash setup.sh'
        Write-Host 'It shows up on the dashboard under Nearby Pis. Click Link and type the code from its TV.'
        Write-Host ''
        Write-Host ("Tip: in your router, reserve $($ips[0]) for this computer (a 'DHCP reservation'), " +
                    "so the dashboard link never changes. The Pis find the hub again by themselves if it moves.")
    }
    Write-Host "Log file:    $DataDir\hub.log  (open it as administrator)"
    Write-Host ''
    Read-Host 'Press Enter to close'
} catch {
    Stop-Setup "Setup stopped: $($_.Exception.Message)"
}
