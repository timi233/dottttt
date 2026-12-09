@echo off
setlocal
cd /d "%~dp0"
py -3 -c "import sys, tkinter; assert sys.version_info[:2] >= (3, 11)" >nul 2>&1
if errorlevel 1 (
  echo Install Python 3.11 or newer with the Python launcher and Tcl/Tk first.
  pause
  exit /b 1
)
py -3 -c "from desktop import LocalAPI; LocalAPI(8765).request('/api/assistant')" >nul 2>&1
if errorlevel 1 (
  start "Local Assistant Service" py -3 server.py --db assistant.sqlite --port 8765 %*
  echo Web: http://127.0.0.1:8765/assistant
  timeout /t 2 /nobreak >nul
) else (
  echo Reusing the running local service. Restart that service to change model settings.
  echo Web: http://127.0.0.1:8765/assistant
)
py -3 assistant_desktop.py
if errorlevel 1 pause
endlocal
