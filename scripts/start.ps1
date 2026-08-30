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

function Update-ProcessPath {
    # Explorer may still have the PATH from before Python was installed. Scripts
    # launched through "Run with PowerShell" inherit that stale environment, so
    # merge the latest persisted user and machine PATH values into this process.
    $pathEntries = @($env:Path -split ";" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    foreach ($scope in @("Machine", "User")) {
        $persistedPath = [Environment]::GetEnvironmentVariable("Path", $scope)
        foreach ($entry in @($persistedPath -split ";")) {
            if ([string]::IsNullOrWhiteSpace($entry)) {
                continue
            }
            $expandedEntry = [Environment]::ExpandEnvironmentVariables($entry.Trim())
            $normalizedEntry = $expandedEntry.TrimEnd("\")
            $alreadyPresent = $pathEntries | Where-Object {
                $_.Trim().TrimEnd("\") -ieq $normalizedEntry
            }
            if (-not $alreadyPresent) {
                $pathEntries += $expandedEntry
            }
        }
    }
    $env:Path = $pathEntries -join [System.IO.Path]::PathSeparator
}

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
    Update-ProcessPath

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
    if ([Environment]::UserInteractive -and -not $NoOpen) {
        Write-Host ""
        Read-Host "Press Enter to close this window"
    }
    exit 1
}
finally {
    [Environment]::SetEnvironmentVariable("PYTHONPATH", $originalPythonPath, "Process")
    Get-Job | Where-Object { $_.State -ne "Running" } | Remove-Job -Force -ErrorAction SilentlyContinue
}
