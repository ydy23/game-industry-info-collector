@echo off
setlocal
cd /d "%~dp0"

set "SCHEDULE_TIME=%~1"
if "%SCHEDULE_TIME%"=="" set "SCHEDULE_TIME=18:00"

where pythonw >nul 2>nul
if %errorlevel%==0 (
  set "PY_BG=pythonw"
) else (
  set "PY_BG=python"
)

start "" /B %PY_BG% schedule_supervisor.py --schedule-time %SCHEDULE_TIME% >nul 2>nul
exit /b
