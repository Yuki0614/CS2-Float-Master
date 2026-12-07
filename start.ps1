param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8776
)

$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $python = Get-Command py.exe -ErrorAction SilentlyContinue
    if (-not $python) {
        $python = Get-Command python.exe -ErrorAction SilentlyContinue
    }
    if (-not $python) {
        throw '未找到 Python，请安装 Python 后重试。'
    }
    if (-not (Get-Command node.exe -ErrorAction SilentlyContinue)) {
        throw '未找到 Node.js，请安装 Node.js 后重试。'
    }
    & $python.Source -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('segno') is None)"
    if ($LASTEXITCODE -ne 0) {
        & $python.Source -m pip install --disable-pip-version-check -r requirements.txt
        if ($LASTEXITCODE -ne 0) {
            throw 'Python dependencies could not be installed.'
        }
    }
    if (-not (Test-Path -LiteralPath 'gc_bridge/node_modules/globaloffensive/package.json')) {
        $npm = Get-Command npm.cmd -ErrorAction Stop
        & $npm.Source --prefix gc_bridge ci --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) {
            throw 'GC 依赖安装失败。'
        }
    }
    & $python.Source -m src.web_server --port $Port --open-browser
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
