@echo off
cd /d "%~dp0"
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw negocio.py
    exit /b 0
)
where pyw >nul 2>&1
if %errorlevel%==0 (
    start "" pyw negocio.py
    exit /b 0
)
python negocio.py
if errorlevel 1 pause
