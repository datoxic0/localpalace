@echo off
:: Start Ollama server — drive-agnostic (dynamic-drive-resolver skill).
:: Identifies the portable install by the .drive_identity marker, never by a
:: hardcoded drive letter. Falls back to PATH, then standard installed spots.
setlocal EnableExtensions EnableDelayedExpansion

set "OLLAMA_BIN="
where ollama >nul 2>&1
if not errorlevel 1 set "OLLAMA_BIN=ollama"
if defined OLLAMA_BIN goto RUN

REM Portable drive marker scan (any letter: D/E/I/J/G/...)
for %%D in (C D E F G H I J K L M N O P Q R S T U V W X Y Z) do (
    if exist "%%D:\.drive_identity" (
        for /f "usebackq delims=" %%I in ("%%D:\.drive_identity") do (
            set "OLLAMA_MARKER=%%I"
            set "OLLAMA_DRIVE=%%D"
        )
    )
)
if /i "!OLLAMA_MARKER!"=="global-skills-portable" if exist "!OLLAMA_DRIVE!:\Ollama\bin\ollama.exe" set "OLLAMA_BIN=!OLLAMA_DRIVE!:\Ollama\bin\ollama.exe"
if defined OLLAMA_BIN goto RUN

if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA_BIN=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
if defined OLLAMA_BIN goto RUN

echo [ERROR] Ollama not found (PATH, portable marker, installed spots all missed).
exit /b 1

:RUN
echo [INFO] Starting Ollama: %OLLAMA_BIN%
"%OLLAMA_BIN%" serve
