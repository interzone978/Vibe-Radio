# Builds dist\VibeRadio-Setup.exe. Run via Build-Setup.bat (one time, on any Windows 10/11 PC with internet).
# Downloads: Python (private copy, packed inside the installer), numpy + mutagen, ffmpeg, and the Inno Setup compiler.
param([string]$PythonVersion = "3.13.17")

$ErrorActionPreference = "Stop"
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Start-Process powershell.exe -Verb RunAs -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-PythonVersion", $PythonVersion)
    exit
}
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ProgressPreference = "SilentlyContinue"

$Root = Split-Path -Parent $PSScriptRoot
$Build = Join-Path $Root "build"
$Stage = Join-Path $Build "stage"
$Dl = Join-Path $Build "downloads"
$PyDir = Join-Path $Stage "runtime\python"
$FfDir = Join-Path $Stage "runtime\ffmpeg"

function Step($m) { Write-Host ""; Write-Host "==> $m" -ForegroundColor Cyan }
function Download($url, $dest) {
    if (Test-Path $dest) { Write-Host "    (already downloaded) $(Split-Path -Leaf $dest)"; return }
    Write-Host "    downloading $url"
    Invoke-WebRequest -Uri $url -OutFile "$dest.part" -UseBasicParsing
    Move-Item "$dest.part" $dest -Force
}

try {
    New-Item -ItemType Directory -Force -Path $Dl | Out-Null
    if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
    New-Item -ItemType Directory -Force -Path $PyDir, $FfDir | Out-Null

    # ---------------------------------------------------------------- Python
    Step "Python $PythonVersion"
    $pkg = Join-Path $Dl "python-$PythonVersion.zip"
    Download "https://www.nuget.org/api/v2/package/python/$PythonVersion" $pkg
    $ex = Join-Path $Build "python-extract"
    if (Test-Path $ex) { Remove-Item -Recurse -Force $ex }
    Expand-Archive -Path $pkg -DestinationPath $ex -Force
    $found = Get-ChildItem -Path $ex -Recurse -Filter python.exe | Select-Object -First 1
    if (-not $found) { throw "python.exe not found in the Python package" }
    Copy-Item -Path (Join-Path $found.DirectoryName "*") -Destination $PyDir -Recurse -Force
    $Py = Join-Path $PyDir "python.exe"
    if (-not (Test-Path (Join-Path $PyDir "pythonw.exe"))) {
        Write-Warning "pythonw.exe missing from the Python package; shortcuts will briefly flash a console window."
        Copy-Item $Py (Join-Path $PyDir "pythonw.exe")
    }
    & $Py --version

    Step "Python packages"
    & $Py -m pip --version 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { & $Py -m ensurepip --upgrade | Out-Null }
    & $Py -m pip install --disable-pip-version-check --no-warn-script-location -r (Join-Path $Root "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
    Get-ChildItem -Path $PyDir -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force

    # ---------------------------------------------------------------- ffmpeg
    Step "ffmpeg"
    $zip = Join-Path $Dl "ffmpeg.zip"
    Download "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip" $zip
    $ex = Join-Path $Build "ffmpeg-extract"
    if (Test-Path $ex) { Remove-Item -Recurse -Force $ex }
    Expand-Archive -Path $zip -DestinationPath $ex -Force
    foreach ($exe in "ffmpeg.exe", "ffprobe.exe") {
        $f = Get-ChildItem -Path $ex -Recurse -Filter $exe | Select-Object -First 1
        if ($f) { Copy-Item $f.FullName (Join-Path $FfDir $exe) -Force }
    }
    if (-not (Test-Path (Join-Path $FfDir "ffmpeg.exe"))) { throw "ffmpeg.exe not found in the download" }

    # ---------------------------------------------------------------- Inno Setup
    Step "Inno Setup compiler"
    function Find-ISCC {
        $c = @()
        foreach ($base in @(${env:ProgramFiles(x86)}, $env:ProgramFiles, (Join-Path $env:LOCALAPPDATA "Programs"))) {
            if ($base -and (Test-Path $base)) {
                $c += Get-ChildItem -Path $base -Directory -Filter "Inno Setup*" -ErrorAction SilentlyContinue |
                      ForEach-Object { Join-Path $_.FullName "ISCC.exe" } | Where-Object { Test-Path $_ }
            }
        }
        return ($c | Sort-Object -Descending | Select-Object -First 1)
    }
    $iscc = Find-ISCC
    if (-not $iscc) {
        $is = Join-Path $Dl "innosetup.exe"
        $urls = @("https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe",
                  "https://jrsoftware.org/download.php/is.exe")
        foreach ($u in $urls) {
            try { Download $u $is; break } catch { Write-Warning "  couldn't download from $u" }
        }
        if (-not (Test-Path $is)) { throw "Couldn't download Inno Setup. Install it from https://jrsoftware.org/isdl.php and run this again." }
        Write-Host "    installing Inno Setup (silently)"
        Start-Process -FilePath $is -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-" -Wait
        $iscc = Find-ISCC
        if (-not $iscc) { throw "Inno Setup didn't install. Install it from https://jrsoftware.org/isdl.php and run this again." }
    }
    Write-Host "    using $iscc"

    # ---------------------------------------------------------------- Compile
    Step "Building VibeRadio-Setup.exe (this takes a few minutes)"
    & $iscc "/DStageDir=$Stage" (Join-Path $Root "installer\VibeRadio.iss")
    if ($LASTEXITCODE -ne 0) { throw "The installer build failed (see messages above)." }

    $out = Join-Path $Root "dist\VibeRadio-Setup.exe"
    Step "Done!"
    Write-Host "    $out" -ForegroundColor Green
    Write-Host "    Double-click it to install Vibe Radio. You can also copy it to another PC; it doesn't need internet to install."
    Start-Process explorer.exe "/select,`"$out`""
}
catch {
    Write-Host ""
    Write-Host "Build failed: $_" -ForegroundColor Red
}
Write-Host ""
Read-Host "Press Enter to close"
