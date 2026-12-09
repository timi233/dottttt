@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  python start.py --lan
) else (
  py -3 start.py --lan
)
pause
