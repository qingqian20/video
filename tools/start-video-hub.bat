@echo off
REM Video Hub launcher - starts the server as a fully independent, windowless process.
REM
REM Why this goes through tools\launch_gui.py instead of spawning python.exe directly:
REM   Win32_Process.Create / Start-Process give the child its own console, which is
REM   the black "python.exe" window that shows up over the UI. tools\launch_gui.py
REM   spawns pythonw.exe with DETACHED_PROCESS so no console ever exists, and
REM   redirects uvicorn's log to data\logs\serve_runtime.{out,err}.log.
REM
REM Usage: double-click, or run tools\start-video-hub.bat
REM Stop:  tools\stop-video-hub.bat

setlocal
cd /d "%~dp0.."

if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] .venv\Scripts\python.exe not found.
  echo Create it first: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)

powershell -NoProfile -WindowStyle Hidden -Command "if (Get-NetTCPConnection -State Listen -LocalPort 8765 -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"
if not errorlevel 1 (
  echo [INFO] Port 8765 already listening - service is already running.
  echo        To restart, run tools\stop-video-hub.bat first.
  exit /b 0
)

if not exist "data\logs" mkdir "data\logs"

echo Starting Video Hub ...
set "VHPIDFILE=%TEMP%\vh_pid.txt"
if exist "%VHPIDFILE%" del /f /q "%VHPIDFILE%"
.venv\Scripts\python.exe tools\launch_gui.py --detach-only > "%VHPIDFILE%"
if errorlevel 1 (
  echo [FAIL] launch failed - see data\logs\launcher.log
  exit /b 1
)
set "VHPID="
if exist "%VHPIDFILE%" set /p VHPID=<"%VHPIDFILE%"
if defined VHPID echo   launched, PID %VHPID%
del /f /q "%VHPIDFILE%" 2>nul

powershell -NoProfile -WindowStyle Hidden -Command "$ok=$false; 1..40 | ForEach-Object { Start-Sleep -Milliseconds 500; if (Get-NetTCPConnection -State Listen -LocalPort 8765 -ErrorAction SilentlyContinue) { $ok=$true; break } }; if ($ok) { Write-Host '[OK] http://127.0.0.1:8765 is up' } else { Write-Host '[FAIL] port not ready in 20s - see data\logs\serve_runtime.err.log' }; Start-Sleep -Seconds 1"

endlocal
