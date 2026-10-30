# Shared Windows checks for this repository.
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

function Assert-PublishRepository {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw "Git is not installed or unavailable on PATH."
    }
    $gitRoot = & git -C $ProjectRoot rev-parse --show-toplevel 2>$null
    if ($LASTEXITCODE -ne 0) { throw "Not a Git checkout: $ProjectRoot" }
    if (([IO.Path]::GetFullPath($gitRoot.Trim())).TrimEnd('\', '/') -ine ([IO.Path]::GetFullPath($ProjectRoot)).TrimEnd('\', '/')) {
        throw "Scripts must run from this repository's root."
    }
    $branch = & git -C $ProjectRoot branch --show-current
    if ($LASTEXITCODE -ne 0 -or $branch.Trim() -cne "Publish") {
        throw "Switch to the Publish branch before using these scripts."
    }
}

function Invoke-GitChecked {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$GitArgs)
    & git -C $ProjectRoot @GitArgs
    if ($LASTEXITCODE -ne 0) { throw "Git command failed: git $($GitArgs -join ' ')" }
}

function Assert-NoTrackedSecrets {
    $tracked = @(& git -C $ProjectRoot ls-files)
    if ($LASTEXITCODE -ne 0) { throw "Unable to check tracked files." }
    foreach ($path in $tracked) {
        $file = ($path -replace '\\', '/').Split('/')[-1]
        if ($file -eq ".env" -or
            ($file -like ".env.*" -and $file -ne ".env.example") -or
            $file -match '\.(pem|key|p12|pfx|sql)(\.gz)?$') {
            throw "Sensitive file is tracked: $path. Untrack it before pushing."
        }
    }
}
