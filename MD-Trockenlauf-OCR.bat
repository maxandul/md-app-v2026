@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo =======================================================
echo   MD-Verwaltung - Trockenlauf mit Windows-OCR (Messung)
echo =======================================================
echo.
echo Der Trockenlauf veraendert keine Daten. Die App darf geoeffnet bleiben.
echo Zusaetzlich werden Scans ohne lesbaren Text mit der in Windows
echo eingebauten Texterkennung gelesen. Das geschieht nur auf diesem Rechner.
echo.
echo HINWEIS: Dafuer werden zusaetzliche Python-Pakete installiert
echo (siehe requirements-ocr.txt, Pakete "winrt-..."). Sie werden in dieselbe
echo Python-Umgebung installiert, die auch MD-Web.bat verwendet. Die App
echo selbst braucht diese Pakete nicht.
echo.
echo [1/4] Suche Python ...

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

echo [2/4] Pruefe Python-Pakete der App ...
call "%PYTHON_EXE%" %PYTHON_ARGS% -u scripts\check_runtime.py
if errorlevel 1 (
    echo Die Python-Pakete fuer die MD-App fehlen oder sind unvollstaendig.
    echo Bitte zuerst INSTALL_MD.bat ausfuehren.
    pause
    exit /b 1
)

echo [3/4] Installiere die Pakete fuer Windows-OCR ...
set "PIP_SCOPE=--user"
if exist ".venv\Scripts\python.exe" set "PIP_SCOPE="

if defined MD_PIP_PROXY (
    call "%PYTHON_EXE%" %PYTHON_ARGS% -u -m pip install %PIP_SCOPE% --only-binary=:all: --proxy "%MD_PIP_PROXY%" -r requirements-ocr.txt
) else (
    call "%PYTHON_EXE%" %PYTHON_ARGS% -u -m pip install %PIP_SCOPE% --only-binary=:all: -r requirements-ocr.txt
)

if errorlevel 1 (
    echo.
    echo FEHLER: Die Pakete fuer Windows-OCR konnten nicht installiert werden.
    echo Der Trockenlauf wurde NICHT gestartet. Die App ist davon nicht betroffen
    echo und kann wie bisher mit MD-Web.bat gestartet werden.
    echo Falls der kantonale Proxy erforderlich ist, zuerst in PowerShell ausfuehren:
    echo   $env:MD_PIP_PROXY = "http://gateway.swisscom.zscloud.net:9400"
    echo und MD-Trockenlauf-OCR.bat aus derselben PowerShell erneut starten.
    echo Der Trockenlauf ohne OCR ist weiterhin mit MD-Trockenlauf.bat moeglich.
    pause
    exit /b 1
)

call "%PYTHON_EXE%" %PYTHON_ARGS% -u -c "import winrt.windows.media.ocr, winrt.windows.data.pdf, winrt.windows.graphics.imaging, winrt.windows.storage.streams, winrt.windows.globalization"
if errorlevel 1 (
    echo.
    echo FEHLER: Die Pakete fuer Windows-OCR sind installiert, lassen sich aber nicht laden.
    echo Der Trockenlauf wurde NICHT gestartet. Bitte die Meldung oben weitergeben.
    echo Der Trockenlauf ohne OCR ist weiterhin mit MD-Trockenlauf.bat moeglich.
    pause
    exit /b 1
)

echo [4/4] Starte den Trockenlauf mit OCR-Messung ...
echo.
call "%PYTHON_EXE%" %PYTHON_ARGS% -u scripts\dry_run_returns.py --ocr %*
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
