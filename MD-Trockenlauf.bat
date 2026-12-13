@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo =======================================================
echo   MD-Verwaltung - Trockenlauf Ruecklaeufe (nur lesend)
echo =======================================================
echo.
echo Der Trockenlauf veraendert keine Daten. Die App darf geoeffnet bleiben.
echo.
echo [1/3] Suche Python ...

set "PYTHON_EXE="
set "PYTHON_ARGS="

if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"

if not defined PYTHON_EXE (
    call py -3.11 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON_EXE=py"
        set "PYTHON_ARGS=-3.11"
    )
)

if not defined PYTHON_EXE (
    call python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>nul
    if not errorlevel 1 set "PYTHON_EXE=python"
)

if not defined PYTHON_EXE (
    echo Python 3.11 oder neuer wurde nicht gefunden.
    echo Bitte Python zuerst ueber das AFI Service Portal installieren.
    pause
    exit /b 1
)

echo [2/3] Pruefe Python-Pakete ...
call "%PYTHON_EXE%" %PYTHON_ARGS% -u scripts\check_runtime.py
if errorlevel 1 (
    echo Die Python-Pakete fuer die MD-App fehlen oder sind unvollstaendig.
    echo Bitte zuerst INSTALL_MD.bat ausfuehren.
    pause
    exit /b 1
)

echo [3/3] Starte den Trockenlauf ...
echo.
call "%PYTHON_EXE%" %PYTHON_ARGS% -u scripts\dry_run_returns.py %*
if errorlevel 1 (
    echo.
    echo Der Trockenlauf wurde nicht abgeschlossen. Bitte die Meldung oben beachten.
    pause
    exit /b 1
)

echo.
echo Bitte nur die Datei "Trockenlauf_Zusammenfassung_..." weitergeben.
echo Die Datei "Trockenlauf_Details_NUR_LOKAL_..." enthaelt Dateinamen und bleibt lokal.
pause
endlocal
