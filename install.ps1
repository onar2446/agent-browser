# Run from a trusted local checkout: powershell -NoProfile -File .\install.ps1
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
Set-StrictMode -Version Latest

$Root = $PSScriptRoot
$Venv = Join-Path $Root '.venv'
$Python = Join-Path $Venv 'Scripts\python.exe'

function Invoke-LocalPython {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Python command failed with exit code $LASTEXITCODE. Installation stopped."
    }
}

function Test-PythonVersion {
    param([string]$Executable, [string[]]$PrefixArguments = @())
    & $Executable @PrefixArguments -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>$null | Out-Null
    return $LASTEXITCODE -eq 0
}

if (-not (Test-Path -LiteralPath (Join-Path $Root 'pyproject.toml') -PathType Leaf)) {
    throw 'Run this installer from the complete local Agent Browser source checkout.'
}
$ExistingVenv = Get-Item -LiteralPath $Venv -Force -ErrorAction SilentlyContinue
if ($null -ne $ExistingVenv) {
    if (($ExistingVenv.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'Refusing a linked .venv; use a local virtual environment in this checkout.'
    }
    if (-not $ExistingVenv.PSIsContainer -or -not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw 'Existing .venv is not usable on Windows; move it aside before installing.'
    }
}
else {
    $Bootstrap = $null
    $BootstrapArguments = @()
    $Candidates = @(
        @{ Name = 'py'; Prefix = @('-3') },
        @{ Name = 'python'; Prefix = @() },
        @{ Name = 'python3'; Prefix = @() },
        @{ Name = 'python3.14'; Prefix = @() },
        @{ Name = 'python3.13'; Prefix = @() },
        @{ Name = 'python3.12'; Prefix = @() },
        @{ Name = 'python3.11'; Prefix = @() }
    )
    foreach ($Candidate in $Candidates) {
        $Application = Get-Command $Candidate.Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -ne $Application -and (Test-PythonVersion -Executable $Application.Source -PrefixArguments $Candidate.Prefix)) {
            $Bootstrap = $Application.Source
            $BootstrapArguments = $Candidate.Prefix
            break
        }
    }
    if ($null -eq $Bootstrap) {
        throw 'Python 3.11 or newer with venv is required. Install it, then run this local script again.'
    }
    Invoke-LocalPython -Executable $Bootstrap -Arguments ($BootstrapArguments + @('-m', 'venv', $Venv))
}

if (-not (Test-PythonVersion -Executable $Python)) {
    throw 'The local .venv requires Python 3.11 or newer; move an older environment aside and retry.'
}
$CheckVenv = 'import pathlib, sys; expected = pathlib.Path(sys.argv[1]).resolve(); raise SystemExit(0 if sys.prefix != sys.base_prefix and pathlib.Path(sys.prefix).resolve() == expected else 1)'
Invoke-LocalPython -Executable $Python -Arguments @('-c', $CheckVenv, $Venv)

# Keep pip in the checkout's virtual environment, never in global/user locations.
$EnvironmentNames = @('PIP_TARGET', 'PIP_PREFIX', 'PIP_ROOT', 'PIP_USER', 'PYTHONHOME', 'PYTHONPATH', 'PIP_REQUIRE_VIRTUALENV', 'PYTHONNOUSERSITE', 'PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD', 'PIP_CONFIG_FILE')
$PreviousEnvironment = @{}
foreach ($Name in $EnvironmentNames) {
    $PreviousEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process')
}
try {
    foreach ($Name in @('PIP_TARGET', 'PIP_PREFIX', 'PIP_ROOT', 'PIP_USER', 'PYTHONHOME', 'PYTHONPATH')) {
        [Environment]::SetEnvironmentVariable($Name, $null, 'Process')
    }
    $env:PIP_REQUIRE_VIRTUALENV = 'true'
    $env:PYTHONNOUSERSITE = '1'
    $env:PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = '1'
    $env:PIP_CONFIG_FILE = 'NUL'
    # Only package dependencies use pip's index; no remote project/bootstrap fetch.
    Invoke-LocalPython -Executable $Python -Arguments @('-m', 'pip', 'install', '--editable', $Root)
}
finally {
    foreach ($Name in $EnvironmentNames) {
        [Environment]::SetEnvironmentVariable($Name, $PreviousEnvironment[$Name], 'Process')
    }
}

$PrintCommands = @'
import sys
command = "& '" + sys.executable.replace("'", "''") + "' -m agent_browser"
print("Installed the local package in .venv. No browser was downloaded; no skills were changed.")
print("Run in PowerShell:")
print(command + " --help")
print(command + " start --browser brave --headed")
print("Optional, from the target project (or add --project 'C:\\absolute\\project path'):")
print(command + " install-skills all")
'@
# Standard input avoids Windows PowerShell 5.1 native -c quote mangling.
$PrintCommands | & $Python -
if ($LASTEXITCODE -ne 0) {
    throw "Could not print local commands (Python exit code $LASTEXITCODE)."
}
