@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "QT_QPA_PLATFORM=offscreen"

if exist "%~dp0MobileStoreClose.exe" (
    "%~dp0MobileStoreClose.exe" %*
) else if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" -m app.monthly_close %*
) else (
    python -m app.monthly_close %*
)

set "EXIT_CODE=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %EXIT_CODE%
