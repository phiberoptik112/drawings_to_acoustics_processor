@echo off
REM ======================================================================
REM  Acoustic Analysis Tool - Windows launcher (run from source)
REM
REM  Double-click this file. On first run, or when requirements.txt has
REM  changed since the last install (e.g. after "git pull"), it runs
REM  setup_windows.bat first.
REM ======================================================================
setlocal EnableExtensions
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"

if not exist "%VENV_PY%" goto setup
fc /b requirements.txt ".venv\.requirements-installed" >nul 2>&1 || goto setup
goto launch

:setup
call "%~dp0setup_windows.bat" --no-pause
if errorlevel 1 (
    pause
    exit /b 1
)

:launch
REM UTF-8 for all text I/O, matching macOS behaviour.
set "PYTHONUTF8=1"
REM Same HVAC calculation path as init.sh on macOS.
if not defined HVAC_USE_PATH_DATA_BUILDER set "HVAC_USE_PATH_DATA_BUILDER=1"

echo Starting Acoustic Analysis Tool...
"%VENV_PY%" src\main.py %*
if errorlevel 1 (
    echo.
    echo The application exited with an error. See the messages above.
    pause
)
endlocal
