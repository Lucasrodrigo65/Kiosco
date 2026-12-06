@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================================
echo  Sheken drinks - Generar ejecutable para Windows
echo ============================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo ERROR: no se encontro Python en PATH.
    echo Instala Python 3.10 o superior desde https://www.python.org/downloads/
    pause
    exit /b 1
)

python -c "import PyInstaller" >nul 2>&1
if errorlevel 1 (
    echo PyInstaller no esta instalado. Se va a instalar ahora...
    python -m pip install --upgrade pyinstaller
    if errorlevel 1 (
        echo ERROR: no se pudo instalar PyInstaller.
        pause
        exit /b 1
    )
)

set "ICONO="
if exist "icono.ico" set "ICONO=--icon icono.ico"

echo Generando dist\ShekenDrinks.exe ...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name ShekenDrinks %ICONO% ^
    --distpath dist --workpath build --specpath build ^
    negocio.py
if errorlevel 1 (
    echo.
    echo ERROR: la compilacion fallo. Revisa el mensaje de arriba.
    pause
    exit /b 1
)

if exist "LEEME_CLIENTE.txt" copy /Y "LEEME_CLIENTE.txt" "dist\LEEME.txt" >nul

rem Copia la configuracion solo si tiene una direccion cargada.
rem Asi una recompilacion no borra la URL ya configurada en dist.
set "URL_VERSION="
if exist "actualizacion.json" (
    for /f "usebackq delims=" %%U in (`python -c "import json,pathlib; p=pathlib.Path('actualizacion.json'); print(json.loads(p.read_text(encoding='utf-8-sig')).get('url_version','') if p.exists() else '')"`) do set "URL_VERSION=%%U"
)
if not "%URL_VERSION%"=="" (
    copy /Y "actualizacion.json" "dist\actualizacion.json" >nul
) else (
    if not exist "dist\actualizacion.json" (
        if exist "actualizacion.json" copy /Y "actualizacion.json" "dist\actualizacion.json" >nul
    )
)

echo.
echo Listo. Archivos generados en la carpeta dist:
echo   - dist\ShekenDrinks.exe
echo   - dist\actualizacion.json
echo.
echo Para publicar una version nueva:
echo   1. Cambia APP_VERSION en negocio.py (o usa publicar_version.py --build)
echo   2. Ejecuta: python publicar_version.py --version 1.0.1 --repo USUARIO/REPO
echo.
pause
