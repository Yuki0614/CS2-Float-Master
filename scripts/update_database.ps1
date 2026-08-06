[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = "utf-8"
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))

function Get-PythonCommand {
    $python = Get-Command "python.exe" -ErrorAction SilentlyContinue
    if ($null -ne $python) {
        return [PSCustomObject]@{ Executable = $python.Path; Prefix = @() }
    }
    $launcher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if ($null -ne $launcher) {
        return [PSCustomObject]@{ Executable = $launcher.Path; Prefix = @("-3") }
    }
    throw "Python 3 was not found."
}

try {
    $pythonCommand = Get-PythonCommand
    Push-Location $projectRoot
    try {
        Write-Host "Downloading the CS2 skin, collection, and case database..." -ForegroundColor Cyan
        & $pythonCommand.Executable @($pythonCommand.Prefix) ".\scripts\update_skin_ranges.py"
        if ($LASTEXITCODE -ne 0) {
            throw "The database update script failed."
        }
    }
    finally {
        Pop-Location
    }
}
catch {
    Write-Host ("Update failed: " + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
