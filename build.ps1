#Requires -Version 5.1
<#
.SYNOPSIS
    Builds dist\Ambilight.exe from src\app.py.

.DESCRIPTION
    Creates an isolated Python environment (build-venv by default), installs the
    pinned runtime requirements plus PyInstaller and produces one windowed exe
    that carries both modes: the settings window and the hidden --engine child.

    build-venv\, build\ and dist\ are ignored by git; only sources are committed.

.PARAMETER Venv
    Directory for the build environment. Created on first run.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File build.ps1
#>
[CmdletBinding()]
param(
    [string]$Venv = "build-venv",
    [switch]$AllowAnyPython
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

Write-Host "Ambilight build: $PSScriptRoot"

foreach ($required in @("assets\icon.ico", "version.txt", "requirements.txt", "requirements-dev.txt", "src\app.py")) {
    if (-not (Test-Path -LiteralPath $required)) {
        throw "Missing $required"
    }
}

$python = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    Write-Host "Creating $Venv ..."
    $created = $false
    # Prefer the py launcher with an explicit 3.11: CI's setup-python may make
    # "python" a different version, and numpy has no wheels for every release.
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.11 -m venv $Venv
        $created = ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $python))
    }
    if (-not $created) {
        Remove-Item $Venv -Recurse -Force -ErrorAction SilentlyContinue
        & python -m venv $Venv
        $created = ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $python))
    }
    if (-not $created) {
        throw "Could not create $Venv with Python 3.11"
    }
}

$version = (& $python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
if ($version -ne "3.11") {
    if ($AllowAnyPython) {
        Write-Warning "Building with Python $version; 3.11 is the tested version."
    } else {
        throw "Python 3.11 is required, got $version. Pass -AllowAnyPython to try anyway."
    }
}

& $python -m pip install --disable-pip-version-check --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }

& $python -m pip install --disable-pip-version-check -r requirements.txt -r requirements-dev.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# Absolute paths: the spec file lives in build\, so relative paths inside it
# would resolve against build\ instead of the repository root.
$root = $PSScriptRoot

& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --noupx `
    --name Ambilight `
    --icon (Join-Path $root "assets\icon.ico") `
    --add-data "$(Join-Path $root 'assets\icon.ico');assets" `
    --version-file (Join-Path $root "version.txt") `
    --hidden-import pystray._win32 `
    --paths (Join-Path $root "src") `
    --specpath (Join-Path $root "build") `
    --workpath (Join-Path $root "build") `
    --distpath (Join-Path $root "dist") `
    (Join-Path $root "src\app.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

$exe = Join-Path $PSScriptRoot "dist\Ambilight.exe"
if (-not (Test-Path -LiteralPath $exe)) { throw "dist\Ambilight.exe was not produced" }
$size = [math]::Round((Get-Item -LiteralPath $exe).Length / 1MB, 1)
Write-Host "Built $exe ($size MiB)"
