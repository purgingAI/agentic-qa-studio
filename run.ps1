<#
    OpenWallet Test Studio -- one-command entry point.

    Usage:
      .\run.ps1 setup      Create the venv and install dependencies
      .\run.ps1 studio     Start the Studio (port from .env, default 8012)
      .\run.ps1 test       Run the whole suite
      .\run.ps1 test tests/TC_001_login_valid    Run one test case

    Why this file exists: Python is installed on this machine but is not on VS Code's
    PATH, so `python` resolves to the Microsoft Store stub. This script always uses the
    project's own virtual environment, so it works regardless of PATH.
#>
param(
    [Parameter(Position = 0)][string]$Command = "studio",
    [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Rest
)

$ErrorActionPreference = "Stop"

# This script is the DESK entry point, so say so. The framework otherwise decides from the
# environment, and a stray CI or BUILD_NUMBER variable left by some other tool would put a
# run someone is watching into headless mode with no pacing. Nothing on this machine sets
# one today; stating it means nothing has to keep being true.
$env:P10_MODE = "studio"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Definition
$Venv = Join-Path $Root ".venv"
$Py   = Join-Path $Venv "Scripts\python.exe"

function Find-BasePython {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        "C:\Python313\python.exe"
    )
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") { return $cmd.Source }
    throw "Could not find a real Python installation. Install Python 3.11+ and retry."
}

switch ($Command.ToLower()) {

    "setup" {
        if (-not (Test-Path $Py)) {
            $base = Find-BasePython
            Write-Host "Creating virtual environment with $base" -ForegroundColor Cyan
            & $base -m venv $Venv
        }
        Write-Host "Installing dependencies..." -ForegroundColor Cyan
        & $Py -m pip install --upgrade pip --quiet
        & $Py -m pip install -r (Join-Path $Root "requirements.txt")
        if (-not (Test-Path (Join-Path $Root ".env"))) {
            Copy-Item (Join-Path $Root ".env.example") (Join-Path $Root ".env")
            Write-Host "`nCreated .env -- fill in P10_USER and P10_PASS before running tests." -ForegroundColor Yellow
        }
        Write-Host "`nSetup complete. Start the Studio with:  .\run.ps1 studio" -ForegroundColor Green
    }

    "studio" {
        if (-not (Test-Path $Py)) { throw "No virtual environment. Run:  .\run.ps1 setup" }
        Set-Location $Root
        # Read the port from .env rather than printing a constant. The two drifted apart
        # once already -- the banner claimed 8010 while the app served 8012 -- and a URL
        # that does not open is worse than no URL at all.
        $port = "8012"
        $envFile = Join-Path $Root ".env"
        if (Test-Path $envFile) {
            $match = Select-String -Path $envFile -Pattern '^\s*STUDIO_PORT\s*=\s*(\d+)' |
                     Select-Object -First 1
            if ($match) { $port = $match.Matches[0].Groups[1].Value }
        }
        Write-Host ""
        Write-Host "  OpenWallet Test Studio" -ForegroundColor Yellow
        Write-Host "  http://127.0.0.1:$port" -ForegroundColor Cyan
        Write-Host "  Ctrl+C to stop" -ForegroundColor DarkGray
        Write-Host ""
        & $Py -m studio.main
    }

    "test" {
        if (-not (Test-Path $Py)) { throw "No virtual environment. Run:  .\run.ps1 setup" }
        Set-Location $Root
        if ($Rest) { & $Py -m pytest @Rest } else { & $Py -m pytest }
    }

    "migrate" {
        # One-time copy of tests_pw/*/testcase.yaml and reports/*/report.json into MySQL.
        # Safe to repeat: it matches on folder and run id, so it updates rather than
        # duplicating. Pass --force to re-import after the marker has been set.
        if (-not (Test-Path $Py)) { throw "No virtual environment. Run:  .\run.ps1 setup" }
        Set-Location $Root
        if ($Rest) { & $Py -m studio.migrate @Rest } else { & $Py -m studio.migrate }
    }

    "dbcheck" {
        if (-not (Test-Path $Py)) { throw "No virtual environment. Run:  .\run.ps1 setup" }
        Set-Location $Root
        & $Py -m studio.dbcheck
    }

    default {
        Write-Host "Unknown command '$Command'." -ForegroundColor Red
        Write-Host "Use: setup | studio | test | migrate | dbcheck" -ForegroundColor Yellow
        exit 1
    }
}
