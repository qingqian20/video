@echo off
REM Video Hub stopper.
REM Kills the server AND its child browser processes.
REM Why: ending only the python parent leaves playwright driver / msedge alive,
REM still holding data\edge_profile\lockfile, which makes the next start think
REM the profile is busy. The server has its own orphan cleanup, but doing it
REM here keeps things tidy.

setlocal
cd /d "%~dp0.."

echo Stopping Video Hub ...

REM pythonw.exe is what tools\launch-video-hub.ps1 uses (windowless); match both names.
powershell -NoProfile -WindowStyle Hidden -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'python.exe' -or $_.Name -eq 'pythonw.exe') -and $_.CommandLine -like '*app.py*' } | ForEach-Object { Write-Host ('  kill python PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

powershell -NoProfile -WindowStyle Hidden -Command "$p = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*edge_profile*' -and ($_.Name -like 'msedge*' -or $_.Name -like 'node*') }; if ($p) { $p | ForEach-Object { Write-Host ('  kill leftover PID ' + $_.ProcessId + ' ' + $_.Name); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } } else { Write-Host '  no leftover browser processes' }"

if exist "data\edge_profile\lockfile" (
  del /f /q "data\edge_profile\lockfile" 2>nul
  echo   removed lockfile
)

echo Done.
endlocal
