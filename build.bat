@echo off
setlocal EnableDelayedExpansion
title Human Detection - PyInstaller Build

set "ROOT=%~dp0"
cd /d "%ROOT%"

echo.
echo ============================================================
echo  Human Detection System - EXE Build
echo ============================================================
echo.

if exist "%ROOT%venv\Scripts\activate.bat" (
    echo [1/5] Activating virtual environment...
    call "%ROOT%venv\Scripts\activate.bat"
) else (
    echo [WARN] No venv found at %ROOT%venv - using system Python.
)

echo [2/5] Checking PyInstaller...
python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo       PyInstaller not found - installing...
    python -m pip install pyinstaller
    if errorlevel 1 (
        echo [ERROR] Failed to install PyInstaller. Aborting.
        exit /b 1
    )
)

echo [3/5] Building frontend (npm run build)...
if not exist "%ROOT%frontend\package.json" (
    echo [WARN] frontend\package.json not found - skipping frontend build.
) else (
    cd /d "%ROOT%frontend"
    call npm install --include=dev --silent
    if errorlevel 1 (
        echo [ERROR] npm install failed. Aborting.
        exit /b 1
    )
    call npm run build
    if errorlevel 1 (
        echo [ERROR] Frontend build failed. Aborting.
        exit /b 1
    )
    cd /d "%ROOT%"
)

echo [4/5] Running PyInstaller...
python -m PyInstaller --clean --noconfirm HumanDetection.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed. Check output above.
    exit /b 1
)

echo [5/5] Finalising output folder...
set "DIST_DIR=%ROOT%dist\HumanDetection"
set "INTERNAL=%DIST_DIR%\_internal"

if not exist "%DIST_DIR%\log.txt" (
    echo Log file created by build.bat - runtime entries will appear here. > "%DIST_DIR%\log.txt"
)

if exist "%ROOT%.env" (
    copy /y "%ROOT%.env" "%DIST_DIR%\.env" >nul
    echo       Copied .env to dist folder.
) else if exist "%ROOT%backend\.env" (
    copy /y "%ROOT%backend\.env" "%DIST_DIR%\.env" >nul
    echo       Copied backend\.env to dist folder.
)

REM --- Copy model weight files (root and backend) ---
echo       Copying model weights...
for %%F in (aiviz11m.pt) do (
    if exist "%ROOT%%%F" (
        copy /y "%ROOT%%%F" "%INTERNAL%\%%F" >nul
        echo         + %%F
    )
    if exist "%ROOT%backend\%%F" (
        copy /y "%ROOT%backend\%%F" "%INTERNAL%\%%F" >nul
        echo         + backend\%%F
    )
)


REM --- Copy latest frontend build ---
if exist "%ROOT%frontend\dist" (
    if exist "%INTERNAL%\frontend\dist" (
        rd /s /q "%INTERNAL%\frontend\dist"
    )
    xcopy /e /i /q /y "%ROOT%frontend\dist" "%INTERNAL%\frontend\dist\" >nul
    echo         + frontend\dist
)

REM --- Remove development-only AIViz helper scripts from packaged output ---
if exist "%INTERNAL%\aiviz_detection\data\scripts" (
    rd /s /q "%INTERNAL%\aiviz_detection\data\scripts"
    echo         - aiviz_detection\data\scripts
)

echo.
echo ============================================================
echo  Build complete!
echo  Output : %DIST_DIR%
echo  Run    : %DIST_DIR%\HumanDetection.exe
echo  Logs   : %DIST_DIR%\log.txt
echo ============================================================
echo.
endlocal
