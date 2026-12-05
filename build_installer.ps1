# Builds installer\CastForge-Setup-<version>.exe on Windows.
# Run build_installer.bat (double-click). Installs anything missing with winget.
$ErrorActionPreference = 'Stop'
Set-Location -Path $PSScriptRoot

function Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User')
}
function Winget-Install($id) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget isn't available. Install '$id' manually, then run this again."
    }
    winget install --id $id -e --accept-source-agreements --accept-package-agreements
    Refresh-Path
}

try {
    # ---------------------------------------------------------------- version
    $init = Get-Content 'castforge\__init__.py' -Raw
    if ($init -notmatch '__version__\s*=\s*"([^"]+)"') { throw 'Version not found in castforge\__init__.py' }
    $version = $Matches[1]
    Step "Building CastForge Studio $version"

    # ---------------------------------------------------------------- Python
    Step 'Checking Python'
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
        Write-Host 'Python not found - installing Python 3.12...'
        Winget-Install 'Python.Python.3.12'
        if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
            throw 'Python was installed. Close this window and run build_installer.bat again.'
        }
    }
    & py -3 -c "import tkinter"
    if ($LASTEXITCODE -ne 0) { throw "Your Python has no Tkinter. Reinstall Python from python.org with 'tcl/tk and IDLE' ticked." }

    Step 'Installing / updating PyInstaller'
    & py -3 -m pip install --upgrade --disable-pip-version-check pyinstaller
    if ($LASTEXITCODE -ne 0) { throw 'pip install pyinstaller failed' }

    # ---------------------------------------------------------------- FFmpeg
    Step 'Finding FFmpeg (bundled into the installer)'
    function Find-FFmpeg {
        $g = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Gyan.FFmpeg*" -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue |
             Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($g) { return $g.FullName }
        $c = Get-Command ffmpeg -ErrorAction SilentlyContinue
        if ($c) {
            $item = Get-Item $c.Source
            if ($item.LinkType -and $item.Target) { return @($item.Target)[0] }
            return $c.Source
        }
        return $null
    }
    $ff = Find-FFmpeg
    if (-not $ff) { Winget-Install 'Gyan.FFmpeg'; $ff = Find-FFmpeg }
    if (-not $ff) { throw 'FFmpeg not found. Run install_ffmpeg.bat, then try again.' }
    Write-Host "Using $ff"
    Write-Host (& $ff -hide_banner -version | Select-Object -First 1)

    # ---------------------------------------------------------------- package app
    Step 'Packaging the app with PyInstaller'
    Remove-Item -Recurse -Force 'build', 'dist' -ErrorAction SilentlyContinue
    & py -3 -m PyInstaller --noconfirm --clean --onedir --windowed --name CastForge --icon icon.ico `
        --add-data "icon.ico;." --add-data "icon.png;." CastForge.pyw
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
    Copy-Item $ff 'dist\CastForge\ffmpeg.exe' -Force

    # ---------------------------------------------------------------- Inno Setup
    Step 'Finding Inno Setup'
    function Find-ISCC {
        foreach ($p in @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
                         "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe")) {
            if (Test-Path $p) { return $p }
        }
        return $null
    }
    $iscc = Find-ISCC
    if (-not $iscc) { Winget-Install 'JRSoftware.InnoSetup'; $iscc = Find-ISCC }
    if (-not $iscc) { throw 'Inno Setup not found. Install it from jrsoftware.org, then run this again.' }

    Step 'Building the installer'
    & $iscc "/DMyAppVersion=$version" 'installer.iss'
    if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed' }

    # ---------------------------------------------------------------- checksum + update manifest
    $setupName = "CastForge-Setup-$version.exe"
    $setup = Join-Path 'installer' $setupName
    $hash = (Get-FileHash $setup -Algorithm SHA256).Hash.ToLower()
    Set-Content -Path "$setup.sha256" -Value "$hash  $setupName" -Encoding ascii
    @{ version = $version; path = $setupName; sha256 = $hash; notes = '' } |
        ConvertTo-Json | Set-Content -Path 'installer\latest.json' -Encoding utf8

    Step 'Done!'
    Write-Host "Installer: $((Resolve-Path $setup).Path)" -ForegroundColor Green
    Write-Host 'Already have CastForge installed? Use File > Install update from file... and pick this .exe.'
}
catch {
    Write-Host "`nBUILD FAILED: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
