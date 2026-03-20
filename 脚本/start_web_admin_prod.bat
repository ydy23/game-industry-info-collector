@echo off
setlocal

set SCRIPT_DIR=%~dp0
cd /d "%SCRIPT_DIR%"

set VENV_PY=%SCRIPT_DIR%..\.venv_web\Scripts\python.exe
if exist "%VENV_PY%" (
  "%VENV_PY%" -m waitress --listen=127.0.0.1:5000 web_admin:app
) else (
  uv run --with-requirements "%SCRIPT_DIR%..\环境\requirements.txt" python -m waitress --listen=127.0.0.1:5000 web_admin:app
)

endlocal
