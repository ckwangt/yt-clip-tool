@echo off
cd /d "%~dp0.."
set PY=.venv\Scripts\python.exe
%PY% -m pip install -q playwright || goto :fail
%PY% -m playwright install ffmpeg || goto :fail
%PY% demo\record_demo.py %* || goto :fail
start "" "demo\output"
pause
exit /b 0
:fail
echo.
echo Recording failed. Is the server running (restart-dev.ps1)? Copy the messages above.
pause
exit /b 1
