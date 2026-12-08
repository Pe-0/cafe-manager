@echo off
setlocal
cd /d "%~dp0"
set "LOG=%~dp0keygen-log.txt"

rem Find Python: py -3, then python, then python3. The first one that answers is used.
set "PY="
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul
if not defined PY if not errorlevel 1 set "PY=python"
if not defined PY python3 -c "import sys" >nul 2>nul
if not defined PY if not errorlevel 1 set "PY=python3"

(echo ---- %DATE% %TIME% ----)>>"%LOG%"
(echo folder: %~dp0)>>"%LOG%"
(echo python: %PY%)>>"%LOG%"

if not defined PY echo No Python found on this computer.
if not defined PY echo.
if not defined PY type "%~dp0keygen-python-missing.txt"
if not defined PY (echo result: python not found)>>"%LOG%"
if not defined PY echo.
if not defined PY echo Log file: %LOG%
if not defined PY pause
if not defined PY exit /b 1

set "PYTHONIOENCODING=utf-8"

rem debug: check the setup, write everything to keygen-log.txt, and show it here too
if /i "%~1"=="debug" (echo check 1: %PY% --version)>>"%LOG%"
if /i "%~1"=="debug" %PY% --version >>"%LOG%" 2>&1
if /i "%~1"=="debug" (echo check 2: %PY% keygen.py --pub)>>"%LOG%"
if /i "%~1"=="debug" %PY% keygen.py --pub >>"%LOG%" 2>&1
if /i "%~1"=="debug" (echo exit code: %ERRORLEVEL%)>>"%LOG%"
if /i "%~1"=="debug" echo Debug check done. Send this file to your contact:
if /i "%~1"=="debug" echo   %LOG%
if /i "%~1"=="debug" echo.
if /i "%~1"=="debug" type "%LOG%"
if /i "%~1"=="debug" pause
if /i "%~1"=="debug" exit /b 0

echo Python: %PY%
echo.
if "%~1"=="" %PY% keygen.py --menu
if not "%~1"=="" %PY% keygen.py %*

echo.
echo Finished. Press any key to close this window.
pause
