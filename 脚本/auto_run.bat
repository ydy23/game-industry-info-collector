@echo off
echo ========================================
echo 游戏行业信息自动采集
echo ========================================
echo.

cd /d "%~dp0"

python auto_run.py --all

echo.
echo 采集完成!
pause