<#
    OpenWallet Test Studio -- the pipeline entry point. Tests only, no web app.

    Usage:
      .\pipeline.ps1                 Run the Playwright suite
      .\pipeline.ps1 -Path tests_pw/store_list
      .\pipeline.ps1 -Portal partner         Only the Partner portal
      .\pipeline.ps1 -Portal merchant        Everything except the Partner portal
      .\pipeline.ps1 -AllowAccumulate        Include tests that leave records behind
      .\pipeline.ps1 -AllowSpend             Include the test that moves real money
      .\pipeline.ps1 -SkipPreflight          Skip the offline checks and go straight to
                                             the browser run

    What this does that a plain pytest call does not: nothing, deliberately. Everything it
    sets, the framework works out for itself from the environment, and `pytest tests_pw` on
    a build agent behaves identically. This script exists so a build definition is one line
    and so the browser is installed before the first run, not so that a pipeline depends on
    a script nobody can read.

    What it does NOT do, and this is the point: it never starts the Studio. The web app
    needs MySQL and a browser someone is looking at. The tests need neither -- verified: a
    test run imports no studio module and no database driver. A build that started the app
    would be waiting for a port nobody is going to open.
#>
param(
    [string]$Path = "",
    [string]$Markers = "",
    # Which portal to build. The Partner portal is a different product behind the same URL
    # -- a partner signs in with their own credentials and lands on merchants and
    # commissions where a merchant has transactions and stores -- so the two are worth
    # building apart. Composes with -Markers rather than replacing it.
    [ValidateSet("both", "partner", "merchant")][string]$Portal = "both",
    [switch]$AllowAccumulate,
    [switch]$AllowSpend,
    [switch]$Headed,
    [switch]$SkipPreflight,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest
)

$ErrorActionPreference = "Stop"
# $PSScriptRoot rather than $MyInvocation: the latter holds different things
# depending on how the script was invoked, and both the venv lookup and the .env
# check are resolved against this. A wrong answer here reads as missing credentials.
$Root = $PSScriptRoot
$Venv = Join-Path $Root ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $Py)) { $Py = "python" }

# Tell the framework this is a build. It would work this out on its own from CI, GITHUB_ACTIONS,
# TF_BUILD and the rest, but saying so explicitly means the run behaves the same whether or
# not the agent sets a variable this code has heard of.
# -Portal is a marker expression underneath, combined with any -Markers the caller gave
# so the two compose instead of one quietly winning.
$portalMarker = switch ($Portal) {
    "partner"  { "partner" }
    "merchant" { "not partner" }
    default    { "" }
}
if ($portalMarker) {
    $Markers = if ($Markers) { "($Markers) and ($portalMarker)" } else { $portalMarker }
}

$env:P10_MODE = "pipeline"
if ($Headed) { $env:P10_HEADLESS = "false" }
if ($AllowAccumulate) { $env:P10_ALLOW_ACCUMULATE = "true" }
if ($AllowSpend) { $env:P10_ALLOW_SPEND = "true" }

if (-not $Path) {
    $Path = "tests_pw"
}

Write-Host ""
Write-Host "OpenWallet Test Studio -- pipeline run" -ForegroundColor Cyan
Write-Host "  engine : Playwright"
Write-Host "  portal : $(if ($Portal -eq 'both') { 'merchant and partner' } else { $Portal })"
Write-Host "  path   : $Path"
Write-Host "  spend  : $(if ($AllowSpend) { 'ALLOWED' } else { 'withheld' })"
Write-Host "  records: $(if ($AllowAccumulate) { 'ALLOWED' } else { 'withheld' })"
Write-Host ""

# Credentials come from the pipeline's own secret store, never from a file in the repo.
# Checked here rather than left to fail as a browser timeout forty seconds in, which reads
# like the portal being down.
if (-not $env:P10_USER -or -not $env:P10_PASS) {
    $dotenv = Join-Path $Root ".env"
    if (-not (Test-Path $dotenv)) {
        Write-Host "P10_USER and P10_PASS are not set, and there is no .env to fall back on." -ForegroundColor Red
        Write-Host "Set them as pipeline secrets. Without them every test fails on the login page." -ForegroundColor Red
        exit 2
    }
}

# A partner build needs partner credentials. Without them every partner check skips with
# its reason, and a build that skipped the entire thing it was run for would report green --
# which is the one outcome worse than failing.
if ($Portal -eq "partner" -and (-not $env:P10_PARTNER_USER)) {
    $dotenv = Join-Path $Root ".env"
    $inFile = (Test-Path $dotenv) -and (Select-String -Path $dotenv -Pattern "^P10_PARTNER_USER=.+" -Quiet)
    if (-not $inFile) {
        Write-Host "No partner credentials. -Portal partner would skip every check and report success." -ForegroundColor Red
        Write-Host "Set P10_PARTNER_USER and P10_PARTNER_PASS as pipeline secrets." -ForegroundColor Red
        exit 2
    }
}

# The offline suite first. Three seconds, no browser, and it checks what is knowable from
# the source: that every page-object call in a test resolves, that every case declares
# itself in parseable YAML, that every marker is declared, that the parsers parse and the
# prompt guardrail still guards.
#
# Running it first is about where a failure is cheapest to find. An undeclared marker aborts
# collection for the WHOLE suite under --strict-markers -- which looks like a broken build
# rather than a typo -- and a method name that does not exist fails forty seconds into a
# browser session, if that line is reached at all.
if (-not $SkipPreflight) {
    $unit = Join-Path $Root "tests_unit"
    if (Test-Path $unit) {
        Write-Host "Preflight: offline checks (no browser)..." -ForegroundColor DarkGray
        & $Py -m pytest $unit -q --no-header
        if ($LASTEXITCODE -ne 0) {
            Write-Host ""
            Write-Host "PREFLIGHT FAILED -- stopping before the browser run." -ForegroundColor Red
            Write-Host "These checks need no portal and no browser, so this is a problem in" -ForegroundColor DarkGray
            Write-Host "the suite itself rather than in the product. Fix it and re-run;" -ForegroundColor DarkGray
            Write-Host "pass -SkipPreflight to run the browser tests anyway." -ForegroundColor DarkGray
            exit $LASTEXITCODE
        }
        Write-Host "Preflight passed." -ForegroundColor DarkGray
        Write-Host ""
    }
}

# Playwright ships its own browser and it has to be present. Idempotent, so running it on
# every build costs a few seconds and removes a whole class of "works on my machine".
Write-Host "Making sure the bundled Chromium is installed..." -ForegroundColor DarkGray
& $Py -m playwright install chromium --with-deps 2>$null
if ($LASTEXITCODE -ne 0) {
    # --with-deps needs root on Linux agents and is not available on Windows. The plain
    # install is what actually matters.
    & $Py -m playwright install chromium
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Could not install the Playwright browser." -ForegroundColor Red
        exit 3
    }
}

# Not $args: that is a PowerShell automatic variable holding the arguments this
# script was called with, and $Rest below already means that.
$pytestArgs = @($Path)
if ($Markers) { $pytestArgs += @("-m", $Markers) }
if ($Rest) { $pytestArgs += $Rest }

& $Py -m pytest @pytestArgs
$code = $LASTEXITCODE

Write-Host ""
if ($code -eq 0) {
    Write-Host "PASS -- nothing new is broken." -ForegroundColor Green
    Write-Host "Known defects are reported as expected failures and do not fail the build." -ForegroundColor DarkGray
}
else {
    Write-Host "FAIL -- exit code $code. Something changed that is not a known defect." -ForegroundColor Red
    Write-Host "The report and junit.xml under reports/ say which test and why." -ForegroundColor DarkGray
}
exit $code
