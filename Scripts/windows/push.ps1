# Windows -> GitHub Publish.
param([string]$Message = "Update KALLAH API from Windows")
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")
Assert-PublishRepository
Assert-NoTrackedSecrets
Invoke-GitChecked add -A
Assert-NoTrackedSecrets
Write-Host "Files staged for commit:"
Invoke-GitChecked diff --cached --name-only
& git -C $ProjectRoot diff --cached --quiet
if ($LASTEXITCODE -eq 0) {
    Write-Host "No new changes to commit; checking for earlier unpushed commits."
} elseif ($LASTEXITCODE -eq 1) {
    Write-Host "Review the paths above; code may still contain hardcoded secrets."
    Invoke-GitChecked commit -m $Message
} else {
    throw "Failed to inspect staged changes."
}
Invoke-GitChecked push origin Publish
Write-Host "Pushed to origin/Publish."
