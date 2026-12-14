# Vibe Radio background service control. Used by the installer and the Start menu shortcuts.
#   service.ps1 -Action register     create firewall rules + startup task, then start (installer)
#   service.ps1 -Action unregister   stop and remove startup task + firewall rules (uninstaller)
#   service.ps1 -Action start|stop   start / stop the station
#   service.ps1 -Action console      troubleshooting: run in a visible window with the live log
param(
    [ValidateSet("register", "unregister", "start", "stop", "console")][string]$Action = "start",
    [switch]$Quiet
)
$ErrorActionPreference = "Continue"
$TaskName = "Vibe Radio"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root "runtime\python\python.exe"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Action", $Action)
    if ($Quiet) { $argList += "-Quiet" }
    Start-Process powershell.exe -Verb RunAs -ArgumentList $argList
    exit
}

function Stop-Station {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    # Older name, from before the rename
    Stop-ScheduledTask -TaskName "Home Radio Station" -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe' OR Name = 'ffmpeg.exe'" |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Root, [StringComparison]::OrdinalIgnoreCase) } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 1
}

function Get-Ports {
    $pub = 8000; $adm = 8001
    $f = Join-Path $Root "data\settings.json"
    if (Test-Path $f) {
        try {
            $s = Get-Content $f -Raw | ConvertFrom-Json
            if ($s.public_port) { $pub = [int]$s.public_port }
            if ($s.admin_port) { $adm = [int]$s.admin_port }
        } catch { }
    }
    return @($pub, $adm)
}

function Remove-Rules {
    Get-NetFirewallRule -DisplayName "Vibe Radio*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Get-NetFirewallRule -DisplayName "Home Radio*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
}

function Pause-IfInteractive { if (-not $Quiet) { Read-Host "Press Enter to close" | Out-Null } }

switch ($Action) {
    "register" {
      try {
        $ErrorActionPreference = "Stop"
        Stop-Station
        foreach ($old in @($TaskName, "Home Radio Station")) {
            if (Get-ScheduledTask -TaskName $old -ErrorAction SilentlyContinue) {
                Unregister-ScheduledTask -TaskName $old -Confirm:$false
            }
        }
        Remove-Rules
        $p = Get-Ports
        New-NetFirewallRule -DisplayName "Vibe Radio - public stream" -Direction Inbound -Protocol TCP `
            -LocalPort $p[0] -Action Allow -Profile Any | Out-Null
        New-NetFirewallRule -DisplayName "Vibe Radio - admin (home network only)" -Direction Inbound -Protocol TCP `
            -LocalPort $p[1] -RemoteAddress @("LocalSubnet", "100.64.0.0/10") -Action Allow -Profile Any | Out-Null
        $taskAction = New-ScheduledTaskAction -Execute $Py -Argument ("`"" + (Join-Path $Root "station\run.py") + "`"") `
            -WorkingDirectory (Join-Path $Root "station")
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
            -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
            -MultipleInstances IgnoreNew
        $pr = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
        Register-ScheduledTask -TaskName $TaskName -Description "Vibe Radio internet radio station" `
            -Action $taskAction -Trigger $trigger -Settings $set -Principal $pr | Out-Null
        Start-ScheduledTask -TaskName $TaskName
        if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) { throw "The startup task was not created." }
      }
      catch {
        $logDir = Join-Path $Root "data\logs"
        New-Item -ItemType Directory -Force -Path $logDir | Out-Null
        $msg = "$(Get-Date -Format s)  Setup step failed: $($_.Exception.Message)`r`n$($_.InvocationInfo.PositionMessage)`r`n"
        Add-Content -Path (Join-Path $logDir "setup-error.txt") -Value $msg
        Write-Host $msg -ForegroundColor Red
        exit 1
      }
      exit 0
    }
    "unregister" {
        Stop-Station
        foreach ($old in @($TaskName, "Home Radio Station")) {
            if (Get-ScheduledTask -TaskName $old -ErrorAction SilentlyContinue) {
                Unregister-ScheduledTask -TaskName $old -Confirm:$false
            }
        }
        Remove-Rules
    }
    "stop" {
        Stop-Station
        Write-Host "Vibe Radio is stopped. It starts again at the next reboot, or with 'Start station'."
        Pause-IfInteractive
    }
    "start" {
        Start-ScheduledTask -TaskName $TaskName
        Write-Host "Vibe Radio is starting. The admin page will be ready in a few seconds."
        Pause-IfInteractive
    }
    "console" {
        Stop-Station
        Write-Host "Vibe Radio is running in this window with the live log. Close the window to stop it." -ForegroundColor Cyan
        Write-Host "Afterwards, use Start menu > Vibe Radio > Start station to go back to running in the background."
        Set-Location (Join-Path $Root "station")
        & $Py main.py --console
        Pause-IfInteractive
    }
}
