@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo =======================================================
echo   MD-Verwaltung - UEBUNG fuer den Bedientest
echo   Nur erfundene Personen. Es wird keine Mail versendet.
echo =======================================================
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

echo [3/3] Pruefe Port 5055 und starte die Uebung ...
call "%PYTHON_EXE%" %PYTHON_ARGS% -u -c "import socket; s=socket.socket(); s.settimeout(1); code=s.connect_ex(('127.0.0.1',5055)); s.close(); raise SystemExit(1 if code == 0 else 0)"
if errorlevel 1 (
    echo Port 5055 wird bereits verwendet.
    echo Falls die Uebung schon laeuft, bitte jenes Fenster schliessen und die Uebung neu starten.
    pause
    exit /b 1
)

set "HR_PRACTICE=1"
call "%PYTHON_EXE%" %PYTHON_ARGS% -u run_uebung.py --port 5055 --open-browser %*
if errorlevel 1 (
    echo.
    echo FEHLER: Die Uebung konnte nicht gestartet werden. Bitte die Meldung oben weitergeben.
    pause
    exit /b 1
)

echo.
echo Uebung wurde beendet.
pause
endlocal
