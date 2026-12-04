@echo off
title Tailscale Funnel - Stop Public Share
cd /d "%~dp0"
rem Turn off the public Funnel only. The local service keeps running.

powershell -NoProfile -ExecutionPolicy Bypass -Command "& { $ts = Get-Command tailscale.exe -ErrorAction SilentlyContinue; if (-not $ts) { $ts = 'C:\Program Files\Tailscale\tailscale.exe' } else { $ts = $ts.Source }; if (Test-Path -LiteralPath $ts) { & $ts funnel reset; if ($LASTEXITCODE -eq 0) { Write-Host 'Public Funnel stopped.' -ForegroundColor Green } else { Write-Host '[!] funnel reset failed.' -ForegroundColor Red } } else { Write-Host '[!] tailscale.exe not found.' -ForegroundColor Red }; Remove-Item -LiteralPath 'logs\funnel.url' -Force -ErrorAction SilentlyContinue; $stateFile = Join-Path (Get-Location) 'logs\remote-launch.json'; $utc = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'); $json = @{ state='idle'; mode=''; message=''; url=''; updated_at=$utc } | ConvertTo-Json -Compress; [System.IO.File]::WriteAllText($stateFile, $json, [System.Text.UTF8Encoding]::new($false)); Write-Host 'Local service is still running. Use Stop.cmd to stop it.' }"
echo.
pause
