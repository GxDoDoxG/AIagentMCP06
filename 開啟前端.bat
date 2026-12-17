@echo off
rem Team Collaboration Assistant - one-click launcher.
rem Keep this file ASCII only: cmd misreads lines that contain Chinese after chcp 65001.
rem All messages and logic live in launcher.py.
chcp 65001 >nul
title Team Collaboration Assistant - close this window or press Ctrl+C to stop
cd /d "%~dp0"

set "PY="
if exist ".venv_mcp\Scripts\python.exe" set "PY=%~dp0.venv_mcp\Scripts\python.exe"
if not defined PY if exist "C:\program learn\mcp\.venv_mcp\Scripts\python.exe" set "PY=C:\program learn\mcp\.venv_mcp\Scripts\python.exe"
if not defined PY goto :makevenv
goto :run

:makevenv
echo No virtual environment found. Creating .venv_mcp ...
python -m venv .venv_mcp
if errorlevel 1 goto :nopython
set "PY=%~dp0.venv_mcp\Scripts\python.exe"

:run
"%PY%" launcher.py
goto :end

:nopython
echo [ERROR] Could not create a virtual environment. Please install Python 3 first.

:end
echo.
pause
