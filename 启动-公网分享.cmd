@echo off
title Tailscale Funnel - Public Share
cd /d "%~dp0"
rem Share the local service via Tailscale Funnel. Friends open the https URL in a normal browser.
rem Optional first argument: local port (default 8766).
set "WL_PORT=%~1"
if "%WL_PORT%"=="" set "WL_PORT=8766"

if not exist "%~dp0.venv\Scripts\python.exe" (
  echo.
  echo [!] Runtime not installed. Please run Install.cmd first.
  echo.
  pause
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0funnel.ps1" -Port %WL_PORT%
if errorlevel 1 (
  echo.
  echo [!] Public share failed. See the messages above.
  echo.
  pause
)
