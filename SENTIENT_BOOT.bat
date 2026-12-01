@echo off
setlocal EnableExtensions EnableDelayedExpansion
title LocalPalace - Sentient Bootstrapper
color 0B
cls

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
for %%I in ("%ROOT%\..") do set "PARENT_DIR=%%~fI"
set "PYTHONPATH=%PARENT_DIR%;%PYTHONPATH%"
set "FRONTEND=%ROOT%\frontend"

echo ============================================================
echo   LOCALPALACE SENTIENT BOOTSTRAPPER
echo   Local AI Memory Palace + React/TS Web UI + Desktop GUI
echo ============================================================
echo.

call :require_tool python "Python.Python.3.12" "https://www.python.org/downloads/" "Python runtime"
if errorlevel 1 goto FATAL
call :require_tool node "OpenJS.NodeJS.LTS" "https://nodejs.org/" "Node.js"
call :require_tool ollama "Ollama.Ollama" "https://ollama.com/download" "Ollama"

REM Auto-start Ollama if not already running
call :ensure_ollama_running

if not exist "%FRONTEND%\node_modules" (
    echo [INFO] Installing frontend dependencies in %FRONTEND%...
    call npm --prefix "%FRONTEND%" install
    if errorlevel 1 (
        echo [ERROR] npm install failed.
        pause
        exit /b 1
    )
)

if not exist "%ROOT%\static\index.html" (
    echo [INFO] Building production Web UI into static\...
    call npm --prefix "%FRONTEND%" run build
    if errorlevel 1 (
        echo [ERROR] Initial frontend build failed.
        pause
        exit /b 1
    )
)

echo.
echo [INFO] Running LocalPalace Diagnostic Doctor...
echo ------------------------------------------------------------
python "%ROOT%\doctor.py"
set "DOCTOR_EXIT=!errorlevel!"
if "!DOCTOR_EXIT!"=="0" (
    echo [SUCCESS] Environment healthy.
) else (
    echo [WARNING] Doctor reported critical items. Review above output.
)
echo.

:MENU
echo ============================================================
echo   LOCALPALACE LAUNCH MENU
echo ============================================================
echo   1^) Launch Web UI (Production - http://127.0.0.1:8000)
echo   2^) Launch Web UI (Dev Mode: FastAPI + Vite HMR :5173)
echo   3^) Launch Desktop GUI (Tkinter)
echo   4^) Rebuild Frontend (Resilient TypeScript + Vite build)
echo   5^) Run Diagnostics Doctor
echo   6^) Clear Port 8000 (stop stale server)
echo   7^) Hardware ^& Ollama Budget (hw)
echo   8^) Start/Restart Ollama
echo   9^) Exit
echo ============================================================
set "CHOICE="
set /p CHOICE="Select an option [1-9]: "

if "%CHOICE%"=="1" goto WEB_PROD
if "%CHOICE%"=="2" goto WEB_DEV
if "%CHOICE%"=="3" goto DESKTOP_GUI
if "%CHOICE%"=="4" goto BUILD_WEB
if "%CHOICE%"=="5" goto RUN_DOCTOR
if "%CHOICE%"=="6" goto CLEAR_PORT
if "%CHOICE%"=="7" goto HW_DIAG
if "%CHOICE%"=="8" goto START_OLLAMA
if "%CHOICE%"=="9" goto END

echo [ERROR] Unknown option "%CHOICE%".
goto MENU

:WEB_PROD
echo.
call :check_port_8000
if "!PORT_BUSY!"=="1" (
    echo [WARNING] Port 8000 is already in use.
    set /p KILL_IT="Stop existing server on port 8000 and restart? [Y/n]: "
    if /I "!KILL_IT!"=="n" (
        echo [INFO] Opening existing server at http://127.0.0.1:8000/
        start "" "http://127.0.0.1:8000/"
        goto MENU
    )
    call :kill_port_8000
)
call :ensure_ollama_running
echo [INFO] Starting LocalPalace Web UI on http://127.0.0.1:8000/ ...
cd /d "%PARENT_DIR%"
python -m localpalace web
echo.
pause
goto MENU

:WEB_DEV
echo.
call :check_port_8000
if "!PORT_BUSY!"=="1" (
    echo [WARNING] Port 8000 is busy. Clearing port 8000 before starting Dev Mode...
    call :kill_port_8000
)
call :ensure_ollama_running
echo [INFO] Starting FastAPI backend on :8000 and Vite HMR on :5173...
start "LocalPalace Backend (:8000)" cmd /k "set PYTHONPATH=%PARENT_DIR% && cd /d "%PARENT_DIR%" && python -m localpalace web --no-open"
timeout /t 2 /nobreak >nul
start "LocalPalace Vite Dev (:5173)" cmd /k "npm --prefix "%FRONTEND%" run dev"
timeout /t 2 /nobreak >nul
start "" "http://localhost:5173/"
echo [SUCCESS] Dev servers launched in separate windows.
echo.
pause
goto MENU

:DESKTOP_GUI
echo.
echo [INFO] Launching LocalPalace Desktop GUI...
cd /d "%PARENT_DIR%"
python -m localpalace gui
echo.
pause
goto MENU

:BUILD_WEB
echo.
echo [INFO] Running resilient TypeScript + Vite build...
call npm --prefix "%FRONTEND%" run build
if errorlevel 1 (
    echo [ERROR] Frontend build failed.
) else (
    echo [SUCCESS] Frontend built into %ROOT%\static\
)
echo.
pause
goto MENU

:RUN_DOCTOR
echo.
python "%ROOT%\doctor.py"
echo.
pause
goto MENU

:CLEAR_PORT
echo.
call :kill_port_8000
echo.
pause
goto MENU

:HW_DIAG
echo.
cd /d "%PARENT_DIR%"
python -m localpalace hw
echo.
pause
goto MENU

:START_OLLAMA
echo.
echo [INFO] Ensuring Ollama is running...
call :ensure_ollama_running
echo.
pause
goto MENU

:END
echo.
echo [SUCCESS] LocalPalace bootstrapper finished.
pause
endlocal
exit /b 0

:FATAL
echo.
echo [ERROR] A required runtime could not be installed automatically.
pause
endlocal
exit /b 1

REM ── subroutines ──────────────────────────────────────────────────────

:check_port_8000
set "PORT_BUSY=0"
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":8000 .*LISTENING"') do (
    set "PORT_BUSY=1"
)
exit /b 0

:kill_port_8000
set "FOUND_PID="
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":8000 .*LISTENING"') do (
    set "FOUND_PID=%%P"
    echo [INFO] Stopping PID %%P on port 8000...
    taskkill /F /PID %%P >nul 2>&1
)
if "!FOUND_PID!"=="" (
    echo [INFO] No process was listening on port 8000.
) else (
    echo [SUCCESS] Port 8000 cleared.
)
exit /b 0

:ensure_ollama_running
REM Check if Ollama is already listening on port 11434
netstat -ano 2>nul | findstr /R /C:":11434 .*LISTENING" >nul 2>&1
if %errorlevel% equ 0 (
    echo [SUCCESS] Ollama is running on port 11434.
    exit /b 0
)
REM Not running — start it in background
where ollama >nul 2>&1
if errorlevel 1 (
    echo [WARNING] Ollama not found on PATH — skipping auto-start.
    exit /b 0
)
echo [INFO] Ollama not running. Starting Ollama serve detached...
REM NOT `start /B`: that shares this console, so closing this window would take
REM Ollama down with it (CTRL_CLOSE_EVENT hits every attached process).
powershell -NoProfile -NoLogo -Command "Start-Process -FilePath 'ollama' -ArgumentList 'serve' -WindowStyle Hidden"
REM Give it up to 10 seconds to bind to port 11434
set "OLLAMA_WAIT=0"
:OLLAMA_WAIT_LOOP
timeout /t 1 /nobreak >nul
netstat -ano 2>nul | findstr /R /C:":11434 .*LISTENING" >nul 2>&1
if %errorlevel% equ 0 (
    echo [SUCCESS] Ollama is now running on port 11434.
    exit /b 0
)
set /A OLLAMA_WAIT+=1
if !OLLAMA_WAIT! lss 10 goto OLLAMA_WAIT_LOOP
echo [WARNING] Ollama did not start within 10 seconds. UI will show Offline until ready.
exit /b 0

:require_tool
set "TOOL=%~1"
set "WINGET_ID=%~2"
set "URL=%~3"
set "LABEL=%~4"
where %TOOL% >nul 2>&1
if %errorlevel% equ 0 (
    echo [SUCCESS] %LABEL% found: %TOOL%
    exit /b 0
)
echo [INFO] %LABEL% missing. Attempting silent install via winget...
where winget >nul 2>&1
if errorlevel 1 (
    echo [ERROR] winget is not available on this machine.
    echo [INFO] Opening %URL%
    start "" "%URL%"
    echo [WARNING] Install %LABEL% manually, then re-run this bootstrapper.
    exit /b 1
)
winget install --id %WINGET_ID% -e --accept-source-agreements --accept-package-agreements --silent
if errorlevel 1 (
    echo [ERROR] winget install of %WINGET_ID% failed.
    echo [INFO] Opening %URL%
    start "" "%URL%"
    echo [WARNING] Install %LABEL% manually, then re-run this bootstrapper.
    exit /b 1
)
echo [SUCCESS] %LABEL% installed.
exit /b 0
