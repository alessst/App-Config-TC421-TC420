@echo off
chcp 65001 >nul
title TC420 ^& TC421 Unified Web Studio
echo =================================================================
echo   Reiniciando TC420 ^& TC421 Unified Web Studio...
echo =================================================================

:: Encerra qualquer processo anterior que esteja segurando a porta 5050
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":5050" ^| findstr "LISTENING"') do (
    echo Encerrando servidor antigo na porta 5050 ^(PID %%a^)...
    taskkill /F /PID %%a >nul 2>&1
)

set "PY_EXE=C:\Users\aless\AppData\Local\Python\pythoncore-3.14-64\python.exe"
if not exist "%PY_EXE%" (
    set "PY_EXE=python"
)

cd /d "%~dp0webapp"
start "" "http://127.0.0.1:5050"
"%PY_EXE%" app.py
pause
