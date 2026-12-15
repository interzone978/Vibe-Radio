# Vibe Radio patch installer. Run through Apply-Patch.bat (right-click > Run as administrator).
# Updates an installed Vibe Radio from one version to the next by copying only the changed files.
# The files it replaces are backed up first; your music data and settings are never touched.
$ErrorActionPreference = "Stop"
$Here = $PSScriptRoot
$Info = Get-Content (Join-Path $Here "patch-info.txt") | ForEach-Object { $_.Trim() } | Where-Object { $_ -match "=" }
$Meta = @{}
foreach ($line in $Info) { $k, $v = $line -split "=", 2; $Meta[$k.Trim()] = $v.Trim() }
$From = $Meta["from"]; $To = $Meta["to"]

function Fail($msg) {
    Write-Host ""
    Write-Host $msg -ForegroundColor Red
    Write-Host "Nothing was changed." -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Start-Process powershell.exe -Verb RunAs -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
    exit 0
}

Write-Host "Vibe Radio patch $From -> $To" -ForegroundColor Cyan

# Where is Vibe Radio installed? (the installer records it; otherwise the default folder)
$Dir = $null
foreach ($root in @("HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall", "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall")) {
    $k = Get-ItemProperty "$root\{8F2C6A51-3B7D-4E2A-9C41-5D7E2B9A1F60}_is1" -ErrorAction SilentlyContinue
    if ($k -and $k.InstallLocation) { $Dir = $k.InstallLocation.TrimEnd("\"); break }
}
if (-not $Dir) { $Dir = "C:\Vibe Radio" }
if (-not (Test-Path (Join-Path $Dir "station\main.py"))) { Fail "Couldn't find Vibe Radio in '$Dir'." }
Write-Host "Installed in: $Dir"

# Which version is installed? (1.0.10 and later write a VERSION file; 1.0.9 is recognised by its files)
$VerFile = Join-Path $Dir "VERSION"
if (Test-Path $VerFile) { $Have = (Get-Content $VerFile -Raw).Trim() }
elseif ((Test-Path (Join-Path $Dir "station\mbimport.py")) -and (Select-String -Path (Join-Path $Dir "station\popularity.py") -Pattern "_lb_tags_loop" -Quiet)) { $Have = "1.0.9" }
else { $Have = "older than 1.0.9" }
if ($Have -eq $To) { Write-Host "Version $To is already installed." -ForegroundColor Green; Read-Host "Press Enter to close"; exit 0 }
if ($Have -ne $From) { Fail "This patch updates version $From, but version $Have is installed. Use the full installer (Build-Setup.bat) instead." }

$Files = Get-ChildItem -Path (Join-Path $Here "files") -Recurse -File
Write-Host ("Files to update: {0}" -f $Files.Count)

Write-Host "Stopping the station..."
& (Join-Path $Dir "setup\service.ps1") -Action stop -Quiet | Out-Null
Start-Sleep -Seconds 3

$Stamp = Get-Date -Format "yyyy-MM-dd_HHmm"
$Backup = Join-Path $Dir "patch-backup\$Have-before-$To-$Stamp"
$done = @()
try {
    foreach ($f in $Files) {
        $rel = $f.FullName.Substring((Join-Path $Here "files").Length + 1)
        $dest = Join-Path $Dir $rel
        if (Test-Path $dest) {
            $b = Join-Path $Backup $rel
            New-Item -ItemType Directory -Force -Path (Split-Path $b) | Out-Null
            Copy-Item $dest $b -Force
        }
        New-Item -ItemType Directory -Force -Path (Split-Path $dest) | Out-Null
        Copy-Item $f.FullName $dest -Force
        $done += $rel
    }
} catch {
    Write-Host "Copying failed: $_" -ForegroundColor Red
    Write-Host "Putting the old files back..." -ForegroundColor Yellow
    foreach ($rel in $done) {
        $b = Join-Path $Backup $rel
        if (Test-Path $b) { Copy-Item $b (Join-Path $Dir $rel) -Force } else { Remove-Item (Join-Path $Dir $rel) -Force -ErrorAction SilentlyContinue }
    }
    & (Join-Path $Dir "setup\service.ps1") -Action start -Quiet | Out-Null
    Fail "The patch couldn't be applied; the old version is running again."
}
Set-Content -Path $VerFile -Value $To -Encoding ASCII

Write-Host "Starting the station..."
& (Join-Path $Dir "setup\service.ps1") -Action start -Quiet | Out-Null
Write-Host ""
Write-Host "Done: Vibe Radio is now version $To." -ForegroundColor Green
Write-Host "The replaced files are saved in: $Backup"
Read-Host "Press Enter to close"
