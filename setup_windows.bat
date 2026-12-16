@echo off
REM ======================================================================
REM  Acoustic Analysis Tool - Windows setup (run from source)
REM
REM  Creates .venv and installs requirements.txt. Safe to run again at any
REM  time, e.g. after "git pull" brings in new dependencies.
REM  run_windows.bat calls this automatically when needed.
REM ======================================================================
setlocal EnableExtensions
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"
set "STAMP=.venv\.requirements-installed"

if exist "%VENV_PY%" goto install

REM --- Find a supported Python (3.10 - 3.13, 3.12 preferred) ---------------
echo Looking for Python...
set "PY_CMD="
for %%V in (3.12 3.13 3.11 3.10) do (
    if not defined PY_CMD (
        py -%%V -c "import sys" >nul 2>&1 && set "PY_CMD=py -%%V"
    )
)
if not defined PY_CMD (
    python -c "import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>&1 && set "PY_CMD=python"
)
if not defined PY_CMD (
    echo.
    echo ERROR: No supported Python found ^(need 3.10 to 3.13; 3.12 recommended^).
    echo   Install it from https://www.python.org/downloads/windows/
    echo   and keep "py launcher" ticked in the installer.
    echo   The "python" that opens the Microsoft Store does not count.
    goto fail
)

echo Using: %PY_CMD%
%PY_CMD% --version
echo Creating virtual environment in .venv ...
%PY_CMD% -m venv .venv
if errorlevel 1 (
    echo ERROR: Could not create the virtual environment.
    goto fail
)

:install
echo.
echo Installing dependencies from requirements.txt ...
"%VENV_PY%" -m pip install --upgrade pip >nul
"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo ERROR: Dependency install failed. See the messages above.
    echo   Behind a company proxy? Set HTTPS_PROXY before running this script.
    goto fail
)
copy /y requirements.txt "%STAMP%" >nul

REM --- Check the materials database (kept out of git on purpose) ----------
echo.
if exist "materials\acoustic_materials.db" (
    echo Materials database: found.
) else (
    echo WARNING: materials\acoustic_materials.db is missing.
    echo   It is not in the git repo. Copy the "materials" folder from your
    echo   Mac into this folder, or the app falls back to a small built-in
    echo   materials list.
)

echo.
echo Setup complete. Start the app with run_windows.bat
if /i not "%~1"=="--no-pause" pause
endlocal & exit /b 0

:fail
if /i not "%~1"=="--no-pause" pause
endlocal & exit /b 1
