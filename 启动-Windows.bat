@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0find_python.ps1"
if errorlevel 1 (
  echo.
  echo [ERROR] Launch failed. Screenshot this window if you need help.
  pause
  exit /b 1
)
