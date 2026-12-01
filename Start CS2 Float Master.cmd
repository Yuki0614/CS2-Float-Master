@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1

if not exist "python\python.exe" (
    echo Extract the entire Windows portable ZIP before starting CS2 Float Master.
    popd
    pause
    exit /b 1
)

"python\python.exe" -B -m src.web_server --port 0 --open-browser %*
set "result=%ERRORLEVEL%"
popd
if not "%result%"=="0" pause
exit /b %result%
