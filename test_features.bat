@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
title Milo Dich Thuat - Kiem Tra Tinh Nang

if /i "%~1"=="--no-pause" set "MILO_NO_PAUSE=1"

echo ==================================================
echo   MILO DICH THUAT - KIEM TRA TOAN BO TINH NANG
echo ==================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [LOI] Chua co .venv. Hay chay run_bot.bat hoac tao .venv truoc.
    goto :fail
)

echo [1/2] Dang chay bo Unit va Integration Tests (pytest)...
".venv\Scripts\python.exe" -m pytest -v
if errorlevel 1 (
    echo.
    echo [LOI] Co test trong pytest bi that bai!
    goto :fail
)

echo.
echo [2/2] Dang chay kiem tra tinh nang thuc te (Dich 3 ngon ngu + Sua ngu phap + Am thanh TTS)...
".venv\Scripts\python.exe" scripts\verify_features.py
if errorlevel 1 (
    echo.
    echo [LOI] Kiem tra tinh nang thuc te gap su co!
    goto :fail
)

echo.
echo ==================================================
echo   HOAN TAT: MOI TINH NANG DEU HOAT DONG TOT!
echo ==================================================
if not defined MILO_NO_PAUSE pause
exit /b 0

:fail
echo.
if not defined MILO_NO_PAUSE pause
exit /b 1
