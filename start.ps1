[CmdletBinding()]
param(
    # 可选的非交互模式，主要用于自动测试或直接处理已有列表文件。
    [string[]]$InputFiles = @(),
    [string]$ExcludeNames,
    [string]$TargetFloat,
    [string]$Precision,
    [string]$OutputMin,
    [string]$OutputMax,
    [switch]$NoOpen
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = "utf-8"
$projectRoot = [System.IO.Path]::GetFullPath($PSScriptRoot)
$tempDirectory = $null
$interactiveMode = ($InputFiles.Count -eq 0)
$runSucceeded = $false

function Get-PythonCommand {
    $python = Get-Command "python.exe" -ErrorAction SilentlyContinue
    if ($null -ne $python) {
        return [PSCustomObject]@{ Executable = $python.Path; Prefix = @() }
    }

    $launcher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if ($null -ne $launcher) {
        return [PSCustomObject]@{ Executable = $launcher.Path; Prefix = @("-3") }
    }

    throw "没有找到 Python。请先安装 Python 3，并确保 python 或 py 命令可用。"
}

function New-DatedResultPath {
    param([string]$Directory)

    $dateName = Get-Date -Format "yyyy-MM-dd_HH-mm-ss"
    $candidate = Join-Path $Directory ($dateName + ".txt")
    $suffix = 2
    while (Test-Path -LiteralPath $candidate) {
        $candidate = Join-Path $Directory ($dateName + "_" + $suffix + ".txt")
        $suffix += 1
    }
    return $candidate
}

try {
    $pythonCommand = Get-PythonCommand
    $resolvedInputs = @()

    if ($interactiveMode) {
        if ($null -eq (Get-Command "Get-Clipboard" -ErrorAction SilentlyContinue)) {
            throw "当前 PowerShell 不支持 Get-Clipboard，无法读取复制的磨损列表。"
        }

        $tempBase = [System.IO.Path]::GetTempPath()
        $tempDirectory = Join-Path $tempBase ("cs-float-" + [System.Guid]::NewGuid().ToString("N"))
        [void](New-Item -ItemType Directory -Path $tempDirectory)
        $utf8WithoutBom = New-Object System.Text.UTF8Encoding($false)

        Write-Host ""
        Write-Host "CS 磨损合成工具" -ForegroundColor Cyan
        Write-Host "请复制“名称<Tab>磨损”列表；内容不需要粘贴进 PowerShell。"
        [void](Read-Host "复制完成后直接按回车读取剪贴板")

        $clipboardValue = Get-Clipboard -Raw
        if ($clipboardValue -is [array]) {
            $clipboardText = $clipboardValue -join [Environment]::NewLine
        }
        else {
            $clipboardText = [string]$clipboardValue
        }

        if ([string]::IsNullOrWhiteSpace($clipboardText)) {
            throw "剪贴板是空的，请复制名称和磨损列表后重新运行。"
        }

        $inputPath = Join-Path $tempDirectory "wear_list.tsv"
        [System.IO.File]::WriteAllText($inputPath, $clipboardText, $utf8WithoutBom)
        $resolvedInputs += $inputPath
        Write-Host "已接收磨损列表。" -ForegroundColor Green
        Write-Host ""
        & $pythonCommand.Executable @($pythonCommand.Prefix) `
            (Join-Path $projectRoot "wear_extractor.py") `
            "--inspect-only" $inputPath
        if ($LASTEXITCODE -ne 0) {
            throw "磨损列表预览失败。请根据上面的错误检查输入格式。"
        }
        Write-Host ""
        $ExcludeNames = Read-Host "输入要剔除的名称关键词，多个用空格隔开；无需剔除直接回车"
    }
    else {
        foreach ($inputFile in $InputFiles) {
            $resolvedInputs += (Resolve-Path -LiteralPath $inputFile).Path
        }
    }

    Write-Host ""
    Write-Host "正在提取、剔除并检查磨损列表……" -ForegroundColor Cyan
    $extractorArguments = @((Join-Path $projectRoot "wear_extractor.py"))
    if (-not [string]::IsNullOrWhiteSpace($ExcludeNames)) {
        $extractorArguments += @("--exclude-names", $ExcludeNames)
    }
    $extractorArguments += $resolvedInputs
    & $pythonCommand.Executable @($pythonCommand.Prefix) @extractorArguments
    if ($LASTEXITCODE -ne 0) {
        throw "磨损列表提取失败。请根据上面的错误检查输入格式。"
    }

    $resultPath = New-DatedResultPath -Directory $projectRoot
    Write-Host "正在计算组合……" -ForegroundColor Cyan
    $calculatorArguments = @(
        (Join-Path $projectRoot "float_calculator.py"),
        "--result-file",
        $resultPath
    )
    $optionalCalculationArguments = @(
        @("--target-float", $TargetFloat),
        @("--precision", $Precision),
        @("--output-min", $OutputMin),
        @("--output-max", $OutputMax)
    )
    foreach ($argumentPair in $optionalCalculationArguments) {
        if (-not [string]::IsNullOrWhiteSpace($argumentPair[1])) {
            $calculatorArguments += $argumentPair
        }
    }
    & $pythonCommand.Executable @($pythonCommand.Prefix) @calculatorArguments
    if ($LASTEXITCODE -ne 0) {
        throw "磨损组合计算失败。"
    }
    if (-not (Test-Path -LiteralPath $resultPath)) {
        throw "计算已结束，但没有生成预期的结果文件：$resultPath"
    }

    Write-Host ""
    Write-Host "计算完成：$resultPath" -ForegroundColor Green
    if (-not $NoOpen) {
        Start-Process -FilePath $resultPath
        Write-Host "结果文件已自动打开。" -ForegroundColor Green
    }
    $runSucceeded = $true
}
catch {
    Write-Host ""
    Write-Host ("运行失败：" + $_.Exception.Message) -ForegroundColor Red
}
finally {
    if ($null -ne $tempDirectory -and (Test-Path -LiteralPath $tempDirectory)) {
        $resolvedTemp = [System.IO.Path]::GetFullPath($tempDirectory)
        $resolvedTempBase = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
        if ($resolvedTemp.StartsWith($resolvedTempBase, [System.StringComparison]::OrdinalIgnoreCase)) {
            Remove-Item -LiteralPath $resolvedTemp -Recurse -Force
        }
    }
}

if (-not $runSucceeded) {
    if ($interactiveMode) {
        [void](Read-Host "按回车退出")
    }
    exit 1
}

exit 0
