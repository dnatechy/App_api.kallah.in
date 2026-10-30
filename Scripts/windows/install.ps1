# Install same pinned direct dependencies in a local .venv.
param(
    [string]$PythonVersion = "",
    [switch]$WithSupabase
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")
$venvDirectory = Join-Path $ProjectRoot ".venv"
$venvPython = Join-Path $venvDirectory "Scripts\python.exe"

if (-not (Test-Path $venvPython)) {
    Write-Host "Creating Windows virtual environment at $venvDirectory"
    if ($PythonVersion) {
        if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
            throw "Python launcher (py) missing. Install Python or omit -PythonVersion to use python on PATH."
        }
        & py "-$PythonVersion" -m venv $venvDirectory
    } else {
        if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
            throw "Python is not available on PATH. Use -PythonVersion with installed py launcher."
        }
        & python -m venv $venvDirectory
    }
    if ($LASTEXITCODE -ne 0) { throw "Unable to create the Windows virtual environment." }
}
if (-not (Test-Path $venvPython)) { throw "Missing virtual environment Python: $venvPython" }

& $venvPython -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10+ is required"'
if ($LASTEXITCODE -ne 0) { throw "Unsupported Python version." }
$requirements = if ($WithSupabase) { "requirements-supabase.txt" } else { "requirements.txt" }
& $venvPython -m pip install --disable-pip-version-check -r (Join-Path $ProjectRoot $requirements)
if ($LASTEXITCODE -ne 0) { throw "Package installation failed." }
& $venvPython -m pip check
if ($LASTEXITCODE -ne 0) { throw "Dependency check failed." }
Write-Host "Dependencies ready: $venvPython"
