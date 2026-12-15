@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
title Milo Dich Thuat - TeleWeb Chatbot

set "NO_PAUSE="
set "EXTRA_ARGS="
for %%A in (%*) do (
    if /i "%%~A"=="--no-pause" (
        set "NO_PAUSE=1"
    ) else if /i "%%~A"=="--no-browser" (
        set "EXTRA_ARGS=%EXTRA_ARGS% --no-browser"
    ) else (
        set "EXTRA_ARGS=%EXTRA_ARGS% %%~A"
    )
)

echo ==================================================
echo   MILO DICH THUAT - TELEWEB CHATBOT
echo ==================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Khong tim thay .venv, dang tao moi truong ao...
    where python >nul 2>nul
    if errorlevel 1 (
        echo [LOI] Khong tim thay Python trong PATH. Hay cai Python 3.10+ truoc.
        goto :fail
    )
    python -m venv .venv
    if errorlevel 1 (
        echo [LOI] Tao moi truong ao .venv that bai.
        goto :fail
    )
    echo [2/3] Dang cai dat thu vien tu requirements.txt...
    if not exist ".cache\pip" mkdir ".cache\pip"
    set "PIP_CACHE_DIR=%~dp0.cache\pip"
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [LOI] Cai dat thu vien that bai.
        goto :fail
    )
) else (
    echo [OK] Da tim thay moi truong ao .venv
)

if not exist ".env" (
    if exist ".env.example" (
        copy /y ".env.example" ".env" >nul
        echo [OK] Da tao file .env mac dinh tu .env.example.
    )
)

echo [3/3] Dang khoi dong giao dien TeleWeb tai http://127.0.0.1:8765 ...
echo (Trinh duyet se tu dong mo. Nhan Ctrl+C de dung may chu.)
echo.
".venv\Scripts\python.exe" main.py --mode web %EXTRA_ARGS%
if errorlevel 1 (
    echo.
    echo [LOI] TeleWeb dung voi ma loi %errorlevel%.
    goto :fail
)

echo.
echo TeleWeb da dung.
if not defined NO_PAUSE pause
exit /b 0

:fail
echo.
if not defined NO_PAUSE pause
exit /b 1
