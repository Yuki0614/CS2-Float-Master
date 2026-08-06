[CmdletBinding()]
param(
    [string]$ListenAddress = "127.0.0.1",
    [ValidateRange(1, 65535)]
    [int]$Port = 8765,
    [switch]$NoOpen
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = "utf-8"
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$originalPythonPath = $env:PYTHONPATH

function Get-PythonCommand {
    $python = Get-Command "python.exe" -ErrorAction SilentlyContinue
    if ($null -ne $python) {
        return [PSCustomObject]@{ Executable = $python.Path; Prefix = @() }
    }
    $launcher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if ($null -ne $launcher) {
        return [PSCustomObject]@{ Executable = $launcher.Path; Prefix = @("-3") }
    }
    throw "Python 3 was not found. Install it and make python or py available."
}

try {
    if ([string]::IsNullOrWhiteSpace($originalPythonPath)) {
        $env:PYTHONPATH = $projectRoot
    }
    else {
        $env:PYTHONPATH = $projectRoot + [System.IO.Path]::PathSeparator + $originalPythonPath
    }

    $pythonCommand = Get-PythonCommand
    $url = "http://${ListenAddress}:$Port"
    Write-Host ""
    Write-Host "Float Lab WebUI" -ForegroundColor Cyan
    Write-Host "Starting: $url"
    Write-Host "Close this window or press Ctrl+C to stop the server." -ForegroundColor DarkGray
    Write-Host ""

    if (-not $NoOpen) {
        Start-Job -ScriptBlock {
            param($BrowserUrl)
            Start-Sleep -Milliseconds 900
            Start-Process -FilePath $BrowserUrl
        } -ArgumentList $url | Out-Null
    }

    Push-Location $projectRoot
    try {
        & $pythonCommand.Executable @($pythonCommand.Prefix) "-m" "src.web_server" "--host" $ListenAddress "--port" $Port
        if ($LASTEXITCODE -ne 0) {
            throw "The WebUI server failed to start."
        }
    }
    finally {
        Pop-Location
    }
}
catch {
    Write-Host ("Startup failed: " + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
finally {
    [Environment]::SetEnvironmentVariable("PYTHONPATH", $originalPythonPath, "Process")
    Get-Job | Where-Object { $_.State -ne "Running" } | Remove-Job -Force -ErrorAction SilentlyContinue
}
