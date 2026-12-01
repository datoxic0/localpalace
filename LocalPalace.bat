@echo off
setlocal EnableExtensions
title LocalPalace Launcher

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
for %%I in ("%ROOT%\..") do set "PARENT_DIR=%%~fI"
set "PYTHONPATH=%PARENT_DIR%;%PYTHONPATH%"

echo [INFO] LocalPalace root: %ROOT%
echo [INFO] Package parent:   %PARENT_DIR%

REM ── Ensure Ollama is listening on 11434 before the UI starts ─────────────
netstat -ano 2>nul | findstr /R /C:":11434 .*LISTENING" >nul 2>&1
if not errorlevel 1 goto OLLAMA_UP

REM Resolve the binary: PATH first (drive-agnostic), then the portable-drive
REM marker scan, then the standard installed locations. Identifies the install
REM by WHAT it is (the .drive_identity marker), not by a hardcoded drive letter.
set "OLLAMA_BIN="
for /f "delims=" %%O in ('where ollama 2^>nul') do if not defined OLLAMA_BIN set "OLLAMA_BIN=%%O"
if defined OLLAMA_BIN goto OLLAMA_BIN_FOUND

REM Portable drive scan: look for <drive>\.drive_identity containing
REM "global-skills-portable", then <drive>\Ollama\bin\ollama.exe. Uses findstr
REM (substring match) because the marker file carries a UTF-8 BOM that breaks
REM exact string comparison. Survives any drive letter (D/E/I/J/G).
setlocal EnableDelayedExpansion
for %%D in (C D E F G H I J K L M N O P Q R S T U V W X Y Z) do (
    if exist "%%D:\.drive_identity" (
        findstr /i /c:"global-skills-portable" "%%D:\.drive_identity" >nul 2>&1
        if not errorlevel 1 set "OLLAMA_DRIVE=%%D"
    )
)
if defined OLLAMA_DRIVE if exist "!OLLAMA_DRIVE!:\Ollama\bin\ollama.exe" set "OLLAMA_BIN=!OLLAMA_DRIVE!:\Ollama\bin\ollama.exe"
endlocal & set "OLLAMA_BIN=%OLLAMA_BIN%"
if defined OLLAMA_BIN goto OLLAMA_BIN_FOUND

REM Standard installed locations (sibling laptop / desktop installs)
if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA_BIN=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
if defined OLLAMA_BIN goto OLLAMA_BIN_FOUND

echo [WARNING] Ollama not found - chat will be unavailable until it is installed.
goto OLLAMA_DONE

:OLLAMA_BIN_FOUND
echo [INFO] Ollama binary resolved: %OLLAMA_BIN%
REM Portable install: point OLLAMA_MODELS at the drive's own store so models
REM are found on ANY machine (the Machine-level env var only exists here).
if /i "%OLLAMA_BIN:~1,2%"==":\" if exist "%OLLAMA_BIN:~0,2%\Ollama\models" set "OLLAMA_MODELS=%OLLAMA_BIN:~0,2%\Ollama\models"
goto OLLAMA_START

:OLLAMA_START
echo [INFO] Starting Ollama detached: %OLLAMA_BIN%
REM `start /B` shares THIS console window. Windows sends CTRL_CLOSE_EVENT to
REM every process attached to a console when that console closes, so an Ollama
REM started with `start /B` dies the moment the launcher window closes - which
REM looks like "LocalPalace kills Ollama". Start-Process builds an independent
REM process with its own hidden console that outlives the launcher.
powershell -NoProfile -NoLogo -Command "Start-Process -FilePath '%OLLAMA_BIN%' -ArgumentList 'serve' -WindowStyle Hidden"

REM Wait for the listener instead of a blind sleep: the portable EXE can take
REM several seconds to bind when the system is under memory pressure (measured
REM up to ~4s here), and the old fixed 3s sleep left the UI reporting Offline.
set "OLLAMA_WAIT=0"
:OLLAMA_WAIT_LOOP
timeout /t 1 /nobreak >nul
netstat -ano 2>nul | findstr /R /C:":11434 .*LISTENING" >nul 2>&1
if not errorlevel 1 goto OLLAMA_UP
set /A OLLAMA_WAIT+=1
if %OLLAMA_WAIT% lss 15 goto OLLAMA_WAIT_LOOP
echo [WARNING] Ollama did not bind within 15s - the UI may show Offline until ready.
goto OLLAMA_DONE

:OLLAMA_UP
echo [SUCCESS] Ollama is running on port 11434.

:OLLAMA_DONE

REM ── Clear stale listener on port 8000 if present ─────────────────────────
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":8000 .*LISTENING"') do (
    echo [INFO] Stopping existing process PID %%P on port 8000...
    taskkill /F /PID %%P >nul 2>&1
)

cd /d "%PARENT_DIR%"

REM ── Resolve the Python interpreter ─────────────────────────────────────────
REM Bare `python` on PATH may be the generic WindowsApps stub (prints "Python
REM was not found" even when a Store package exists). Prefer a real install:
REM   1. `where python` if it resolves to a real interpreter (installer PATH)
REM   2. Any %LOCALAPPDATA%\Programs\Python\Python3*\python.exe (version-agnostic)
REM   3. Legacy WindowsApps package alias (older installs)
set "PY_BIN="
where python >nul 2>&1
if not errorlevel 1 set "PY_BIN=python"
if defined PY_BIN goto PY_FOUND
for /d %%P in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
    if exist "%%P\python.exe" set "PY_BIN=%%P\python.exe"
)
if defined PY_BIN goto PY_FOUND
if exist "%LOCALAPPDATA%\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0\python.exe" set "PY_BIN=%LOCALAPPDATA%\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0\python.exe"
:PY_FOUND
if not defined PY_BIN (
    echo [ERROR] No Python interpreter found.
    pause
    exit /b 1
)
echo [INFO] Using Python: %PY_BIN%

REM ── API token (gap 6): one shared secret for the whole /api surface ────────
REM Generated once and stored in .localpalace_token. The Msinga bridge reads
REM the same file, so both sides agree without any manual copying.
set "TOKEN_FILE=%ROOT%\.localpalace_token"
if defined LOCALPALACE_TOKEN goto TOKEN_READY
if exist "%TOKEN_FILE%" goto TOKEN_FILE_FOUND
for /f "delims=" %%I in ('powershell -NoProfile -NoLogo -Command "[guid]::NewGuid().ToString('N')"') do set "LOCALPALACE_TOKEN=%%I"
if not defined LOCALPALACE_TOKEN set "LOCALPALACE_TOKEN=localpalace-dev-token"
> "%TOKEN_FILE%" echo %LOCALPALACE_TOKEN%
goto TOKEN_READY
:TOKEN_FILE_FOUND
set /p LOCALPALACE_TOKEN=<"%TOKEN_FILE%"
:TOKEN_READY
echo [INFO] LocalPalace API token: %TOKEN_FILE%

"%PY_BIN%" -m localpalace web
if errorlevel 1 (
    echo [ERROR] LocalPalace exited with an error.
    pause
)
endlocal
