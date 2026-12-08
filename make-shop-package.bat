@echo off
setlocal
cd /d "%~dp0"
set "LOG=%~dp0shop-package-log.txt"

set "PY="
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul
if not defined PY if not errorlevel 1 set "PY=python"
if not defined PY python3 -c "import sys" >nul 2>nul
if not defined PY if not errorlevel 1 set "PY=python3"

(echo ---- %DATE% %TIME% ----)>>"%LOG%"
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
echo Python: %PY%
echo.
echo Building the program and packing the cafe package. This takes a few minutes.
echo.
%PY% shop_package.py %*
(echo exit code: %ERRORLEVEL%)>>"%LOG%"
echo.
echo Finished. Press any key to close this window.
pause
