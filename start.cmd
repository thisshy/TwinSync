@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    where py >nul 2>&1
    if errorlevel 1 (
        python -m venv .venv
    ) else (
        py -3 -m venv .venv
    )
    if errorlevel 1 goto error
)
set "PY=.venv\Scripts\python.exe"
"%PY%" -c "import sys;sys.exit(sys.version_info < (3,12))"
if errorlevel 1 goto error
fc /b requirements.txt .venv\installed.txt >nul 2>&1
if errorlevel 1 (
    "%PY%" -m pip install -r requirements.txt
    if errorlevel 1 goto error
    copy /y requirements.txt .venv\installed.txt >nul
)
if not exist "src\app.ico" (
    "%PY%" src\icon.py
    if errorlevel 1 goto error
)
start "" ".venv\Scripts\pythonw.exe" src\main.py %*
exit /b 0
:error
echo TwinSync requires Python 3.12+ for Windows. Check the error above.
pause
exit /b 1
