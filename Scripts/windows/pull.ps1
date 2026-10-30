# GitHub Publish -> Windows. Never overwrite uncommitted changes.
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")
Assert-PublishRepository
$dirty = @(& git -C $ProjectRoot status --porcelain)
if ($LASTEXITCODE -ne 0) { throw "Unable to check Git status." }
if ($dirty.Count -gt 0) {
    throw "Local changes exist. Commit/push or review them before pulling."
}
Invoke-GitChecked pull --ff-only origin Publish
Write-Host "Local files are up to date."
